"""
Helpers shared by the unit tests under tests/unit/.

The tests run the receiver on a few subframes held in memory. Nothing is written into the repository: the key
files are copied into pytest's temporary folder and file logging is off.
"""

import csv
import shutil
from pathlib import Path
from typing import Callable, Iterable, NamedTuple, Optional

from bitstring import BitArray

from osnma.receiver.receiver import OSNMAReceiver                      # must be the first osnma import
from osnma.input_formats.base_classes import DataFormat, PageIterator, GAL_BAND

ROOT = Path(__file__).resolve().parents[2]

# ICD test vectors, configuration 2, with a public key and a KROOT for a hot start
TEST_VECTOR_DIR = ROOT / 'tests' / 'icd_test_vectors' / 'configuration_2_pubk_kroot'
TEST_VECTOR_CSV = TEST_VECTOR_DIR / '27_JUL_2023_GST_00_00_01_fixed.csv'
TEST_VECTOR_WN = 1248
TEST_VECTOR_FIRST_TOW = 345601
TEST_VECTOR_OPTIONS = dict(pubk_name='OSNMA_PublicKey_2.xml', kroot_name='OSNMA_start_KROOT.txt')


class Row(NamedTuple):
    """One page, in a form that can be copied and edited freely."""
    wn: int
    tow: int
    svid: int
    bits: str                           # 240 bits in hexadecimal
    band: GAL_BAND = GAL_BAND.E1B
    crc: bool = True

    @property
    def subframe(self) -> int:
        return self.tow - self.tow % 30

    @property
    def page(self) -> int:
        """Index of the page in its subframe, 0 to 14."""
        return (self.tow % 30) // 2

    def with_bits(self, bits: BitArray) -> 'Row':
        return self._replace(bits=bits.hex)

    def nav_bits(self) -> BitArray:
        return BitArray(hex=self.bits)


def test_vector_rows(subframes: int, skip_subframes: int = 0) -> list[Row]:
    """The pages of the given number of subframes of the test vectors."""
    first = TEST_VECTOR_FIRST_TOW - 1 + 30 * skip_subframes
    last = first + 30 * subframes
    rows = []
    with open(TEST_VECTOR_CSV, newline='') as file:
        for tow, wn, svid, bits in csv.reader(file):
            tow = int(tow)
            if tow >= last:
                break
            if tow >= first:
                rows.append(Row(int(wn), tow, int(svid), bits))
    return rows


test_vector_rows.__test__ = False       # not a test, whatever its name


class MemoryPages(PageIterator):
    """Feeds rows to the receiver. `edit` may change a row or return None to lose the page."""

    def __init__(self, rows: Iterable[Row], edit: Optional[Callable[[Row], Optional[Row]]] = None):
        super().__init__()
        self.rows = iter(rows)
        self.edit = edit

    def __next__(self) -> DataFormat:
        for row in self.rows:
            if self.edit is not None:
                row = self.edit(row)
                if row is None:
                    continue
            return DataFormat(row.svid, row.wn, row.tow, row.nav_bits(), row.band, row.crc)
        raise StopIteration


def exec_dir(tmp_path: Path, source: Path = TEST_VECTOR_DIR, name: str = 'exec') -> Path:
    """A private copy of the key files of a scenario."""
    target = tmp_path / name
    target.mkdir(parents=True, exist_ok=True)
    for file in source.iterdir():
        if file.is_file() and file.suffix in ('.xml', '.txt'):
            shutil.copy(file, target / file.name)
    return target


def make_receiver(rows: Iterable[Row], tmp_path: Path, edit=None, source: Path = TEST_VECTOR_DIR,
                  **options) -> OSNMAReceiver:
    """A receiver on the given pages, hot start by default. The caller runs `start()`."""
    config = dict(exec_path=exec_dir(tmp_path, source), log_console=False, log_file=False, do_status_log=False)
    if source == TEST_VECTOR_DIR:
        config.update(TEST_VECTOR_OPTIONS)
    config.update(options)
    return OSNMAReceiver(MemoryPages(rows, edit), config)


def run_receiver(rows: Iterable[Row], tmp_path: Path, edit=None, source: Path = TEST_VECTOR_DIR,
                 start: Optional[tuple[int, int]] = None, **options) -> OSNMAReceiver:
    """Runs a receiver on the given pages and returns it."""
    receiver = make_receiver(rows, tmp_path, edit, source, **options)
    receiver.start(start_at_gst=start)
    return receiver


def authenticated(receiver: OSNMAReceiver, adkd: int = 0) -> dict[int, list]:
    """PRN_D -> authenticated data entries of one ADKD."""
    result = {}
    for (data_adkd, prn_d, _), data in receiver.receiver_state.nav_data_structure.authenticated_data_dict.items():
        if data_adkd == adkd:
            result.setdefault(prn_d, []).append(data)
    return result

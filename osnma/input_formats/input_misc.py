#
# Copyright © European Union 2022
#
# Licensed under the EUPL, Version 1.2 or – as soon they will be approved by
# the European Commission - subsequent versions of the EUPL (the "Licence");
# You may not use this work except in compliance with the Licence.
# You may obtain a copy of the Licence at:
# https://joinup.ec.europa.eu/collection/eupl/eupl-text-eupl-12
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the Licence is distributed on an "AS IS" basis,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#
# See the Licence for the specific language governing permissions and limitations under the Licence.
#

import pandas as pd
from bitstring import BitArray
import struct
from enum import Enum
from typing import Optional

from osnma.input_formats.base_classes import DataFormat, PageIterator, PAGE_TOW_E1B_LOOKUP_TABLE


class InavLayout(Enum):
    """How a chipset packs the 2x114 I/NAV page bits (sync and tails removed) in android's
    GnssNavigationMessage.getData()."""
    PAD_FIRST = 1  # 29 bytes, the 4 unused bits are the first ones. E.g. Broadcom BCM4776 (Pixel 8)
    PAD_LAST = 2  # 29 bytes, the 4 unused bits are the last ones. E.g. S.LSI K431 (Galaxy S24), K042 (Pixel 10a)
    LE_WORDS = 3  # 32 bytes, 8 little-endian uint32 words, even/odd part at the start of each 128-bit half.
    # E.g. S.LSI K148 (Galaxy A20e)


class GnssChipset(Enum):
    """Optional override of the 29-byte layout auto-detection. Leftover from previous workflow"""
    BROADCOM = InavLayout.PAD_FIRST
    MEDIATEK = InavLayout.PAD_LAST


_MASK_114 = (1 << 114) - 1


def _crc24q(value: int, n_bits: int) -> int:
    """CRC-24Q over the n_bits lowest bits of value, MSB first."""
    crc = 0
    for i in range(n_bits - 1, -1, -1):
        crc ^= ((value >> i) & 1) << 23
        crc <<= 1
        if crc & 0x1000000:
            crc ^= 0x1864CFB
    return crc & 0xFFFFFF


class AndroidGNSSLog(PageIterator):
    """
    Galileo I/NAV pages from GnssLogger files.

    Log string format: Nav,Svid,Type,Status,MessageId,Sub-messageId,Data(Bytes)
    Fields reference: https://developer.android.com/reference/android/location/GnssNavigationMessage

    Chipsets do not agree on how the page bits are packed in the data bytes (see InavLayout). By default, each page is
    unpacked with every layout that fits its length and only kept if exactly one layout gives a valid page: even/odd
    bits 0/1 and correct CRC. The CRC alone is not enough, because a page shifted by 4 bits often passes it too. If
    both layouts pass, the one whose word type matches the Sub-messageId wins.
    """

    NAV_PREFIX = 'Nav'
    GAL_INAV_TYPE = '1537'
    STATUS_UNKNOWN = '0'  # The chipset could not decode the page: its bits are not usable
    UTC_TIME_LOGS = ['Raw', 'Agc']  # I have only found raw and agc to be more or less reliable for timing
    GST_START_EPOCH_UNIX = 935280000  # 1999-08-22 00:00:00 UTC
    # Actually it was 13 seconds before that, but its only relevant for GNSS time. This is easier for WN and TOW
    LEAP_SECONDS = 18  # Could be extracted from raw or agc, but I have never seen that field populated
    SECONDS_PER_WEEK = 604800

    def __init__(self, path, gnss_chipset: Optional[str] = None):
        """
        :param path: Path to the log file
        :param gnss_chipset: Optional. 'broadcom', 'mediatek' to force the layout of the 29-byte pages
            instead of detecting it page by page.
        """
        super().__init__()
        self.file = open(path, 'r')
        self.wn = None
        self.tow = None
        if gnss_chipset is None:
            self.layouts_29_bytes = (InavLayout.PAD_FIRST, InavLayout.PAD_LAST)
        else:
            self.layouts_29_bytes = (GnssChipset[gnss_chipset.upper().replace('.', '')].value,)

    @staticmethod
    def _unpack(data: bytes, layout: InavLayout) -> tuple[int, int]:
        """Returns the even and odd page parts (114 bits each) as integers."""
        if layout == InavLayout.LE_WORDS:
            bits = int.from_bytes(struct.pack('>8I', *struct.unpack('<8I', data)), 'big')
            return (bits >> 142) & _MASK_114, (bits >> 14) & _MASK_114
        bits = int.from_bytes(data, 'big')
        if layout == InavLayout.PAD_LAST:
            bits >>= 4
        return (bits >> 114) & _MASK_114, bits & _MASK_114

    @staticmethod
    def _is_valid_page(even: int, odd: int) -> bool:
        if even >> 113 != 0 or odd >> 113 != 1:
            return False
        crc_input = (even << 82) | (odd >> 32)  # Even part and the odd part up to the CRC field
        return _crc24q(crc_input, 114 + 82) == (odd >> 8) & 0xFFFFFF

    @staticmethod
    def _word_type(even: int) -> int:
        return (even >> 106) & 0x3F

    def _decode_page(self, data_bytes: list[str], sub_message_id: str) -> Optional[tuple[int, int]]:
        """Returns the (even, odd) page parts, or None if the page is not valid or the layout is ambiguous."""
        data = bytes(int(byte) & 0xFF for byte in data_bytes)

        if len(data) == 32:
            layouts = (InavLayout.LE_WORDS,)  # until now, we have only seen this layout for 32 bytes
        elif len(data) == 29:
            layouts = self.layouts_29_bytes  # Can be pad first or pad last
        else:
            return None

        pages = [page for page in (self._unpack(data, layout) for layout in layouts) if self._is_valid_page(*page)]
        if len(pages) > 1:
            # Decide between layouts based in the word_type matching
            pages = [page for page in pages if self._word_type(page[0]) == int(sub_message_id)]
        return pages[0] if len(pages) == 1 else None

    def get_GST_from_utc(self, utcmillis):
        gst_seconds = round(int(utcmillis) / 1000) + self.LEAP_SECONDS - self.GST_START_EPOCH_UNIX
        wn, tow = divmod(gst_seconds, self.SECONDS_PER_WEEK)
        return wn, tow

    def _fix_1_second_misalignment(self, word_type):
        current_tow_offset = (self.tow - 2) % 30
        for possible_offset in PAGE_TOW_E1B_LOOKUP_TABLE.get(word_type, []):
            misalignment = current_tow_offset - possible_offset
            if abs(misalignment) == 1:
                self.tow = self.tow - misalignment
                return True
        return False

    def __next__(self) -> DataFormat:
        if self.file.closed:
            raise StopIteration

        for line in self.file:
            fields = line.strip().split(',')

            if fields[0] in self.UTC_TIME_LOGS:
                if fields[1]:
                    self.wn, self.tow = self.get_GST_from_utc(fields[1])
                continue

            if (fields[0] != self.NAV_PREFIX or fields[2] != self.GAL_INAV_TYPE
                    or fields[3] == self.STATUS_UNKNOWN or self.tow is None):
                continue

            if (page := self._decode_page(fields[6:], fields[5])) is None:
                continue
            even, odd = page

            # Lazy check for 1 second misalignment using the page structure. If not possible, remove page.
            if (self.tow - 2) % 2 == 0 and not self._fix_1_second_misalignment(self._word_type(even)):
                continue

            nav_bits = BitArray(uint=(even << 126) | (odd << 6), length=240)  # Add the 6-bit tails back as zeros
            return DataFormat(int(fields[1]), self.wn, self.tow - 2, nav_bits)

        self.file.close()
        raise StopIteration


class ICDTestVectors(PageIterator):

    def __init__(self, path):
        super().__init__()
        self.path = path

        # Load dataframe
        nav_msg_header = ['TOW', 'WN', 'SVID', 'NAVBits']
        nav_msg = pd.read_csv(self.path, header=None, names=nav_msg_header)

        # Adapt column types
        nav_msg.TOW = nav_msg.TOW.astype(int)
        nav_msg.WN = nav_msg.WN.astype(int)
        nav_msg.SVID = nav_msg.SVID.astype(int)

        self.data_iter = nav_msg.iterrows()

    def __next__(self) -> DataFormat:
        index, row = next(self.data_iter)
        nav_bits = BitArray(hex=row["NAVBits"])

        data = DataFormat(row['SVID'], row['WN'], row['TOW'], nav_bits)

        return data


class QascomTestOne(PageIterator):

    def __init__(self, path, svid):
        super().__init__()
        self.path = path
        self.svid = svid

        nav_msg_header = ['Date', 'Time', 'GNSS', 'SVID', 'WN', 'TOW', 'NavMessage']
        nav_msg = pd.read_csv(self.path, header=None, names=nav_msg_header)

        gnss_is_galileo = nav_msg.GNSS == 0
        svid_is_one = nav_msg.SVID == self.svid
        all_filters = gnss_is_galileo & svid_is_one
        nav_msg = nav_msg[all_filters]
        nav_msg = nav_msg.reset_index(drop=True)

        self.data_iter = nav_msg.iterrows()

    def __next__(self) -> (int, DataFormat):
        index, row = next(self.data_iter)
        data = DataFormat(row['SVID'], row['WN'], row['TOW'], BitArray(hex=row['NavMessage']))

        return data


class QascomTest(PageIterator):

    def __init__(self, path):
        super().__init__()
        self.path = path

        nav_msg_header = ['Date', 'Time', 'GNSS', 'SVID', 'WN', 'TOW', 'NavMessage']
        nav_msg = pd.read_csv(self.path, header=None, names=nav_msg_header)

        gnss_is_galileo = nav_msg.GNSS == 0
        nav_msg = nav_msg[gnss_is_galileo]
        nav_msg = nav_msg.reset_index(drop=True)

        self.data_iter = nav_msg.iterrows()

    def __next__(self) -> (int, DataFormat):
        index, row = next(self.data_iter)
        data = DataFormat(row['SVID'], row['WN'], row['TOW'], BitArray(hex=row['NavMessage']))

        return data

"""
Keeps the runs of tests/icd_test_vectors.py and tests/test_corner_cases.py out of the working tree.

While it runs, the receiver writes into its execution folder: OSNMA_last_KROOT.txt at each verified KROOT and
OSNMA_PublicKey_N.xml at each verified public key. One of these files is tracked by git
(tests/test_corner_cases/24_hours/OSNMA_PublicKey_1.xml) and was rewritten by every test run. `isolated` gives each
test a private copy of the key files of its execution folder, in a temporary folder that is deleted afterwards. The
recording itself is read where it is.

The logs stay in tests/logs/ by default, because the CI workflows validate the JSON files written there. Set the
environment variable OSNMA_TEST_LOGS_PATH to send them to another folder, for example outside a synchronized
folder: the two test files write about 580 MB of logs.
"""

import contextlib
import os
import shutil
import tempfile
from pathlib import Path

KEY_FILE_SUFFIXES = ('.xml', '.txt')
LOGS_PATH_VARIABLE = 'OSNMA_TEST_LOGS_PATH'


@contextlib.contextmanager
def isolated(config_dict: dict):
    """Yields a copy of the configuration whose execution folder is a private copy of the original one."""
    exec_path = Path(config_dict['exec_path'])
    with tempfile.TemporaryDirectory(prefix='osnma_test_', ignore_cleanup_errors=True) as folder:
        private_exec_path = Path(folder) / exec_path.name
        private_exec_path.mkdir()
        for file in exec_path.iterdir():
            if file.is_file() and file.suffix in KEY_FILE_SUFFIXES:
                shutil.copy(file, private_exec_path / file.name)
        config = dict(config_dict, exec_path=private_exec_path)
        logs_root = os.environ.get(LOGS_PATH_VARIABLE)
        if logs_root and 'logs_path' in config_dict:
            config['logs_path'] = Path(logs_root) / Path(config_dict['logs_path']).name
        yield config

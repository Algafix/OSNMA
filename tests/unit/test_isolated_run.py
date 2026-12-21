"""Unit tests for tests.isolated_run: receiver runs use a private copy of execution-folder key files."""

from pathlib import Path

from tests.isolated_run import isolated, LOGS_PATH_VARIABLE


def make_exec_folder(tmp_path: Path) -> Path:
    folder = tmp_path / 'scenario'
    folder.mkdir()
    (folder / 'OSNMA_PublicKey_1.xml').write_text('public key')
    (folder / 'OSNMA_MerkleTree.xml').write_text('merkle tree')
    (folder / 'OSNMA_start_KROOT.txt').write_text('kroot')
    (folder / 'recording.sbf').write_bytes(b'\x00' * 16)
    (folder / 'subfolder').mkdir()
    return folder


def test_key_files_are_copied_and_the_recording_is_not(tmp_path, monkeypatch):
    monkeypatch.delenv(LOGS_PATH_VARIABLE, raising=False)
    folder = make_exec_folder(tmp_path)
    config = {'exec_path': folder, 'scenario_path': folder / 'recording.sbf', 'pubk_name': 'OSNMA_PublicKey_1.xml'}

    with isolated(config) as run_config:
        private = Path(run_config['exec_path'])
        assert private != folder and private.name == folder.name
        assert sorted(file.name for file in private.iterdir()) == [
            'OSNMA_MerkleTree.xml', 'OSNMA_PublicKey_1.xml', 'OSNMA_start_KROOT.txt']
        assert (private / 'OSNMA_PublicKey_1.xml').read_text() == 'public key'
        # Everything but the execution folder is passed on unchanged
        assert run_config['scenario_path'] == config['scenario_path']
        assert run_config['pubk_name'] == 'OSNMA_PublicKey_1.xml'

    assert config['exec_path'] == folder, 'the configuration of the caller is not modified'


def test_what_the_run_writes_stays_out_of_the_original_folder(tmp_path, monkeypatch):
    monkeypatch.delenv(LOGS_PATH_VARIABLE, raising=False)
    folder = make_exec_folder(tmp_path)
    before = {file.name: file.read_bytes() for file in folder.iterdir() if file.is_file()}

    with isolated({'exec_path': folder}) as run_config:
        private = Path(run_config['exec_path'])
        (private / 'OSNMA_PublicKey_1.xml').write_text('rewritten by the run')
        (private / 'OSNMA_last_KROOT.txt').write_text('written by the run')

    after = {file.name: file.read_bytes() for file in folder.iterdir() if file.is_file()}
    assert after == before
    assert not private.exists(), 'the private copy is deleted afterwards'


def test_logs_stay_where_they_are_unless_the_variable_is_set(tmp_path, monkeypatch):
    folder = make_exec_folder(tmp_path)
    config = {'exec_path': folder, 'logs_path': tmp_path / 'logs' / 'corner_cases_logs'}

    monkeypatch.delenv(LOGS_PATH_VARIABLE, raising=False)
    with isolated(config) as run_config:
        assert run_config['logs_path'] == config['logs_path']

    monkeypatch.setenv(LOGS_PATH_VARIABLE, str(tmp_path / 'elsewhere'))
    with isolated(config) as run_config:
        assert run_config['logs_path'] == tmp_path / 'elsewhere' / 'corner_cases_logs'
    with isolated({'exec_path': folder}) as run_config:
        assert 'logs_path' not in run_config

import hashlib
import io
import sys
import tempfile
import pytest
from pathlib import Path
from icoscp_obspack.utils import get_hash_sum, output_logged_to

test_files_data = {
    "empty_file": b"",
    "hello_world": b"hello world",
    "binary_file": b"\x00\x01\x02\x03\xff",
}


@pytest.fixture(scope="module")
def tmp_files():
    """Create temporary files for all test cases."""
    files = {}
    for name, content in test_files_data.items():
        tmp = tempfile.NamedTemporaryFile(delete=False)
        tmp.write(content)
        tmp.flush()
        files[name] = Path(tmp.name)
    yield files
    # Cleanup
    for f in files.values():
        f.unlink(missing_ok=True)


@pytest.mark.parametrize("file_key", list(test_files_data.keys()))
def test_get_hash_sum(file_key, tmp_files):
    """Check SHA256 hash output for multiple file types."""
    content = test_files_data[file_key]
    expected_hash = hashlib.sha256(content).hexdigest()
    result = get_hash_sum(tmp_files[file_key])
    assert result == expected_hash


def test_the_output_goes_to_the_terminal_and_to_the_log(capsys, monkeypatch, tmp_path):
    log = tmp_path / 'log.txt'
    monkeypatch.setattr(sys, 'stdin', io.StringIO('\n'))
    with output_logged_to(log):
        print('Station ARN (1/40)')
        print('an error message', file=sys.stderr)
        input('Press Enter to continue...')

    terminal = capsys.readouterr()
    assert 'Station ARN (1/40)' in terminal.out
    assert 'Press Enter to continue...' in terminal.out
    assert 'an error message' in terminal.err
    logged = log.read_text()
    for text in ['Station ARN (1/40)', 'an error message', 'Press Enter to continue...']:
        assert text in logged


def test_an_error_that_ends_the_run_is_logged_and_the_streams_are_restored(tmp_path):
    log = tmp_path / 'log.txt'
    stdout, stderr = sys.stdout, sys.stderr
    with pytest.raises(ValueError), output_logged_to(log):
        raise ValueError('no data for station ARN')

    assert 'ValueError: no data for station ARN' in log.read_text()
    assert (sys.stdout, sys.stderr) == (stdout, stderr)

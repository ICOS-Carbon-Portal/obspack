# Standard library imports.
import hashlib
import sys
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TextIO

# Related third party imports.
import pandas as pd


class _Tee:
    """A text stream writing to a terminal stream and to a log file at the same time."""

    def __init__(self, terminal: TextIO, log: TextIO):
        self.terminal = terminal
        self.log = log

    def write(self, text: str) -> int:
        self.terminal.write(text)
        self.log.write(text)
        return len(text)

    def flush(self) -> None:
        self.terminal.flush()
        self.log.flush()

    def __getattr__(self, name: str) -> Any:
        # Anything else (isatty, fileno, encoding, ...) is the terminal's.
        return getattr(self.terminal, name)


@contextmanager
def output_logged_to(path: Path) -> Iterator[None]:
    """
    Write everything printed to the terminal, warnings and errors included, to the file `path`
    as well. The file is line-buffered, so that it is complete up to the last line even when the
    application is interrupted, and an error that ends the application is logged with its
    traceback before it reaches the terminal.
    """
    with open(path, 'w', buffering=1, encoding='utf-8') as log:
        stdout, stderr = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = _Tee(stdout, log), _Tee(stderr, log)
        try:
            yield
        except BaseException:
            log.write(traceback.format_exc())
            raise
        finally:
            sys.stdout, sys.stderr = stdout, stderr


def timeit(previous_time: datetime, message: str, print_msg: bool) -> datetime:
    """
    Print the time elapsed since the previous time and the current time.
    :param `previous_time`:
        A datetime object representing the previous time.
    :param `message`:
        A message to print along with the elapsed time.
    """
    current_time = datetime.now(tz=timezone.utc)
    elapsed_time = current_time - previous_time
    message_elapsed_time = f"{elapsed_time.total_seconds():6.2f} seconds"
    if print_msg:
        print(f'      {message:<100}{message_elapsed_time:>16}')
    return current_time

def get_hash_sum(path: Path) -> str:
    """Calculate and return hash-sum of given file."""
    if not path.exists():
        raise ValueError('A valid file path must be provided.')
    with open(file=path, mode='rb') as f_hdl:
        data = f_hdl.read()
    return hashlib.sha256(data).hexdigest()

def year_fraction(date_and_time: pd.Timestamp | datetime):
    start = datetime(date_and_time.year, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    end = datetime(date_and_time.year + 1, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    year_fraction = (date_and_time - start) / (end - start)
    return date_and_time.year + year_fraction

def extract_temporal_components(date_and_time: pd.Timestamp, offset_in_sec: int | float = 0):
    date_and_time_with_offset = date_and_time + timedelta(seconds=offset_in_sec)
    return [
        date_and_time_with_offset.year, date_and_time_with_offset.month, date_and_time_with_offset.day,
        date_and_time_with_offset.hour, date_and_time_with_offset.minute,
        date_and_time_with_offset.second]

def t2dt(timepoint: float) -> datetime:
    """Convert a fractional year timestamp to a datetime object."""
    year = int(timepoint)
    remainder = timepoint - year
    boy = datetime(year, 1, 1)
    eoy = datetime(year + 1, 1, 1)
    seconds = remainder * (eoy - boy).total_seconds()
    return boy + timedelta(seconds=seconds)

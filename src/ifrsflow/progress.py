"""A moving line in the terminal while waiting for a server.

There is no percentage, because nearly all of the time goes to waiting for the server to
answer, and it does not tell how long that takes.
"""
from __future__ import annotations

import logging
import shutil
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

log = logging.getLogger(__name__)
WIDTH = 12  # of the bar
INTERVAL = 0.1  # seconds between two pictures


def bar(step: int) -> str:
    """A block moving back and forth: [===         ], [ ===        ], ..."""
    room = WIDTH - 3
    place = room - abs(room - step % (2 * room))
    return f"[{' ' * place}==={' ' * (room - place)}]"


@contextmanager
def waiting(text: str, keep: bool = True) -> Iterator[None]:
    """Show `text` with a moving bar and the seconds passed until the block ends. `keep`
    leaves a line with the time it took. Output to a file gets the text only."""
    out = sys.stderr
    if not out.isatty():
        log.info(text)
        yield
        return

    start = time.monotonic()
    done = threading.Event()

    def write(line: str, end: str = "") -> None:
        width = shutil.get_terminal_size().columns - 1  # a longer line would wrap
        out.write(f"\r{line[:width]:<{width}}{end}")
        out.flush()

    def draw() -> None:  # in a thread of its own, because the download blocks this one
        step = 0
        while not done.is_set():
            write(f"{bar(step)} {time.monotonic() - start:3.0f} s  {text}")
            step += 1
            done.wait(INTERVAL)

    thread = threading.Thread(target=draw, daemon=True)
    thread.start()
    result = "failed"
    try:
        yield
        result = "done"
    finally:
        done.set()
        thread.join()
        write("", "\r")
        if keep:
            write(f"{text}: {result} in {time.monotonic() - start:.0f} s", "\n")

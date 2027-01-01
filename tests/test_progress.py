from __future__ import annotations

import io
import logging
import time
from types import SimpleNamespace

import pytest

from ifrsflow import progress


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def terminal(monkeypatch):
    out = Terminal()
    monkeypatch.setattr(progress, "sys", SimpleNamespace(stderr=out))
    monkeypatch.setattr(progress, "INTERVAL", 0.001)
    return out


def test_the_bar_moves_back_and_forth():
    pictures = [progress.bar(i) for i in range(19)]
    assert pictures[0] == pictures[18] == "[===         ]"
    assert pictures[9] == "[         ===]"
    assert {len(p) for p in pictures} == {14}


def test_a_line_stays_when_the_download_is_done(terminal):
    with progress.waiting("downloading X"):
        time.sleep(0.05)
    assert "[ ===        ]" in terminal.getvalue()
    assert terminal.getvalue().rstrip().endswith("downloading X: done in 0 s")
    with progress.waiting("looking up Y", keep=False):
        pass
    assert "Y: done" not in terminal.getvalue()


def test_an_error_stops_the_bar_and_goes_on(terminal):
    with pytest.raises(OSError), progress.waiting("downloading X"):
        raise OSError
    assert "downloading X: failed in 0 s" in terminal.getvalue()
    size = len(terminal.getvalue())
    time.sleep(0.02)
    assert len(terminal.getvalue()) == size


def test_long_lines_are_cut_to_the_window(terminal, monkeypatch):
    monkeypatch.setenv("COLUMNS", "40")
    with progress.waiting("x" * 200):
        pass
    assert "x" * 39 in terminal.getvalue()
    assert max(len(line) for line in terminal.getvalue().replace("\n", "\r").split("\r")) < 40


def test_no_moving_line_in_a_file(monkeypatch, caplog):
    out = io.StringIO()
    monkeypatch.setattr(progress, "sys", SimpleNamespace(stderr=out))
    with caplog.at_level(logging.INFO), progress.waiting("downloading X"):
        pass
    assert out.getvalue() == "" and "downloading X" in caplog.text

"""What ? opens is there: README headings and man page sections."""
import importlib.machinery
import importlib.util
import os
import re
import subprocess

import pytest

import tw_docs
from conftest import REPO


def test_every_tab_has_docs():
    loader = importlib.machinery.SourceFileLoader("shell", str(REPO / "tw-tweak"))
    shell = importlib.util.module_from_spec(importlib.util.spec_from_loader("shell", loader))
    loader.exec_module(shell)
    assert [n for n, _ in shell.TABS] == list(tw_docs.DOCS)


@pytest.mark.parametrize("tab", tw_docs.DOCS)
def test_the_places_exist(tab):
    heading, *pages = tw_docs.DOCS[tab]
    path = tw_docs.readme()
    assert path.read_text().splitlines()[tw_docs.heading_line(path, heading) - 1] == f"## {heading}"
    for page, place in filter(None, pages):
        man = subprocess.run(["man", page], capture_output=True, text=True, env=dict(os.environ, MANWIDTH="90", MANPAGER="cat"))
        if man.returncode:
            pytest.skip("no man pages here")
        assert re.search(rf"^ *{re.escape(place)}$", man.stdout, re.M)


def test_keys(tui, box, tmp_path, monkeypatch):
    """? then ? or m runs the pager; another key goes back, and the app goes on."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name in ("less", "man"):
        (bin_ / name).write_text(f'#!/bin/sh\necho "{name} $* [$MANPAGER]" >> {tmp_path}/ran\n')
        (bin_ / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    code, out = tui([b"?", b"?", b"?", b"m", b"?", b"f", b"?", b"x", b"q"], ["contexts"])
    ran = (tmp_path / "ran").read_text()
    assert code == 0 and "Read about it" in out
    assert "README.md" in ran and "man taskrc [less '+/^ *CONTEXT$']" in ran and "man task [less '+/^ *FILTER$']" in ran

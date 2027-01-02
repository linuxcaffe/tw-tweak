"""Everything runs against a real `task` with a throwaway HOME, TASKRC and data."""
import os
import pty
import select
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.dont_write_bytecode = True


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A home folder with its own .taskrc, including ~/.task/config/urgency.rc."""
    config = tmp_path / ".task" / "config"
    config.mkdir(parents=True)
    (config / "urgency.rc").write_text("")
    (tmp_path / ".taskrc").write_text(
        f"data.location={tmp_path}/.task\nhooks=off\nconfirmation=no\nverbose=nothing\n"
        f"include {config}/urgency.rc\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TASKRC", str(tmp_path / ".taskrc"))
    monkeypatch.delenv("TASKDATA", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    state = tmp_path / ".local/state/tw-tweak"
    state.mkdir(parents=True)
    (state / "tab").write_text("urgency\n")     # where the app opens when a test names no tab
    return tmp_path


@pytest.fixture
def tui(box):
    def run(keys, args=(), size=(24, 120)):
        """Run the real program in a pty and send keys; return (exit code, what it printed)."""
        pid, fd = pty.fork()
        if pid == 0:
            os.environ.update(TERM="xterm-256color", LINES=str(size[0]), COLUMNS=str(size[1]))
            os.execv(sys.executable, [sys.executable, "-B", str(REPO / "tw-tweak"), *args])
        out = b""

        def drain(quiet, limit=10):
            """Read until nothing has come for quiet seconds."""
            nonlocal out
            end = time.time() + limit
            while time.time() < end and select.select([fd], [], [], quiet if out else limit)[0]:
                try:
                    out += os.read(fd, 65536)
                except OSError:
                    return

        drain(0.4)
        for key in keys:
            os.write(fd, key)
            drain(0.4 if key in (b"0", b"1", b"2", b"3", b"4", b"5", b"6", b"7") else 0.08)
        drain(0.5)
        for _ in range(50):
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            time.sleep(0.1)
        else:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
            pytest.fail("still running after the last key: " + out.decode(errors="replace")[-500:])
        text = out.decode(errors="replace")
        assert "Traceback" not in text, text
        return os.waitstatus_to_exitcode(status), text
    return run

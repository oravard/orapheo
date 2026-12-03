import os

import pytest

# Tests must never reach the desktop session: Qt would register tray icons on the real panel
# (COSMIC then keeps a grey ghost for each one) and send real notifications. Set before any
# Qt import; subprocesses (MCP test servers) inherit it too.
os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent/aivoicecontrol-tests"
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def isolated_state_dir(tmp_path, monkeypatch):
    """Keep the latency log (and any other state file) out of the user's real state directory."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

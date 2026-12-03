import pytest


@pytest.fixture(autouse=True)
def isolated_state_dir(tmp_path, monkeypatch):
    """Keep the latency log (and any other state file) out of the user's real state directory."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

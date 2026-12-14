"""Variables of the session set by the assistant (session_env.py): the windows the user opens
themselves reachable by the Craft applications' agents; its own files only, taken away after."""

import sys

import pytest

from aivoicecontrol import session_env

LINUX = pytest.mark.skipif(sys.platform == "win32", reason="Linux session files")

ENV = {"CRAFT_FLAGS": "AI-MCP", "CRAFT_MCP_DIR": "/home/u/.cache/aivoicecontrol/connectors/agents"}


@LINUX
def test_session_files_written_then_taken_away(tmp_path):
    home, config = tmp_path / "home", tmp_path / "home" / ".config"
    home.mkdir()
    bashrc = home / ".bashrc"
    bashrc.write_text('if [ -d ~/.bashrc.d ]; then\n\tfor rc in ~/.bashrc.d/*; do . "$rc"; done\nfi\n')
    session_env.apply(ENV, home=home, config_home=config)
    environment_d = config / "environment.d" / "60-aivoicecontrol-craft.conf"
    assert "CRAFT_FLAGS=AI-MCP\nCRAFT_MCP_DIR=/home/u/.cache/aivoicecontrol/connectors/agents\n" in (
        environment_d.read_text()
    )
    shell = home / ".bashrc.d" / "aivoicecontrol-craft.sh"
    assert "export CRAFT_MCP_DIR='/home/u/.cache/aivoicecontrol/connectors/agents'" in shell.read_text()
    assert "AIVoiceControl" in shell.read_text().splitlines()[0]  # says whose it is
    session_env.apply(None, home=home, config_home=config)
    assert not environment_d.exists() and not shell.exists()
    assert bashrc.read_text().startswith("if [ -d ~/.bashrc.d ]")  # the user's own: never edited


@LINUX
def test_no_shell_file_when_the_shell_does_not_read_the_folder(tmp_path):
    home = tmp_path / "home"
    (home / ".bashrc.d").mkdir(parents=True)
    (home / ".bashrc").write_text("alias ll='ls -l'\n")
    session_env.apply(ENV, home=home, config_home=home / ".config")
    assert not (home / ".bashrc.d" / "aivoicecontrol-craft.sh").exists()
    assert (home / ".config" / "environment.d" / "60-aivoicecontrol-craft.conf").exists()


@LINUX
def test_tests_never_touch_the_real_session(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    session_env.apply(ENV)  # AIVC_TESTS_NO_DESKTOP (conftest): nothing written
    assert not any(tmp_path.iterdir())


class FakeRegistry:
    """The few winreg calls session_env makes, on a dict."""

    HKEY_CURRENT_USER, KEY_READ, KEY_WRITE, REG_SZ = 1, 2, 4, 1

    def __init__(self, values):
        self.values = dict(values)

    def OpenKey(self, *args):
        registry = self

        class Key:
            def __enter__(self):
                return registry

            def __exit__(self, *exc):
                return False

        return Key()

    def QueryValueEx(self, key, name):
        if name not in self.values:
            raise OSError(name)
        return self.values[name], self.REG_SZ

    def SetValueEx(self, key, name, reserved, kind, value):
        self.values[name] = value

    def DeleteValue(self, key, name):
        del self.values[name]


def test_windows_user_variables_set_then_only_the_assistants_removed(monkeypatch):
    registry = FakeRegistry({"Path": "C:\\x", "CRAFT_FLAGS": "OTHER"})
    monkeypatch.setitem(sys.modules, "winreg", registry)
    told = []
    monkeypatch.setattr(session_env, "_broadcast", lambda: told.append(1))
    monkeypatch.setattr(session_env, "_own_dir", lambda: "C:\\cache\\agents")
    session_env._apply_windows({"CRAFT_FLAGS": "OTHER,AI-MCP", "CRAFT_MCP_DIR": "C:\\cache\\agents"})
    assert registry.values == {
        "Path": "C:\\x",
        "CRAFT_FLAGS": "OTHER,AI-MCP",
        "CRAFT_MCP_DIR": "C:\\cache\\agents",
    }
    assert told == [1]  # Explorer told: programs started from now on get them
    session_env._apply_windows({"CRAFT_FLAGS": "OTHER,AI-MCP", "CRAFT_MCP_DIR": "C:\\cache\\agents"})
    assert told == [1]  # unchanged: nobody told
    session_env._apply_windows(None)
    assert registry.values == {"Path": "C:\\x", "CRAFT_FLAGS": "OTHER"}  # the user's own flag kept
    registry.values["CRAFT_MCP_DIR"] = "D:\\someone-elses"
    session_env._apply_windows(None)
    assert registry.values["CRAFT_MCP_DIR"] == "D:\\someone-elses"  # not the assistant's: kept

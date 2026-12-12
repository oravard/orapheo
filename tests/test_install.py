import subprocess
import sys
from pathlib import Path

import pytest

from aivoicecontrol import install
from aivoicecontrol.instance import acquire_instance_lock


@pytest.fixture
def xdg(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path


def test_desktop_entry_runs_the_tray():
    entry = install.desktop_entry(Path("/opt/bin/aivc"))
    assert "Exec=/opt/bin/aivc tray\n" in entry
    assert "Icon=aivoicecontrol\n" in entry
    assert "Autostart" not in entry
    assert "X-GNOME-Autostart-enabled=true" in install.desktop_entry(Path("/x"), autostart=True)


def test_install_and_uninstall(xdg):
    written = install.install(Path("/opt/bin/aivc"))
    assert install.desktop_file_path() in written and install.autostart_file_path() in written
    assert str(install.desktop_file_path()).startswith(str(xdg))
    assert install.icon_path().read_bytes()[:4] == b"\x89PNG"
    assert set(install.uninstall()) == set(written)
    assert install.uninstall() == []


def test_install_without_autostart_removes_previous_one(xdg):
    install.install(Path("/opt/bin/aivc"))
    install.install(Path("/opt/bin/aivc"), autostart=False)
    assert install.desktop_file_path().exists()
    assert not install.autostart_file_path().exists()


def test_udev_rules_scan(tmp_path):
    (tmp_path / "99-other.rules").write_text('KERNEL=="uinput", MODE="0660"\n', encoding="utf-8")
    (tmp_path / "50-unrelated.rules").write_text('KERNEL=="sda"\n', encoding="utf-8")
    assert install.udev_rules_granting_uinput((tmp_path, tmp_path / "missing")) == [
        tmp_path / "99-other.rules"
    ]


def test_aivc_executable_is_found():
    assert install.aivc_executable().name == "aivc"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX lock")
def test_second_instance_is_refused(tmp_path):
    lock = tmp_path / "instance.lock"
    assert acquire_instance_lock(lock)
    other = subprocess.run(
        [sys.executable, "-c", f"from aivoicecontrol.instance import acquire_instance_lock as a; "
         f"print(a(__import__('pathlib').Path({str(lock)!r})))"],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert other.stdout.strip() == "False"

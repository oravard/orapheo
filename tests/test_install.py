import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from orapheo import install
from orapheo.instance import acquire_instance_lock
from orapheo.platform.windows import integration

linux_only = pytest.mark.skipif(os.name == "nt", reason="XDG desktop entries")
windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows shortcuts")


@pytest.fixture
def xdg(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))  # Windows: Start menu
    return tmp_path


@linux_only
def test_desktop_entry_runs_the_tray():
    entry = install.desktop_entry(Path("/opt/bin/orapheo"))
    assert "Exec=/opt/bin/orapheo tray\n" in entry
    assert "Icon=orapheo\n" in entry
    assert "Autostart" not in entry
    assert "X-GNOME-Autostart-enabled=true" in install.desktop_entry(Path("/x"), autostart=True)


def test_install_and_uninstall(xdg):
    exe = xdg / "venv" / "orapheo"
    written = install.install(exe)
    assert install.launcher_path() in written and install.autostart_path() in written
    assert all(str(path).startswith(str(xdg)) for path in written)
    if os.name == "nt":
        for path in (install.launcher_path(), install.autostart_path()):
            target, arguments = integration.read_shortcut(path)
            assert Path(target) == exe.with_name("pythonw.exe") and arguments == "-m orapheo tray"
        assert install.icon_path().read_bytes()[:4] == b"\0\0\1\0"  # .ico
    else:
        assert f"Exec={exe} tray" in install.launcher_path().read_text(encoding="utf-8")
        assert install.icon_path().read_bytes()[:4] == b"\x89PNG"
    assert set(install.uninstall()) == set(written)
    assert install.uninstall() == []


def test_install_without_autostart_removes_previous_one(xdg):
    install.install(xdg / "orapheo")
    install.install(xdg / "orapheo", autostart=False)
    assert install.launcher_path().exists()
    assert not install.autostart_path().exists()


def test_entries_of_the_old_name_removed(xdg):
    """AIVoiceControl's launcher, autostart entry and icon start a program that no longer
    exists after the renaming: removed by ``orapheo setup`` (and by ``--remove``)."""
    old = install.old_paths()
    assert all("aivoicecontrol" in path.name.lower() for path in old)
    for path in old:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("old")
    install.install(xdg / "orapheo")
    assert not any(path.exists() for path in old)
    old[0].write_text("old")
    assert old[0] in install.uninstall()


@windows_only
def test_shortcut_with_quotes_and_accents(tmp_path):
    path = tmp_path / "l'été" / "Raccourci.lnk"
    integration.write_shortcut(
        path, Path(r"C:\Program Files\x\pythonw.exe"), "-m orapheo tray",
        icon=tmp_path / "i.ico", description="Dictée", workdir=tmp_path,
    )  # fmt: skip
    assert integration.read_shortcut(path) == (r"C:\Program Files\x\pythonw.exe", "-m orapheo tray")


def test_icon_file_holds_each_size():
    data = integration.ico_bytes({16: b"a" * 5, 256: b"b" * 7})
    assert struct.unpack_from("<HHH", data) == (0, 1, 2)
    first = struct.unpack_from("<BBBBHHII", data, 6)
    second = struct.unpack_from("<BBBBHHII", data, 22)
    assert first[:2] == (16, 16) and first[6:] == (5, 38)
    assert second[:2] == (0, 0) and second[6:] == (7, 43)  # 0: 256 pixels
    assert data[38:] == b"aaaaabbbbbbb"


def test_visual_cpp_runtime_version():
    assert integration.vc_runtime_problem((14, 44, 35211, 0)) is None
    assert integration.vc_runtime_problem((14, 34, 31938, 0)) == (
        "runtime Visual C++ trop ancien (14.34.31938.0, il faut 14.40 ou plus)"
    )
    if os.name == "nt":  # the machine running the tests: onnxruntime is loaded, so it does
        assert integration.vc_runtime_problem() is None
        assert install.startup_problem() is None
    else:
        assert install.startup_problem() is None  # nothing to check


@linux_only
def test_udev_rules_scan(tmp_path):
    (tmp_path / "99-other.rules").write_text('KERNEL=="uinput", MODE="0660"\n', encoding="utf-8")
    (tmp_path / "50-unrelated.rules").write_text('KERNEL=="sda"\n', encoding="utf-8")
    assert install.udev_rules_granting_uinput((tmp_path, tmp_path / "missing")) == [
        tmp_path / "99-other.rules"
    ]


def test_orapheo_executable_is_found():
    assert install.orapheo_executable().stem.lower() == "orapheo"  # orapheo.EXE on Windows (PATHEXT)


def test_second_instance_is_refused(tmp_path):
    lock = tmp_path / "instance.lock"
    assert acquire_instance_lock(lock)
    other = subprocess.run(
        [sys.executable, "-c", f"from orapheo.instance import acquire_instance_lock as a; "
         f"print(a(__import__('pathlib').Path({str(lock)!r})))"],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert other.stdout.strip() == "False"


def test_commands_for_the_keyboard_access(monkeypatch):
    evdev_hotkey = pytest.importorskip("orapheo.platform.linux.evdev_hotkey")
    monkeypatch.setattr(install.sys, "platform", "linux")
    keyboards, typing, groups = [("/dev/input/event3", "Keyboard")], [True], {"input"}
    monkeypatch.setattr(evdev_hotkey, "list_keyboards", lambda: keyboards)
    monkeypatch.setattr(install.os, "access", lambda *_: typing[0])
    monkeypatch.setattr(install, "_groups", lambda: groups)
    assert install.keyboard_commands() == []
    typing[0] = False
    assert install.keyboard_commands() == install.udev_commands()
    keyboards.clear()
    assert install.keyboard_commands() == [install.INPUT_GROUP_COMMAND, *install.udev_commands()]

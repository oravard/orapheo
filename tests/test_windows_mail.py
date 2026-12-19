"""Mail on Windows: Thunderbird's profile and program, started with its arguments; keys
pressed in the window in front (« ctrl+Entrée » sends)."""

import os
from pathlib import Path

import pytest

from aivoicecontrol import contacts, mailstore
from aivoicecontrol.desktop import keys
from aivoicecontrol.desktop.applications import App
from aivoicecontrol.mcp_servers import apps
from aivoicecontrol.platform.windows.keypress import KEYEVENTF_EXTENDEDKEY, KeyNotOnLayout, events_for
from aivoicecontrol.platform.windows.sendinput import KEYEVENTF_KEYUP

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows")


def test_keys_as_windows_events():
    layout = {"s": (0x53, 0), "@": (0x30, 6), "A": (0x41, 1)}  # « @ »: AltGr+à on a French layout

    def codes(text):
        return [(vk, flags) for vk, _, flags in events_for(keys.parse(text), layout.get, lambda vk: 0)]

    up = KEYEVENTF_KEYUP
    assert codes("ctrl+Entrée") == [(0xA2, 0), (0x0D, 0), (0x0D, up), (0xA2, up)]
    assert codes("ctrl+s") == [(0xA2, 0), (0x53, 0), (0x53, up), (0xA2, up)]
    assert codes("@") == [(0xA2, 0), (0xA4, 0), (0x30, 0), (0x30, up), (0xA4, up), (0xA2, up)]
    ext = KEYEVENTF_EXTENDEDKEY
    assert codes("haut") == [(0x26, ext), (0x26, up | ext)]  # arrows are extended keys
    with pytest.raises(KeyNotOnLayout, match="absente de la disposition"):
        codes("ctrl+t")  # not on this layout


@windows_only
def test_thunderbird_profile_and_process():
    assert Path(contacts.THUNDERBIRD_HOMES[0]) == Path(os.environ["APPDATA"]) / "Thunderbird"
    assert isinstance(mailstore.thunderbird_running(), bool)


@windows_only
def test_program_of_a_start_menu_entry():
    from aivoicecontrol.platform.windows.apps import program_of

    system = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}"  # FOLDERID_System
    notepad = program_of(App(f"{system}\\notepad.exe", Path("."), "Bloc-notes (ancien)"))
    assert notepad is not None and notepad.name.lower() == "notepad.exe" and notepad.is_file()
    assert program_of(App("Microsoft.WindowsCalculator_8wekyb3d8bbwe!App", Path("."), "Calculatrice")) is None


@windows_only
def test_started_with_arguments_or_by_windows(monkeypatch):
    from aivoicecontrol.platform.windows import apps as windows_apps

    started, opened = [], []
    monkeypatch.setattr(apps, "_detached", lambda cmd, app=None, env=None: started.append(cmd))
    monkeypatch.setattr(apps.os, "startfile", opened.append, raising=False)
    monkeypatch.setattr(apps, "WINDOWS", True)
    bird = App("D78BF5DD33499EC2", Path("."), "Thunderbird")
    monkeypatch.setattr(windows_apps, "program_of", lambda app: Path("C:/TB/thunderbird.exe"))
    apps.launch_args(bird, ["-compose", "to='a@b.fr'"])
    assert started == [[str(Path("C:/TB/thunderbird.exe")), "-compose", "to='a@b.fr'"]]
    monkeypatch.setattr(windows_apps, "program_of", lambda app: None)
    apps.launch_with(bird, "mailto:a@b.fr")
    assert opened == ["mailto:a@b.fr"]  # the program Windows opens it with
    with pytest.raises(Exception, match="introuvable"):
        apps.launch_args(bird, ["-compose", "x"])

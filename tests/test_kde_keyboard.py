"""The layout chosen in KDE's settings, followed while typing. What KWin makes of the file was
checked on a real one (PLAN.md, « Bureau KDE »)."""

import ctypes.util
import sys

import pytest

if sys.platform != "linux":
    pytest.skip("KDE only", allow_module_level=True)

from evdev import ecodes as e

from orapheo.platform.linux import kde_keyboard, layouts, xkb
from orapheo.platform.linux.xkb import KeyStroke, LayoutName

needs_xkb = pytest.mark.skipif(not ctypes.util.find_library("xkbcommon"), reason="libxkbcommon missing")


@pytest.fixture
def kde(tmp_path, monkeypatch):
    """A KDE session with settings of its own; ``kde(text)`` writes the user's kxkbrc."""
    own, system = tmp_path / "own", tmp_path / "system"
    own.mkdir()
    system.mkdir()
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(own))
    monkeypatch.setenv("XDG_CONFIG_DIRS", f"{tmp_path / 'none'}:{system}")
    monkeypatch.setenv("XKB_DEFAULT_LAYOUT", "fr")
    monkeypatch.setenv("XKB_DEFAULT_VARIANT", "oss")
    cosmic = tmp_path / "xkb_config"  # left by a COSMIC session
    cosmic.write_text('(layout: "es", variant: "")', encoding="utf-8")
    monkeypatch.setattr(xkb, "COSMIC_XKB_CONFIG", cosmic)
    monkeypatch.setattr(kde_keyboard, "layout_in_use", lambda: pytest.fail("asked for a single layout"))

    def write(text, folder=own):
        (folder / "kxkbrc").write_text(text, encoding="utf-8")

    write.system = system
    return write


def test_chosen_layout_wins_over_the_session_and_cosmic(kde):
    kde("[$Version]\nupdate_info=x\n\n[Layout]\nLayoutList=de\nOptions=eurosign:e\nUse=false\n")
    assert layouts.detect_layout() == LayoutName("de", options="eurosign:e")


@pytest.mark.parametrize(
    "text", ["", "[$Version]\nupdate_info=x\n", "[Layout]\nVariantList=bepo\nUse=true\n"]
)
def test_nothing_chosen_is_the_layout_of_the_session(kde, text):
    kde(text)
    assert layouts.detect_layout() == LayoutName("fr", "oss")


def test_other_desktops_keep_cosmic_settings(kde, monkeypatch):
    kde("[Layout]\nLayoutList=de\n")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "COSMIC")
    assert layouts.detect_layout() == LayoutName("es")
    assert layouts.desktop_layouts() is None


def test_administrator_settings_completed_by_the_user(kde):
    kde("[Layout]\nLayoutList[$i]=fr\nVariantList=bepo\nOptions=caps:none\n", kde.system)
    kde("[Other]\nLayoutList=it\n[Layout]\nOptions=eurosign:e\n")
    assert kde_keyboard.chosen_layouts() == ([("fr", "bepo")], "eurosign:e")


def test_several_layouts_the_one_in_use(kde, monkeypatch):
    kde("[Layout]\nLayoutList=fr,us,de,es,it\nVariantList=oss,,nodeadkeys\n")
    names = []
    for index in (0, 1, 2, 3, 4):
        monkeypatch.setattr(kde_keyboard, "layout_in_use", lambda index=index: index)
        names.append(str(layouts.detect_layout()))
    assert names == ["fr(oss)", "us", "de(nodeadkeys)", "es", "fr(oss)"]  # KWin keeps four of them


def test_without_a_bus_the_first_layout_and_no_change(monkeypatch):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/nonexistent")
    assert kde_keyboard.layout_in_use() == 0
    assert not kde_keyboard.use_layout(1)


def test_going_to_another_layout_by_its_position(kde, monkeypatch):
    kde("[Layout]\nLayoutList=us,fr\nVariantList=,oss\n")
    monkeypatch.setattr(kde_keyboard, "layout_in_use", lambda: 0)
    asked = []
    monkeypatch.setattr(kde_keyboard, "use_layout", lambda index: asked.append(index) or True)
    slept = []
    desktop = layouts.KdeLayouts(sleep=slept.append)
    desktop.in_use()
    assert desktop.use(LayoutName("fr", "oss"), emit=None) and asked == [1]
    assert len(slept) == 2  # KWin reads the keys and the bus separately: the keys before, first


@needs_xkb
def test_follower_sees_a_change_of_the_settings(kde):
    current = layouts.desktop_layouts().current
    assert current().layout == LayoutName("fr", "oss")
    kde("[Layout]\nLayoutList=us\n")
    assert current().strokes_for("a") == [KeyStroke(e.KEY_A)]
    kde("[Layout]\nLayoutList=fr\n")
    assert current().strokes_for("a") == [KeyStroke(e.KEY_Q)]

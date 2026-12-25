"""Numbers on the screen (« montre les numéros », « clique 12 »): which elements get one and
where (desktop/badges.py), the program drawing them (desktop/overlay.py), the tools."""

import asyncio
import dataclasses
import json
import subprocess
import sys
import time
from typing import ClassVar

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from test_desktop import FakeAccessibility, FakeCompositor, node, window
from test_desktop import screen as screen  # the fixture

from orapheo.agent.quick import QUICK_MODEL, QuickPaths, compile_pattern
from orapheo.config import PermissionsConfig
from orapheo.desktop import atspi, badges, irreversible, wayland
from orapheo.desktop.overlay import on_screen
from orapheo.i18n import get_rules

SEEN = 1 << atspi.ENABLED | 1 << atspi.SHOWING | 1 << atspi.VISIBLE


def seen(role, name="", *children, states=SEEN, **options):
    found = node(role, name, children=children, **options)
    found.states, found.interfaces = states, [atspi.ACTION]
    return found


# --- which elements, and where ----------------------------------------------------------------


def test_only_what_can_be_used_and_is_on_the_screen():
    field = seen("entry", "Nom", actions=("activate",), states=SEEN | 1 << atspi.EDITABLE)
    inside = seen("link", "Politique")
    root = window(
        seen("push button", "Envoyer", inside),  # what a button holds is the button
        seen("push button", "Grisé", states=1 << atspi.SHOWING | 1 << atspi.VISIBLE),
        seen("push button", "Caché", states=1 << atspi.ENABLED | 1 << atspi.VISIBLE),
        seen("paragraph", "Texte"),
        seen("table cell", "A1"),
        field,
        seen("page tab", "Onglet", seen("push button", "Fermer l'onglet")),
        seen("list item", "Fichier", actions=()),  # Qt: no action, but takes the focus
    )
    names = [n.name for n in badges.wanted(root)]
    assert names == ["Envoyer", "Nom", "Onglet", "Fermer l'onglet", "Fichier"]


def test_a_page_s_bullet_points_are_not_numbered():
    link = seen("link", "Lien")
    bullet = seen("list item", "", link, actions=("clickAncestor", "showContextMenu"))
    bullet.in_document = link.in_document = True
    assert [n.name for n in badges.wanted(window(bullet))] == ["Lien"]


class Places:
    """The places the application gives, by element; UNKNOWN the first times."""

    def __init__(self, places, unknown=0):
        self.places, self.unknown = places, unknown

    async def extents(self, ref):
        if self.unknown and ref != "root":
            self.unknown -= 1
            return badges.UNKNOWN
        return self.places.get(ref)


def base(places, frame, children=()):
    root = node("frame", ref="root", children=children)
    return asyncio.run(badges.origin(Places(places), root, frame))


def test_the_window_s_own_corner():
    assert base({"root": (0, 0, 500, 300)}, (100, 50, 500, 300)) == (100, 50)
    # Firefox counts its shadow, and says where its content starts
    assert base({"root": (26, 23, 1280, 800)}, (100, 50, 1280, 800)) == (74, 27)
    # a title bar (36) and borders (1) added by the desktop
    assert base({"root": (0, 0, 500, 300)}, (100, 50, 502, 337)) == (101, 86)
    # VSCodium counts its shadow without saying so
    shown = node("panel", ref="shown")
    places = {"root": (0, 0, 1240, 840), "shown": (20, 15, 1200, 800)}
    assert base(places, (200, 50, 1200, 800), [shown]) == (180, 35)
    assert base({}, (200, 50, 1200, 800)) == (200, 50)  # nothing said


def test_places_asked_again_when_not_known_yet(monkeypatch):
    monkeypatch.setattr(badges, "UNKNOWN_WAIT_S", 0)
    nodes = [node("link", ref="a"), node("link", ref="b"), node("link", ref="gone")]
    places = Places({"a": (1, 2, 30, 10), "b": (0, 0, 0, 0)}, unknown=4)
    assert asyncio.run(badges.extents(places, nodes)) == [(1, 2, 30, 10), None, None]


def test_numbered_from_one_without_what_is_out_of_the_window():
    nodes = [node("link", n) for n in ("a", "hors", "coupé", "même place", "Fermer", "Fermer", "rien")]
    boxes = [(0, 0, 50, 20), (0, 900, 50, 20), (0, 290, 50, 20), (1, 1, 49, 19), (400, 0, 40, 12),
             (400, 0, 40, 44), None]  # fmt: skip
    found = badges.number(nodes, boxes, (100, 50), (100, 50, 500, 300))
    assert [(b.number, b.node.name, b.box) for b in found] == [
        (1, "a", (100, 50, 50, 20)),
        (2, "coupé", (100, 340, 50, 10)),  # what is seen of it
        (3, "Fermer", (500, 50, 40, 44)),
    ]


def test_labels_do_not_cover_each_other():
    buttons = [(i + 1, (100 + 10 * (i % 5), 100 + 9 * (i // 5), 40, 20), False) for i in range(6)]
    placed = badges.arrange(buttons)
    assert [p[0] for p in placed] == [1, 2, 3, 4, 5, 6]
    first = placed[0]
    assert first[1:] == (93, 92, 14, 15)  # astride the corner
    assert not badges._over(*placed[0][1:], *placed[1][1:])
    assert badges.arrange([(1, (0, 0, 40, 20), False)])[0][1:3] == (0, 0)  # never out of the screen
    row = badges.arrange([(1, (100, 100, 200, 20), True)])[0]
    assert row[2] == 102  # at the middle: the corner is the next row's too


def test_each_screen_draws_its_own_labels():
    labels = [(1, 10, 10, 14, 15), (2, 1930, 10, 14, 15)]
    assert on_screen(labels, wayland.Screen(0, 0, 1920, 1080)) == labels[:1]
    assert on_screen(labels, wayland.Screen(1920, 0, 1280, 720)) == labels[1:]


# --- the program drawing them -----------------------------------------------------------------

PLAYED = """import sys, json
labels = json.loads(sys.stdin.readline())
open(sys.argv[1], "w").write(json.dumps(labels))
print("shown", flush=True)
sys.stdin.read()
open(sys.argv[1], "a").write(" closed")
"""


def test_the_numbers_go_when_their_program_s_input_closes(tmp_path):
    async def main():
        overlay = badges.Overlay([sys.executable, "-c", PLAYED, str(tmp_path / "seen")])
        await overlay.show([badges.Badge(1, node("link"), (100, 100, 40, 20))])
        process = overlay.process
        assert process.returncode is None
        overlay.hide()
        overlay.hide()
        await asyncio.wait_for(process.wait(), 5)

    asyncio.run(main())
    assert (tmp_path / "seen").read_text() == "[[1, 93, 92, 14, 15]] closed"


@pytest.mark.parametrize(
    ("errors", "said"),
    [
        ("xcb-cursor0 is needed to load the Qt xcb platform plugin", "libxcb-cursor"),
        ("could not connect to display :2 … xcb-cursor0 is needed", "impossible sur ce bureau"),
    ],
)
def test_a_desktop_where_nothing_can_be_drawn(errors, said):
    code = f"import sys; sys.stdin.readline(); sys.exit({errors!r})"
    with pytest.raises(badges.OverlayUnavailable, match=said):
        asyncio.run(badges.Overlay([sys.executable, "-c", code]).show([]))


@pytest.mark.skipif(sys.platform != "linux", reason="Wayland")
def test_without_a_desktop_the_program_says_so(tmp_path):
    env = {"PATH": "/usr/bin", "XDG_RUNTIME_DIR": str(tmp_path)}
    done = subprocess.run([sys.executable, "-m", "orapheo.desktop.overlay"], input="[]\n", env=env,
                          capture_output=True, text=True, timeout=30)  # fmt: skip
    assert done.returncode == 1 and "neither" in done.stderr


@pytest.mark.skipif(sys.platform != "linux", reason="Wayland")
def test_where_the_windows_are_under_cosmic(tmp_path, monkeypatch):
    class Placing(FakeCompositor):
        GLOBALS: ClassVar = [*FakeCompositor.GLOBALS, ("wl_output", 4), ("zxdg_output_manager_v1", 3)]

    path = tmp_path / "wayland-9"
    fake = Placing(path, [("a", "Notes", "org.gnome.TextEditor", [wayland.ACTIVATED])])
    try:
        (found,) = wayland.list_windows(str(path), placed=True)
        assert found.active and found.frame is None  # not told by this one: no number, no error
    finally:
        fake.close()
    session = wayland._Session.__new__(wayland._Session)
    session._screens = {7: wayland.Screen(1920, 100, 1280, 720)}
    told = wayland._Session._cosmic_handler(session, found)
    told(9, wayland._Reader(b"".join([wayland._uint(7), *map(wayland._int, (-5, 20, 600, 400))])))
    assert found.frame == (1915, 120, 600, 400)


# --- the tools ----------------------------------------------------------------------------------


class FakeOverlay:
    shown: ClassVar[list] = []

    async def show(self, found):
        self.shown.append([(b.number, b.node.name) for b in found])

    def hide(self):
        self.shown.append("hidden")


@pytest.fixture
def numbered(screen, monkeypatch):
    """Firefox in front, three things to click."""
    send = seen("push button", "Envoyer", ref=(":1.2", "/send"))
    field = seen("entry", "Nom", states=SEEN | 1 << atspi.EDITABLE, ref=(":1.2", "/name"))
    link = seen("link", "Aide", ref=(":1.2", "/help"))
    root = window(link, field, send, name="Wikipédia — Mozilla Firefox")
    root.ref = FakeAccessibility.published[1].ref
    FakeAccessibility.trees[root.ref] = root
    places = {link.ref: (10, 10, 60, 20), field.ref: (10, 50, 200, 30), send.ref: (10, 100, 90, 30)}
    places[root.ref] = (0, 0, 800, 600)

    async def extents(self, ref):
        return places.get(ref)

    monkeypatch.setattr(FakeAccessibility, "extents", extents, raising=False)
    windows = [
        wayland.Window("w1", root.name, "org.mozilla.firefox", {wayland.ACTIVATED}, frame=(0, 0, 800, 600)),
        wayland.Window("w2", "guide.odt — LibreOffice Writer", "libreoffice-writer"),
    ]
    screen.windows, screen.places, screen.nodes = windows, places, (link, field, send)
    FakeOverlay.shown = []
    monkeypatch.setattr(screen, "_placed_windows", lambda: windows)
    monkeypatch.setattr(screen, "_compositor_windows", lambda: windows)
    monkeypatch.setattr(screen.badges, "Overlay", FakeOverlay)
    monkeypatch.setattr(screen, "shown_numbers", None)
    monkeypatch.setattr(screen, "FOLLOW_S", 0.01)
    yield screen
    del screen.windows, screen.places, screen.nodes


def do(*calls):
    async def main():
        said = []
        for call in calls:
            result = call()
            said.append(await result if asyncio.iscoroutine(result) else result)
        return said

    return asyncio.run(main())


def test_click_the_number_said(numbered):
    said = do(numbered.show_numbers, lambda: numbered.click_number(1))
    assert said == ["3 numéros affichés.", "Cliqué sur le numéro 1."]  # no name: it goes to the model
    assert FakeOverlay.shown[0] == [(1, "Aide"), (2, "Nom"), (3, "Envoyer")]
    assert FakeOverlay.shown[1] == "hidden"
    assert FakeAccessibility.done == [("action", (":1.2", "/help"), 0)]


def test_a_field_takes_the_cursor_instead_of_a_click(numbered):
    do(numbered.show_numbers, lambda: numbered.click_number(2))
    assert ("action", (":1.2", "/name"), 0) not in FakeAccessibility.done
    assert numbered.nodes[1].has(atspi.FOCUSED)


def test_what_cannot_be_undone_is_still_asked(numbered):
    async def main():
        await numbered.show_numbers()
        with pytest.raises(ToolError, match="irréversible") as refused:
            await numbered.click_number(3)
        assert irreversible.parse(str(refused.value)).element == "Envoyer"
        assert FakeAccessibility.done == []
        numbered.shown_numbers.hide()  # the confirmation window came in front, for a while
        numbered.shown_numbers.hidden_at -= 60
        from test_desktop import agreed

        return await numbered.click_number(3, ctx=agreed("send"))

    assert asyncio.run(main()) == "Cliqué sur le numéro 3."


def test_no_click_on_another_element_than_the_one_seen(numbered):
    async def main():
        with pytest.raises(ToolError, match="aucun numéro affiché"):
            await numbered.click_number(1)
        await numbered.show_numbers()
        with pytest.raises(ToolError, match="de 1 à 3"):
            await numbered.click_number(4)
        changed = dataclasses.replace(numbered.nodes[0], name="Supprimer mon compte")
        FakeAccessibility.trees[numbered.shown_numbers.ref].children[0] = changed  # a page just redrawn
        with pytest.raises(ToolError, match="a changé"):
            await numbered.click_number(1)
        numbered.shown_numbers.hidden_at = time.monotonic() - numbered.STILL_VALID_S - 1
        with pytest.raises(ToolError, match="aucun numéro affiché"):
            await numbered.click_number(2)

    asyncio.run(main())
    assert FakeAccessibility.done == []


@pytest.mark.parametrize("change", ["scroll", "front", "resize", "none"])
def test_numbers_taken_off_when_the_window_changes(numbered, change):
    async def main():
        await numbered.show_numbers()
        shown = numbered.shown_numbers
        await asyncio.sleep(0.05)
        assert shown.hidden_at is None
        if change == "scroll":
            numbered.places |= {n.ref: (10, -500, 60, 20) for n in numbered.nodes}
        elif change == "front":
            numbered.windows[0].states = set()
        elif change == "resize":
            numbered.windows[0].frame = (0, 0, 640, 480)
        await asyncio.sleep(0.15)
        hidden = shown.hidden_at is not None
        numbered.hide_numbers()
        await shown.follower
        return hidden

    assert asyncio.run(main()) is (change != "none")


def test_numbers_that_cannot_be_shown_are_explained(numbered, monkeypatch):
    with pytest.raises(ToolError, match="Window Calls"):
        numbered.windows[0].frame = None
        do(numbered.show_numbers)
    numbered.windows[0].frame = (0, 0, 800, 600)
    numbered.places.clear()
    with pytest.raises(ToolError, match="rien à numéroter"):
        do(numbered.show_numbers)
    monkeypatch.setenv("ORAPHEO_DESKTOP", json.dumps({"never_read": ["wikipédia"]}))
    with pytest.raises(ToolError, match="interdite"):
        do(numbered.show_numbers)
    assert do(numbered.hide_numbers) == ["Aucun numéro affiché."]


# --- said ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("language", "said", "call"),
    [
        ("fr", "Clique 12.", ("click_number", {"number": 12})),
        ("fr", "Jason, clique sur le numéro vingt-et-un s'il te plaît", ("click_number", {"number": 21})),
        ("fr", "clique sur le quatre-vingt-dix-sept", ("click_number", {"number": 97})),
        ("fr", "Clic septante-deux", ("click_number", {"number": 72})),
        ("fr", "clique sur le deux cent cinq", ("click_number", {"number": 205})),
        ("fr", "Ouvre le 12", ("click_number", {"number": 12, "action": "ouvrir"})),
        ("fr", "Montre-moi les numéros.", ("show_numbers", {})),
        ("fr", "Cache les numéros", ("hide_numbers", {})),
        ("fr", "Clique sur Envoyer", None),
        ("fr", "clique vingt vingt", None),
        ("en", "Click on number twenty-one", ("click_number", {"number": 21})),
        ("en", "tap a hundred and five", ("click_number", {"number": 105})),
        ("en", "Show me the numbers", ("show_numbers", {})),
        ("en", "Click on Send", None),
    ],
)
def test_numbers_as_they_are_said(language, said, call):
    match = QuickPaths(get_rules(language), apps=list, windows=list).match(said)
    assert (match.calls[0] if match else None) == call


def test_open_followed_by_a_name_is_not_a_number():
    pattern = compile_pattern("ouvre [le] {numero}", get_rules("fr").number_words)
    assert pattern.fullmatch("ouvre le vingt et un ")
    assert not pattern.fullmatch("ouvre le navigateur ")


def test_every_number_has_one_meaning():
    for language, some in (("fr", {"soixante et onze": 71, "quatre vingts": 80, "cent": 100}),
                           ("en", {"seventy one": 71, "eighty": 80, "hundred": 100})):  # fmt: skip
        words = get_rules(language).number_words
        assert set(range(1, 1000)) <= set(words.values())
        assert some.items() <= words.items()


def test_a_number_chosen_by_the_user_is_not_asked_again():
    """The model's level is for what it decides itself; « Envoyer » is still asked (above)."""
    from orapheo.agent.agent import Agent
    from orapheo.agent.permissions import Policy
    from orapheo.agent.tools import Tool

    policy = Policy(PermissionsConfig(risky="confirm"))
    agent = Agent.__new__(Agent)
    agent.policy, agent.hub = policy, type("Hub", (), {"specs": []})()
    agent.llm = type("Llm", (), {"models": ["un/modèle"]})()
    known = {"name": "click_number", "server": "desktop", "description": "", "input_schema": {}}
    fields = {f.name for f in dataclasses.fields(Tool)}
    tool = Tool(**{k: v for k, v in known.items() if k in fields})
    agent._risky = lambda tool, arguments: True
    agent._app_asks = agent._listed = lambda *a: False
    assert agent._level(QUICK_MODEL, tool, {}) == "allow"
    assert agent._level("un/modèle", tool, {}) == "confirm"
    policy.config.risky = "deny"
    assert agent._level(QUICK_MODEL, tool, {}) == "deny"

"""Symbolical's proposal accepted or rejected by voice (symbolical.py): its bar's buttons pressed
through the accessibility tree, behind the gate of the editor's diff (``accept_tools``)."""

import asyncio
from pathlib import Path

import pytest
from mcp.server.mcpserver import MCPServer
from test_agent import ScriptedLlm, reply

from aivoicecontrol import catalog, symbolical
from aivoicecontrol.agent.agent import Agent
from aivoicecontrol.agent.connectors import saving_app
from aivoicecontrol.agent.journal import action_label
from aivoicecontrol.agent.llm import ToolCall
from aivoicecontrol.agent.permissions import Policy
from aivoicecontrol.agent.tools import LocalTool, ServerSpec, ToolHub
from aivoicecontrol.catalog import SYMBOLICAL, catalog_specs
from aivoicecontrol.config import Config, PermissionsConfig
from aivoicecontrol.desktop.applications import App
from aivoicecontrol.desktop.atspi import SHOWING, VISIBLE, AppWindow, Node
from aivoicecontrol.desktop.wayland import ACTIVATED, Window

SHOWN = 1 << VISIBLE | 1 << SHOWING


def button(name, ref=None):
    return Node((":1", ref or name), "push button", name, SHOWN, actions=["Press", "Set Focus"])


def bar(*names, label="Proposition de l'assistant : 1 added."):
    content = Node((":1", "content"), "filler", "", SHOWN)
    content.children = [Node((":1", "label"), "label", label, SHOWN)] + [button(n) for n in names]
    return Node((":1", "bar"), "tool bar", "", SHOWN, children=[content])


def window(*children):
    main = Node((":1", "tools"), "tool bar", "Barre d'outils", SHOWN)
    main.children = [button("Nouveau document"), button("Ouvrir"), button("Enregistrer")]
    return Node((":1", "frame"), "frame", "Symbolical: essai.sbl", SHOWN, children=[main, *children])


def test_the_bar_found_by_its_buttons():
    found = symbolical.proposal_buttons(window(bar("Suivante", "Tout accepter", "Tout rejeter")))
    assert [b.name for b in found] == ["Suivante", "Tout accepter", "Tout rejeter"]
    found = symbolical.proposal_buttons(window(bar("Next", "Accept All", "Reject All")))
    assert [b.name for b in found] == ["Next", "Accept All", "Reject All"]
    # another language: the three buttons beside the bar's text, in their order
    found = symbolical.proposal_buttons(window(bar("Weiter", "Alle annehmen", "Alle ablehnen")))
    assert [b.name for b in found] == ["Weiter", "Alle annehmen", "Alle ablehnen"]


def test_no_bar_without_a_proposal():
    assert symbolical.proposal_buttons(window()) is None
    hidden = bar("Suivante", "Tout accepter", "Tout rejeter")
    hidden.states = 0  # the bar hidden once the proposal is decided
    assert symbolical.proposal_buttons(window(hidden)) is None


class FakeAccess:
    """The accessibility bus: Symbolical's windows; pressing a button of a bar hides it."""

    def __init__(self, windows, hides=True):
        self.trees = {w.ref: tree for w, tree in windows}
        self.listed = [w for w, _ in windows]
        self.pressed = []
        self.hides = hides

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def windows(self):
        return self.listed

    async def tree(self, ref):
        return self.trees[ref]

    async def do_action(self, ref, index):
        self.pressed.append((ref[1], index))
        if self.hides:
            for tree in self.trees.values():
                for child in tree.children:
                    if child.role == "tool bar" and child.name == "":
                        child.states = 0
        return True


def sheet(title, proposal=True, app="dk.pracedru.Symbolical"):
    tree = window(bar("Suivante", "Tout accepter", "Tout rejeter")) if proposal else window()
    return AppWindow(app, title, (":1", title), False), tree


def decide(access, accept=True, sheet_name=""):
    return asyncio.run(symbolical.decide(accept, sheet_name, access_factory=lambda: access))


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(symbolical, "POLL_S", 0.01)
    monkeypatch.setattr(symbolical, "GONE_WAIT_S", 0.05)


def test_accepted_and_rejected():
    access = FakeAccess([sheet("Symbolical: essai.sbl")])
    assert decide(access) == "Proposition acceptée dans la feuille « Symbolical: essai.sbl »."
    assert access.pressed == [("Tout accepter", 0)]
    access = FakeAccess([sheet("Symbolical: essai.sbl")])
    assert "rejetée" in decide(access, accept=False) and access.pressed == [("Tout rejeter", 0)]


def test_what_cannot_be_done_is_said():
    other = (AppWindow("Firefox", "Symbolical · GitLab", (":2", "ff"), True), window())
    with pytest.raises(LookupError, match="pas ouvert"):
        decide(FakeAccess([other]))
    with pytest.raises(LookupError, match="Aucune proposition"):
        decide(FakeAccess([sheet("Symbolical: essai.sbl", proposal=False)]))
    with pytest.raises(LookupError, match="toujours là"):
        decide(FakeAccess([sheet("Symbolical: essai.sbl")], hides=False))


def test_several_proposals_need_the_sheet():
    windows = [sheet("Symbolical: a.sbl"), sheet("Symbolical: b.sbl")]
    with pytest.raises(LookupError, match=r"« Symbolical: a\.sbl », « Symbolical: b\.sbl »"):
        decide(FakeAccess(windows))
    access = FakeAccess([sheet("Symbolical: a.sbl"), sheet("Symbolical: b.sbl")])
    assert "b.sbl" in decide(access, sheet_name="b.sbl")


SBL_APP = App("dk.pracedru.Symbolical.desktop", Path("/x/dk.pracedru.Symbolical.desktop"), "Symbolical")


def test_catalog_card():
    config = Config()
    offer = catalog_specs(config, [SBL_APP])
    assert [(s.name, s.offer_only) for s in offer] == [("symbolical", True)]
    config.mcp.catalog = ["symbolical"]
    (spec,) = catalog_specs(config, [SBL_APP])
    assert spec.accept_tools == ["accept_proposal"] and "add_region" in spec.propose_tools
    assert set(spec.safe_tools) == set(catalog.SYMBOLICAL_TOOLS)
    assert [t.name for t in spec.local_tools] == ["accept_proposal", "reject_proposal"]
    assert "Symbolical" in spec.proposal_place and "accept_proposal" in spec.advice
    assert "Accepter les assistants d'IA" in catalog.shown(SYMBOLICAL.ready)
    # the user's own server of the same name takes precedence
    config.mcp.servers = [{"name": "symbolical", "command": "symbolical", "args": ["mcp"]}]
    assert catalog_specs(config, [SBL_APP]) == []


def test_relay_found(monkeypatch, tmp_path):
    script = tmp_path / ".local" / "bin" / "symbolical"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    monkeypatch.setattr(symbolical.shutil, "which", lambda name: None)
    monkeypatch.setattr(symbolical.Path, "home", lambda: tmp_path)
    assert symbolical.relay_command() == (str(script), ["mcp"])
    script.unlink()
    command, args = symbolical.relay_command()
    assert (
        command == "flatpak" and args[-2:] == ["dk.pracedru.Symbolical", "mcp"]
    ) or command == "/snap/bin/symbolical"


sheet_server = MCPServer("symbolical")
done: list[str] = []


@sheet_server.tool()
def add_region(text: str = "") -> str:
    """Ajoute."""
    done.append("proposée")
    return "r9 added"


async def pressed_accept(arguments):
    done.append("acceptée")
    return "Proposition acceptée dans la feuille « Symbolical: essai.sbl »."


async def pressed_reject(arguments):
    done.append("rejetée")
    return "Proposition rejetée."


CONFIRMED_RISKY = Policy(PermissionsConfig(models={"m": {"risky": "confirm"}}))


def run_requests(*requests):
    asked = []

    async def confirm(action, tool):
        asked.append(action)
        return "yes"

    agent = Agent(ScriptedLlm(), None, policy=CONFIRMED_RISKY, confirm=confirm)
    spec = ServerSpec(
        "symbolical",
        "",
        instance=sheet_server,
        accept_tools=["accept_proposal"],
        propose_tools=["add_region"],
        safe_tools=["add_region"],
        proposal_place="dans la feuille de Symbolical",
        local_tools=[
            LocalTool("accept_proposal", "Accepte.", symbolical.SCHEMA, pressed_accept),
            LocalTool("reject_proposal", "Rejette.", symbolical.SCHEMA, pressed_reject, risky=False),
        ],
    )

    async def bound():
        async with ToolHub([spec]) as hub:
            agent.hub = hub
            results = []
            for request, calls in requests:
                scripted = [reply("", ToolCall(f"c{i}", name, {})) for i, name in enumerate(calls)]
                agent.llm = ScriptedLlm(*scripted, reply("Fait."))
                results.append(await agent.run(request, prompt="système"))
            return hub, results

    done.clear()
    hub, results = asyncio.run(bound())
    return list(done), asked, results, hub


def test_accepted_by_voice_in_a_later_request():
    did, asked, _, hub = run_requests(
        ("corrige les fautes de la feuille", ["add_region"]), ("valide", ["accept_proposal"])
    )
    assert did == ["proposée", "acceptée"] and asked == []
    assert hub.get("accept_proposal").server == "symbolical"


def test_never_accepted_in_the_request_that_proposed():
    did, asked, results, _ = run_requests(
        ("ajoute une formule et accepte-la", ["add_region", "accept_proposal"])
    )
    assert did == ["proposée"] and asked == []
    refused = results[0].actions[1].result
    assert "vient d'être faite" in refused and "dans la feuille de Symbolical" in refused


def test_rejected_when_the_user_says_so():
    did, asked, results, _ = run_requests(
        ("ajoute une formule", ["add_region"]),
        ("non, valide pas", ["accept_proposal"]),
        ("abandonne", ["reject_proposal"]),
    )
    assert did == ["proposée", "rejetée"] and asked == []
    assert "attend dans la feuille de Symbolical" in results[1].actions[0].result


def test_a_failure_of_the_tool_is_told():
    async def failing(arguments):
        raise LookupError("Aucune proposition n'attend dans Symbolical.")

    async def call():
        spec = ServerSpec(
            "symbolical",
            "",
            instance=sheet_server,
            local_tools=[LocalTool("accept_proposal", "A.", {}, failing)],
        )
        async with ToolHub([spec]) as hub:
            return await hub.call("accept_proposal", {})

    result = asyncio.run(call())
    assert result.is_error and result.text == "Aucune proposition n'attend dans Symbolical."


def test_ctrl_s_kept_for_symbolical_s_window():
    front = Window("w3", "Symbolical: essai.sbl", "dk.pracedru.Symbolical", {ACTIVATED})
    page = Window("w4", "Symbolical / Symbolical · GitLab — Mozilla Firefox", "firefox", {ACTIVATED})
    assert saving_app(None, [front]) == "Symbolical"
    assert saving_app(None, [page]) is None
    assert saving_app("essai.sbl", [front, page]) == "Symbolical"


def test_journal_labels():
    assert (
        action_label({"tool": "accept_proposal", "arguments": {}}) == "proposition acceptée dans Symbolical"
    )


@pytest.fixture
def relay(monkeypatch, tmp_path):
    """Symbolical's relay installed by pip, found in the PATH as « symbolical »."""
    script = tmp_path / "bin" / "symbolical"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    monkeypatch.setattr(
        symbolical.shutil, "which", lambda name: str(script) if name == "symbolical" else None
    )
    return str(script)


def test_a_server_added_by_hand_known_as_the_card(relay):
    assert catalog.card_of({"name": "symbolical", "command": relay, "args": ["mcp"]}) is SYMBOLICAL
    # as its documentation writes it, under another name
    assert catalog.card_of({"name": "sbl", "command": "symbolical", "args": ["mcp"]}) is SYMBOLICAL
    assert catalog.card_of({"name": "x", "command": "symbolical", "args": ["mcp", "--debug"]}) is None
    assert catalog.card_of({"name": "x", "command": "symbolical", "args": ["mcp"], "env": {"A": "1"}}) is None
    assert catalog.card_of({"name": "x", "url": "http://127.0.0.1:1/mcp"}) is None
    gimp = {"name": "g", "command": "uvx", "args": ["gimp3-mcp==0.2.0"]}
    assert catalog.card_of(gimp) is catalog.GIMP
    assert catalog.card_of({**gimp, "args": ["gimp3-mcp==0.1.0"]}) is None  # another version: the user's


def test_a_server_added_by_hand_becomes_the_card_approval_kept(relay, tmp_path):
    from aivoicecontrol.agent.tools import spec_from_entry
    from aivoicecontrol.agent.trust import NEW, TrustStore

    store = TrustStore(tmp_path / "trusted.json")
    own = {"name": "sbl", "command": "symbolical", "args": ["mcp"]}
    other = {"name": "blender", "command": "uvx", "args": ["blender-mcp"]}
    store.approve(spec_from_entry(own))
    config = Config()
    config.mcp.catalog = ["gimp"]
    config.mcp.servers = [dict(own), dict(other)]
    assert catalog.adopt_own(config, store) == ["symbolical"]
    assert config.mcp.servers == [other] and config.mcp.catalog == ["gimp", "symbolical"]
    card = catalog.spec_of(SYMBOLICAL)
    assert store.blocked(card) == "" and not store.record("sbl")
    assert [t.name for t in catalog_specs(config, [SBL_APP])[1].local_tools] == [
        "accept_proposal",
        "reject_proposal",
    ]
    assert catalog.adopt_own(config, store) == []  # once
    # never approved: asked again for the card
    store = TrustStore(tmp_path / "other.json")
    config.mcp.catalog, config.mcp.servers = [], [dict(own)]
    assert catalog.adopt_own(config, store) == ["symbolical"] and store.blocked(card) == NEW


def test_a_bare_name_not_found_becomes_the_card_approval_asked_again(monkeypatch, tmp_path):
    from aivoicecontrol.agent.tools import spec_from_entry
    from aivoicecontrol.agent.trust import TrustStore

    script = tmp_path / ".local" / "bin" / "symbolical"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    monkeypatch.setattr(symbolical.shutil, "which", lambda name: None)  # the desktop's PATH
    monkeypatch.setattr(symbolical.Path, "home", lambda: tmp_path)
    own = {"name": "symbolical", "command": "symbolical", "args": ["mcp"]}
    assert catalog.card_of(own) is SYMBOLICAL
    store = TrustStore(tmp_path / "trusted.json")
    store.approve(spec_from_entry(own))
    config = Config()
    config.mcp.servers = [dict(own)]
    assert catalog.adopt_own(config, store) == ["symbolical"]
    assert store.blocked(catalog.spec_of(SYMBOLICAL)) != ""  # another program: asked again

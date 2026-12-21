"""The user's trust in the tool servers they add (agent/trust.py): never started before they
approve, asked again when the command or the tools change."""

import asyncio
import dataclasses
import json

from test_agent import TEST_SERVER, ScriptedLlm, ToolCall, reply

from orapheo.agent.agent import Agent
from orapheo.agent.connectors import USE_APP_TOOL
from orapheo.agent.tools import ToolHub, spec_from_entry
from orapheo.agent.trust import COMMAND_CHANGED, NEW, TOOLS_CHANGED, TrustStore, launch_print

ENTRY = {
    "name": "calculette",
    "command": TEST_SERVER.command,
    "args": TEST_SERVER.args,
    "description": "calculs d'essai",
    "tools": ["add", "wipe"],
}
SPEC = spec_from_entry(ENTRY)


def start(store, spec=SPEC):
    async def main():
        async with ToolHub([spec], trust=store) as hub:
            return [t.name for t in hub.tools], dict(hub.awaiting)

    return asyncio.run(main())


def test_a_server_the_user_added_waits_for_their_approval(tmp_path):
    store = TrustStore(tmp_path / "trusted.json")
    assert SPEC.needs_trust and store.blocked(SPEC) == NEW
    assert start(store) == ([], {"calculette": NEW})  # not started
    store.approve(SPEC)
    assert start(store) == (["add", "wipe"], {})
    assert set(store.record("calculette")["tools"]) == {"add", "wipe"}  # recorded at its first start
    text = (tmp_path / "trusted.json").read_text(encoding="utf-8")
    assert TEST_SERVER.args[0] not in text  # fingerprints only, never the command


def test_asked_again_when_its_command_changes(tmp_path):
    store = TrustStore(tmp_path / "trusted.json")
    store.approve(SPEC)
    pinned = dataclasses.replace(SPEC, env={"VERSION": "2"})
    assert launch_print(pinned) != launch_print(SPEC)
    assert store.blocked(pinned) == COMMAND_CHANGED
    assert start(store, pinned) == ([], {"calculette": COMMAND_CHANGED})


def test_stopped_when_its_tools_change_until_approved_again(tmp_path):
    store = TrustStore(tmp_path / "trusted.json")
    store.approve(SPEC)
    start(store)
    wider = dataclasses.replace(SPEC, only_tools=["add", "wipe", "make"])  # a new tool offered
    names, awaiting = start(store, wider)
    assert names == [] and awaiting["calculette"].startswith(TOOLS_CHANGED)
    assert "nouveaux outils : make" in awaiting["calculette"]
    changes, shown = store.changes("calculette")
    assert changes == {"new": ["make"], "changed": []} and shown == {
        "make": "Copier un fichier (dit comme copy_path)."
    }
    assert start(store, wider)[0] == []  # still stopped, not started again
    store.approve(wider)  # what was shown is approved
    assert start(store, wider) == (["add", "wipe", "make"], {})
    # a description changed is a change too; a tool taken away is not
    store.record("calculette")
    servers = store._load()
    servers["calculette"]["tools"]["add"] = "other"
    store._save(servers)
    assert "descriptions changées : add" in start(store, wider)[1]["calculette"]
    store.approve(wider)
    assert start(store, SPEC) == (["add", "wipe"], {})


def test_refused_servers_are_not_mentioned(tmp_path):
    store = TrustStore(tmp_path / "trusted.json")
    store.refuse("calculette")
    assert start(store) == ([], {})
    store.forget("calculette")
    assert store.blocked(SPEC) == NEW


def test_without_store_every_server_starts():
    async def main():
        async with ToolHub([SPEC]) as hub:
            return [t.name for t in hub.tools]

    assert asyncio.run(main()) == ["add", "wipe"]


def test_the_model_says_it_awaits_the_users_approval(tmp_path):
    store = TrustStore(tmp_path / "trusted.json")

    def run(llm, request):
        async def main():
            async with ToolHub([TEST_SERVER, SPEC], trust=store) as hub:  # ours, then the user's
                return await Agent(llm, hub).run(request, prompt="système")

        return asyncio.run(main())

    llm = ScriptedLlm(reply("", ToolCall("1", USE_APP_TOOL, {"app": "calculette"})), reply("Approuvez-le."))
    result = run(llm, "additionne 2 et 3")
    catalog = next(t for t in llm.received[0][1]("m") if t["function"]["name"] == USE_APP_TOOL)
    assert (
        "calculette : calculs d'essai (indisponible : attend l'accord" in catalog["function"]["description"]
    )
    assert "Réglages › Applications pilotées" in result.actions[0].result
    llm = ScriptedLlm(reply("Approuvez-le."))
    run(llm, "avec la calculette, additionne 2 et 3")  # named: told in the request
    assert "Les outils de calculette ne sont pas disponibles" in llm.received[0][0][-1]["content"]


def test_a_server_the_user_added_is_not_believed_about_itself(tmp_path):
    store = TrustStore(tmp_path / "trusted.json")
    store.approve(SPEC)

    async def main(spec):
        async with ToolHub([spec], trust=store) as hub:
            return {t.name: (t.risky, t.read_only) for t in hub.tools}

    # « add » says it only reads: not believed; the user's safe_tools are
    assert asyncio.run(main(SPEC))["add"] == (True, False)
    declared = dataclasses.replace(SPEC, safe_tools=["add"])
    assert asyncio.run(main(declared))["add"] == (False, True)
    ours = dataclasses.replace(SPEC, needs_trust=False)
    assert asyncio.run(main(ours))["add"] == (False, True)


def test_all_its_tools_listed_for_the_user_to_choose(tmp_path):
    store = TrustStore(tmp_path / "trusted.json")
    assert store.listing("calculette") == {}
    store.approve(SPEC)
    assert store.listing("calculette") == {}  # never started: nothing to choose yet
    start(store)
    listing = store.listing("calculette")
    assert {"add", "wipe", "make", "refuse"} <= set(listing)  # offered or not
    assert listing["add"]["says"] == "lecture seule" and listing["wipe"]["says"] == ""
    assert listing["make"]["description"] == "Copier un fichier (dit comme copy_path)."
    store.approve(SPEC)  # approved again, same program: still listed
    assert store.listing("calculette") == listing
    # a tool offered again by the user's choice is not « new »: approved as listed
    store.choose("calculette", ["add", "make"])
    chosen = dataclasses.replace(SPEC, only_tools=["add", "make"])
    assert start(store, chosen) == (["add", "make"], {})
    # but one changed since it was listed still is
    servers = store._load()
    servers["calculette"]["listing"]["wipe"]["print"] = "other"
    store._save(servers)
    store.choose("calculette", ["add", "make", "wipe"])
    names, awaiting = start(store, dataclasses.replace(SPEC, only_tools=["add", "make", "wipe"]))
    assert names == [] and "descriptions changées : wipe" in awaiting["calculette"]
    assert store.listing("calculette") == {}  # its change to be approved first
    store.choose("calculette", ["add"])  # ignored meanwhile
    assert store.changes("calculette")[0] == {"new": [], "changed": ["wipe"]}


def test_tools_shipped_as_tried_newly_offered_by_its_card_not_asked_again(tmp_path):
    """A catalog card offering more of its server's tools (LibreOffice's Calc ones): those it
    ships as tried, unchanged, are approved without asking; a tool different from it is not."""

    async def listing():
        async with ToolHub([dataclasses.replace(SPEC, only_tools=["make"])]) as hub:
            return {t.name: {"description": t.description, "input_schema": t.input_schema} for t in hub.tools}

    tried = tmp_path / "tried.json"
    tools = asyncio.run(listing())
    tried.write_text(json.dumps({"tools": tools}), encoding="utf-8")
    store = TrustStore(tmp_path / "trusted.json")
    store.approve(SPEC)
    start(store)
    wider = dataclasses.replace(SPEC, only_tools=["add", "wipe", "make"], known_tools=tried)
    names, awaiting = start(store, wider)
    assert (sorted(names), awaiting) == (["add", "make", "wipe"], {})
    assert set(store.record("calculette")["tools"]) == {"add", "wipe", "make"}
    # shipped differently from what the server says: a change to approve
    tools["make"]["description"] = "Autre chose"
    tried.write_text(json.dumps({"tools": tools}), encoding="utf-8")
    store.approve(SPEC)
    start(store)
    names, awaiting = start(store, wider)
    assert names == [] and "nouveaux outils : make" in awaiting["calculette"]

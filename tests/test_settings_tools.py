"""Settings changed by voice (in-process tool server), and the rules protecting them."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest

from aivoicecontrol.agent import settings_tools
from aivoicecontrol.agent.agent import CONFIRMED, Action, Agent
from aivoicecontrol.agent.permissions import Policy
from aivoicecontrol.agent.tools import ServerSpec, Tool, ToolHub
from aivoicecontrol.config import Config, PermissionsConfig
from aivoicecontrol.desktop import applications
from aivoicecontrol.mcp_servers import _common, session


class FakeControls:
    def __init__(self):
        self.config = Config()
        self.config.llm.models = ["a/premier", "b/second"]
        self.punctuation = "dictee"
        self.translation = ""
        self.voice = ""
        self.saved = 0

    def set_punctuation(self, mode):
        self.punctuation = mode

    def set_translation(self, target):
        self.translation = target

    def set_speech(self, enabled):
        return ""

    def set_voice(self, voice):
        self.voice = voice
        return ""

    def settings_changed(self):
        self.saved += 1


class FakeLlm:
    def __init__(self):
        self.models = ["a/premier", "b/second"]


def call_tools(controls, llm, desktop_file, calls):
    async def main():
        spec = ServerSpec("assistant", "", instance=settings_tools.build_server(controls, llm, desktop_file))
        async with ToolHub([spec]) as hub:
            risky = {t.name: t.risky for t in hub.tools}
            return risky, [await hub.call(name, args) for name, args in calls]

    return asyncio.run(main())


def test_settings_changed_by_voice(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_tools, "_chosen_name", lambda config, key: "Firefox")
    firefox = applications.App("org.mozilla.firefox.desktop", Path("f"), "Firefox")
    chromium = applications.App("chromium.desktop", Path("c"), "Chromium")
    monkeypatch.setattr(applications, "installed_apps", lambda: [firefox, chromium])
    controls, llm, desktop_file = FakeControls(), FakeLlm(), tmp_path / "desktop.json"
    risky, results = call_tools(controls, llm, desktop_file, [
        ("assistant_settings", {}),
        ("set_punctuation", {"mode": "auto"}),
        ("set_voice", {"voice": "Javert"}),
        ("set_voice", {"voice": "Bob"}),
        ("set_model", {"number": 2}),
        ("set_model", {"number": 5}),
        ("set_model_permission", {"level": "allow"}),
        ("set_default_app", {"kind": "browser", "app": "chromium"}),
        ("set_default_app", {"kind": "file_manager", "app": "système"}),
    ])  # fmt: skip
    assert not any(risky.values())  # offered to every model; the model ones are always confirmed
    settings, _, voice, unknown, _, no_model, _, _, _ = results
    assert "  1. a/premier\n  2. b/second" in settings.text and "Estelle" in settings.text
    assert controls.punctuation == "auto" and controls.config.dictation.punctuation == "auto"
    assert voice.text == "Voix : Javert (accent anglais)." and controls.voice == "javert"
    assert unknown.is_error and "Estelle (voix française)" in unknown.text
    assert controls.config.llm.models == ["b/second", "a/premier"] and llm.models == ["b/second", "a/premier"]
    assert no_model.is_error
    assert controls.config.permissions.models["b/second"]["risky"] == "allow"
    assert controls.config.desktop.apps == {"browser": "chromium.desktop", "file_manager": "system"}
    assert (
        json.loads(desktop_file.read_text(encoding="utf-8"))["apps"]["browser"] == "chromium.desktop"
    )  # seen by the servers
    assert controls.saved == 6  # each change saved (not the failures nor the reading)


def test_tool_servers_read_the_desktop_settings_file(tmp_path, monkeypatch):
    path = tmp_path / "desktop.json"
    path.write_text(json.dumps({"apps": {"browser": "chromium.desktop"}}), encoding="utf-8")
    monkeypatch.setenv("AIVC_DESKTOP", json.dumps({"apps": {}}))
    monkeypatch.setenv("AIVC_DESKTOP_FILE", str(path))
    assert _common.desktop_settings().apps == {"browser": "chromium.desktop"}


def test_model_and_its_rights_always_confirmed():
    config = PermissionsConfig(
        models={"m": {"risky": "allow", "safe": "allow"}}, tools={"set_model": "allow"}
    )
    policy = Policy(config)
    assert policy.level("m", "set_model", "assistant", False) == "confirm"
    assert policy.level("m", "set_model_permission", "assistant", False) == "confirm"
    assert policy.level("m", "set_voice", "assistant", False) == "allow"
    config.tools["set_model"] = "deny"
    assert policy.level("m", "set_model", "assistant", False) == "deny"

    async def session_answer(action, tool):
        return "session"

    agent = Agent(None, None, policy=policy, confirm=session_answer)
    tool = Tool("set_model_permission", "", {}, "assistant", risky=False)
    for _ in range(2):  # asked each time: « for the session » counts once
        assert asyncio.run(agent._decide(Action("set_model_permission", {}, model="m"), tool)) == CONFIRMED
    assert not agent.session_approvals


@pytest.fixture
def mixer(monkeypatch):
    state = {"volume": 0.45, "muted": False}

    def run(args, timeout=5.0):
        if args[:2] == ["wpctl", "get-volume"]:
            out = f"Volume: {state['volume']:.2f}" + (" [MUTED]" if state["muted"] else "")
        elif args[:2] == ["wpctl", "inspect"]:
            out = '  * node.description = "Haut-parleurs"\n'
        elif args[:2] == ["wpctl", "set-volume"]:
            state["volume"], out = float(args[3]), ""
        elif args[:2] == ["wpctl", "set-mute"]:
            state["muted"], out = args[3] == "1", ""
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.setattr(session, "run", run)
    monkeypatch.setattr(session.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    return state


@pytest.mark.skipif(os.name == "nt", reason="wpctl (Windows: test_windows_session.py)")
def test_volume(mixer):
    assert session.volume() == "Volume : 45 % (Haut-parleurs)."
    assert session.volume("up") == "Volume : 55 % (Haut-parleurs)."
    assert (
        session.volume("set", 98) and session.volume("up") == "Volume : 100 % (Haut-parleurs)."
    )  # stops at 100
    assert session.volume("mute").startswith("Son coupé (Haut-parleurs), volume 100 % ; la voix")
    assert session.volume("down", 30).startswith("Son coupé")  # lowering keeps the sound off
    assert session.volume("up") == "Volume : 80 % (Haut-parleurs)."  # raising turns it back on


def test_translated_dictation_set_by_voice(tmp_path):
    controls = FakeControls()
    controls.config.language = "fr"
    _, (on, settings, same, off) = call_tools(controls, FakeLlm(), tmp_path / "desktop.json", [
        ("set_dictation_translation", {"language": "anglais"}),
        ("assistant_settings", {}),
        ("set_dictation_translation", {"language": "français"}),
        ("set_dictation_translation", {"language": "aucune"}),
    ])  # fmt: skip
    assert "traduite en anglais" in on.text and "Dictée traduite : oui, en anglais." in settings.text
    assert "sans traduction" in same.text and "sans traduction" in off.text
    assert controls.translation == "" and controls.config.dictation.translate_to == ""
    assert controls.saved == 3


def test_mail_chosen_by_voice_with_gmail(tmp_path, monkeypatch):
    thunderbird = applications.App("org.mozilla.Thunderbird.desktop", Path("t"), "Thunderbird")
    monkeypatch.setattr(applications, "installed_apps", lambda: [thunderbird])
    controls, llm, desktop_file = FakeControls(), FakeLlm(), tmp_path / "desktop.json"
    _, (no_address,) = call_tools(controls, llm, desktop_file, [
        ("set_default_app", {"kind": "mail", "app": "Gmail"}),
    ])  # fmt: skip
    assert no_address.is_error and "onglet Bureau" in no_address.text
    controls.config.desktop.gmail = "nom@gmail.com"
    _, (settings, gmail, thunderbird_chosen, after) = call_tools(controls, llm, desktop_file, [
        ("assistant_settings", {}),
        ("set_default_app", {"kind": "mail", "app": "gmail"}),
        ("set_default_app", {"kind": "mail", "app": "thunderbird"}),
        ("assistant_settings", {}),
    ])  # fmt: skip
    assert "messagerie : Gmail (dans le navigateur)" in settings.text and not gmail.is_error
    assert not thunderbird_chosen.is_error and controls.config.desktop.gmail == ""  # Gmail no longer used
    assert "messagerie : Thunderbird" in after.text

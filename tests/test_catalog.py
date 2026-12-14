"""Tool servers of other programs we tried (catalog.py): offered when their application is
installed, set up from the catalog once added, never started before the user trusts them."""

import asyncio
import os
import sys
from pathlib import Path

import pytest
from test_agent import TEST_SERVER

from aivoicecontrol import catalog
from aivoicecontrol.agent.connectors import awaiting_text, catalog_line
from aivoicecontrol.agent.tools import ToolHub
from aivoicecontrol.agent.trust import NOT_ADDED, TrustStore
from aivoicecontrol.catalog import GIMP, catalog_specs, gimp_plugin, install_plugin, plugin_state
from aivoicecontrol.config import Config
from aivoicecontrol.desktop.applications import App

GIMP_APP = App("gimp.desktop", Path("/usr/share/applications/gimp.desktop"), "Éditeur d’image GIMP")
OTHER = App("org.gnome.Loupe.desktop", Path("/x/org.gnome.Loupe.desktop"), "Visionneur d'images")


def test_offered_when_installed_set_up_from_the_catalog_once_added():
    config = Config()
    assert catalog_specs(config, [OTHER]) == []
    offer = catalog_specs(config, [GIMP_APP])
    assert [(s.name, s.offer_only) for s in offer] == [("gimp", True)]
    assert catalog.is_app(GIMP, App("GIMP 3.0.4", Path("x.lnk"), "GIMP 3.0.4"))  # Windows: by its name
    config.mcp.catalog = ["gimp"]
    (spec,) = catalog_specs(config, [GIMP_APP])
    assert (spec.command, spec.args) == ("uvx", ["gimp3-mcp==0.2.0"])  # the version tried
    assert spec.needs_trust and spec.guard_files and spec.outside and not spec.offer_only
    assert "call_api" not in spec.only_tools and "get_state_snapshot" in spec.safe_tools
    assert "Could not connect to GIMP" in spec.advice
    config.mcp.servers = [{"name": "gimp", "command": "uvx", "args": ["gimp3-mcp"]}]
    assert catalog_specs(config, [GIMP_APP]) == []  # the user's own block takes precedence


def test_an_application_that_could_be_added_is_never_started(tmp_path):
    offer = catalog.spec_of(GIMP, offer_only=True)
    offer.command, offer.args = TEST_SERVER.command, TEST_SERVER.args  # would start, if started
    store = TrustStore(tmp_path / "trusted.json")

    def start():
        async def main():
            async with ToolHub([offer], trust=store) as hub:
                return hub.tools, dict(hub.awaiting)

        return asyncio.run(main())

    assert start() == ([], {"gimp": NOT_ADDED})
    store.refuse("gimp")  # « Ne pas proposer »: no longer mentioned
    assert start() == ([], {})
    assert catalog_line(offer, awaiting=True).endswith("(indisponible : l'utilisateur peut l'ajouter)")
    assert "son serveur d'outils n'est pas ajouté" in awaiting_text("gimp", NOT_ADDED)


def test_gimp_plugin_state(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert plugin_state(GIMP, tmp_path) == (False, plugin_state(GIMP, tmp_path)[1])
    assert "jamais été lancé" in plugin_state(GIMP, tmp_path)[1]
    (tmp_path / "config" / "GIMP" / "2.10").mkdir(parents=True)
    (tmp_path / "config" / "GIMP" / "3.0").mkdir()
    settings = tmp_path / "config" / "GIMP" / "3.2"
    settings.mkdir()
    assert plugin_state(GIMP, tmp_path) == (False, "greffon pas encore installé dans GIMP")
    plugin = settings / "plug-ins" / "gimp-mcp-plugin" / "gimp-mcp-plugin.py"
    plugin.parent.mkdir(parents=True)
    plugin.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    assert gimp_plugin(tmp_path) == plugin
    assert plugin_state(GIMP, tmp_path) == (True, "greffon installé dans GIMP 3.2")


@pytest.mark.skipif(os.name == "nt", reason="a shell script as uvx")
def test_plugin_installed_by_the_servers_own_command(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uvx = bin_dir / "uvx"
    uvx.write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/args\necho "Installed the GIMP plugin: x"\n')
    uvx.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    assert install_plugin(GIMP) == "Installed the GIMP plugin: x"
    assert (tmp_path / "args").read_text().split() == ["gimp3-mcp==0.2.0", "install-plugin"]
    uvx.write_text('#!/bin/sh\necho "No GIMP 3 settings folder found." >&2\nexit 1\n')
    with pytest.raises(RuntimeError, match="No GIMP 3 settings folder"):
        install_plugin(GIMP)
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    with pytest.raises(RuntimeError, match="uvx introuvable"):
        install_plugin(GIMP)

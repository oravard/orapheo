"""The user's trust in the tool servers they add (``[[mcp.servers]]``).

Such a server is another program, run with the user's rights: a buggy or hostile one can do
harm as soon as it starts, before any of its tools is called. So it is never started before
the user said they trust it, in the settings window (never by voice, never by the model). The
approval holds for the command it was given for (command, arguments, environment; for a server
an application runs, reached at an address: that address) and for the
tools the server showed at its first start after it (names, descriptions, parameters): when
either changes (an update, a server changing what it tells the model), the server is kept
stopped until the user approves again, shown what changed.

Only fingerprints, dates and the names and descriptions of its tools (for the user to choose
them) are kept (``trusted_servers.json`` in the state folder): never the command or its
environment, which may hold keys.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shlex
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orapheo.appdirs import replace_file, state_dir
from orapheo.translations import N_, tr

if TYPE_CHECKING:
    from orapheo.agent.tools import ServerSpec

log = logging.getLogger(__name__)

FILE_NAME = "trusted_servers.json"
SHOWN_DESCRIPTION = 600  # characters of a new or changed tool's description shown to the user
WHERE = N_("Réglages › Applications pilotées")

# Why a server is not started (ServerSpec.needs_trust)
NEW = N_("jamais approuvé")
REFUSED = N_("refusé")
COMMAND_CHANGED = N_("sa commande a changé depuis votre accord")
TOOLS_CHANGED = N_("ses outils ont changé depuis votre accord")
NOT_ADDED = N_("pas encore ajouté")  # an application of the catalog installed (catalog.py)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def launch_print(spec: ServerSpec) -> str:
    """What is run: the command, its arguments and its environment; for a server reached at an
    address, the address and the names of what is sent with each request (not its token: a new
    token is still the same server)."""
    if spec.url:
        return _digest({"url": spec.url, "headers": sorted(spec.headers or {})})
    return _digest({"command": spec.command, "args": list(spec.args), "env": dict(spec.env or {})})


def tool_print(description: str, input_schema: dict[str, Any]) -> str:
    """What the model is told of a tool."""
    return _digest({"description": description or "", "input_schema": input_schema or {}})


def command_line(command: str, args: list[str]) -> str:
    """The command as the user would type it (shown in the settings window)."""
    return shlex.join([command, *args]) if os.name != "nt" else " ".join([command, *args])


def server_line(spec: ServerSpec) -> str:
    """How the server is reached: its command, or its address (shown in the settings window)."""
    return spec.url or command_line(spec.command, spec.args)


def listing_entry(fingerprint: str, description: str, annotations: Any) -> dict[str, str]:
    """One tool of a server, as kept for the user to choose: what it says of itself (« lecture
    seule », « destructif ») is shown to them, never believed."""
    says = ""
    if annotations is not None:
        if getattr(annotations, "read_only_hint", None):
            says = "lecture seule"
        elif getattr(annotations, "destructive_hint", None):
            says = "destructif"
    return {"print": fingerprint, "description": (description or "")[:SHOWN_DESCRIPTION], "says": says}


def changes_text(changes: dict[str, list[str]]) -> str:
    """« nouveaux outils : a, b ; descriptions changées : c »."""
    parts = []
    if changes.get("new"):
        parts.append(tr("nouveaux outils : ") + ", ".join(changes["new"]))
    if changes.get("changed"):
        parts.append(tr("descriptions changées : ") + ", ".join(changes["changed"]))
    return " ; ".join(parts)


class TrustStore:
    """The approvals, read again at each question (the settings window and the service write
    and read it from different processes or moments)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or state_dir() / FILE_NAME

    # --- file --------------------------------------------------------------------------

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.warning("Trusted servers not read (%s): none trusted", exc)
            return {}
        servers = data.get("servers") if isinstance(data, dict) else None
        return {k: v for k, v in servers.items() if isinstance(v, dict)} if isinstance(servers, dict) else {}

    def _save(self, servers: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".trusted-", dir=self.path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "servers": servers}, f, ensure_ascii=False, indent=2)
        replace_file(Path(tmp), self.path)

    def record(self, name: str) -> dict[str, Any]:
        return self._load().get(name, {})

    # --- questions ---------------------------------------------------------------------

    def blocked(self, spec: ServerSpec) -> str:
        """Why ``spec`` may not be started ("" when it may)."""
        record = self.record(spec.name)
        if not record:
            return NEW
        if record.get("refused"):
            return REFUSED
        if record.get("launch") != launch_print(spec):
            return COMMAND_CHANGED
        if record.get("pending"):
            return f"{TOOLS_CHANGED} ({changes_text(record.get('changes', {}))})"
        return ""

    def check_tools(
        self,
        spec: ServerSpec,
        prints: dict[str, tuple[str, str]],
        listing: dict[str, dict[str, str]] | None = None,
        vetted: dict[str, str] | None = None,
    ) -> str:
        """The tools the started server offers (name -> (fingerprint, description)): recorded at
        its first start after the approval; "" when they are those approved, else what changed
        (kept for the user to approve). A tool taken away changes nothing the model can do
        wrong: recorded without asking. ``listing``: all the tools it has, offered or not
        (name -> fingerprint, description, what it says of itself), kept for the user to choose
        among them in the settings window (``listing``, ``choose``). ``vetted``: the tools as
        tried and shipped with the assistant (name -> fingerprint): one of them newly offered,
        unchanged (a catalog card offering more of its server's tools), is approved without
        asking."""
        servers = self._load()
        record = servers.get(spec.name)
        if not record:
            return NEW
        if listing is not None and record.get("listing") != listing:
            record["listing"] = listing
            self._save(servers)
        now = {name: fp for name, (fp, _) in prints.items()}
        approved = record.get("tools")
        if approved is None:
            record["tools"] = now
            self._save(servers)
            return ""
        new = sorted(n for n in now if n not in approved)
        if added := [n for n in new if vetted and vetted.get(n) == now[n]]:
            approved = record["tools"] = {**approved, **{n: now[n] for n in added}}
            self._save(servers)
            new = [n for n in new if n not in added]
        changed = sorted(n for n in now if n in approved and approved[n] != now[n])
        if not new and not changed:
            if set(approved) != set(now):  # only tools taken away
                record["tools"] = now
                self._save(servers)
            return ""
        record["pending"] = now
        record["changes"] = {"new": new, "changed": changed}
        record["shown"] = {n: (prints[n][1] or "")[:SHOWN_DESCRIPTION] for n in new + changed}
        self._save(servers)
        return f"{TOOLS_CHANGED} ({changes_text(record['changes'])})"

    def changes(self, name: str) -> tuple[dict[str, list[str]], dict[str, str]]:
        """The tools changed since the approval, and their new descriptions (to show)."""
        record = self.record(name)
        if not record.get("pending"):
            return {}, {}
        return record.get("changes", {}), record.get("shown", {})

    def listing(self, name: str) -> dict[str, dict[str, str]]:
        """All the tools of a server trusted and started once (name -> its ``listing_entry``),
        {} before; {} too while its tools await the user's approval (they choose once they have
        seen what changed)."""
        record = self.record(name)
        if record.get("refused") or record.get("pending") or not isinstance(record.get("listing"), dict):
            return {}
        return record["listing"]

    # --- the user's decisions (settings window) ------------------------------------------

    def choose(self, name: str, offered: list[str]) -> None:
        """The tools the user chose to offer, among those listed: approved as they were shown to
        them (a tool offered again is not « new »; one changed since is still caught at the
        next start, its fingerprint being the one listed)."""
        servers = self._load()
        record = servers.get(name, {})
        listing = record.get("listing")
        if record.get("refused") or record.get("pending") or not isinstance(listing, dict):
            return
        record["tools"] = {n: listing[n]["print"] for n in offered if n in listing}
        self._save(servers)
        log.info("Tools of %s chosen by the user: %s", name, ", ".join(offered) or "aucun")

    def approve(self, spec: ServerSpec) -> None:
        """Trusted, with all its tools: those it offers now if their change was shown, else
        those it offers at its next start."""
        servers = self._load()
        old = servers.get(spec.name, {})
        launch = launch_print(spec)
        tools = None
        if old.get("launch") == launch and not old.get("refused"):
            tools = old.get("pending") or old.get("tools")
        servers[spec.name] = {
            "launch": launch,
            "approved": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "tools": tools,
        }
        if tools is not None and "listing" in old:  # the same program: its tools still to choose
            servers[spec.name]["listing"] = old["listing"]
        self._save(servers)
        log.info("Tool server %s trusted by the user", spec.name)

    def carry(self, old: ServerSpec, new: ServerSpec) -> bool:
        """The approval of ``old`` given to ``new``, the same program under another entry (a
        server added by hand become its catalog card, catalog.adopt_own): only when ``old`` was
        approved as it is; its tools kept. Whether it was carried."""
        servers = self._load()
        record = servers.get(old.name)
        if not record or record.get("refused") or record.get("launch") != launch_print(old):
            return False
        if old.name != new.name:
            servers.pop(old.name)
        servers[new.name] = {**record, "launch": launch_print(new)}
        self._save(servers)
        log.info("Approval of tool server %s carried to %s", old.name, new.name)
        return True

    def refuse(self, name: str) -> None:
        """Not started, and not mentioned again (to the user or the model)."""
        servers = self._load()
        servers[name] = {"refused": True, "approved": time.strftime("%Y-%m-%dT%H:%M:%S")}
        self._save(servers)
        log.info("Tool server %s refused by the user", name)

    def forget(self, name: str) -> None:
        """Trust withdrawn: asked again."""
        servers = self._load()
        if servers.pop(name, None) is not None:
            self._save(servers)
            log.info("Trust in tool server %s withdrawn", name)

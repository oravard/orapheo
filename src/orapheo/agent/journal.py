"""Journal of commands: what was asked, what the model did with which tools, and what came of it.

One JSON line per request, in ``<user state dir>/orapheo/actions.jsonl``
(``~/.local/state/orapheo/`` on Linux). Requests without any tool call are recorded
too: a model claiming an action it never performed shows up there. The file stays on this
computer.

The account given to the user (:func:`account`) is built from these records, never from
what the model says it did.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from orapheo.agent.agent import (
    AUTO,
    CONFIRMED,
    DENIED,
    INVALID,
    PLANNED,
    REFUSED,
    SCHEDULED,
    SESSION,
    Action,
    AgentResult,
    whole_home_search,
)
from orapheo.agent.plan import PLAN_TOOL, Plan
from orapheo.appdirs import state_dir
from orapheo.translations import N_, tr

log = logging.getLogger(__name__)

MAX_RESULT_CHARS = 2000  # tool results kept in the journal

DECISION_LABELS = {
    AUTO: N_("autorisé"),
    CONFIRMED: N_("confirmé"),
    SESSION: N_("confirmé pour la session"),
    REFUSED: N_("refusé par l'utilisateur"),
    DENIED: N_("interdit à ce modèle"),
    INVALID: N_("appel invalide"),
    SCHEDULED: N_("tâche programmée"),
    PLANNED: N_("approuvé avec le plan"),
}

# Short French descriptions of the built-in tools, for accounts and the journal window
TOOL_LABELS = {
    "web_search": N_("recherche web"),
    "search_files": N_("recherche de fichiers"),
    "save_quick_command": N_("commande rapide"),
    "open_path": N_("ouverture"),
    "create_folder": N_("création de dossier"),
    "write_text_file": N_("écriture de fichier texte"),
    "copy_path": N_("copie"),
    "move_path": N_("déplacement"),
    "trash_path": N_("mise à la corbeille"),
    "launch_app": N_("lancement d'application"),
    "open_project": N_("ouverture de projet"),
    "system_status": N_("état de l'ordinateur"),
    "disk_usage": N_("espace disque"),
    "service_status": N_("état des services"),
    "network_status": N_("état du réseau"),
    "list_processes": N_("liste des programmes"),
    "signal_process": N_("signal à un programme"),
    "session_info": N_("état de la session"),
    "lock_screen": N_("verrouillage de l'écran"),
    "power_action": N_("veille ou extinction"),
    "cancel_power_action": N_("annulation de la veille ou de l'extinction"),
    "keep_awake": N_("maintien éveillé"),
    "volume": N_("volume"),
    "assistant_settings": N_("réglages de l'assistant"),
    "set_punctuation": N_("ponctuation de la dictée"),
    "set_dictation_translation": N_("dictée traduite"),
    "editor_state": N_("état de l'éditeur"),
    "editor_read": N_("lecture d'un fichier de l'éditeur"),
    "editor_propose_edit": N_("modification proposée dans l'éditeur"),
    "editor_apply_edit": N_("modification appliquée dans l'éditeur"),
    "editor_discard_edit": N_("proposition abandonnée"),
    "editor_diagnostics": N_("erreurs signalées par l'éditeur"),
    "editor_open": N_("ouverture dans l'éditeur"),
    "editor_save": N_("enregistrement dans l'éditeur"),
    "accept_proposal": N_("proposition acceptée dans Symbolical"),
    "reject_proposal": N_("proposition rejetée dans Symbolical"),
    "set_speech": N_("réponses à voix haute"),
    "set_voice": N_("voix de l'assistant"),
    "set_model": N_("changement de modèle"),
    "set_model_permission": N_("autorisations du modèle"),
    "set_default_app": N_("application par défaut"),
    "list_windows": N_("liste des fenêtres"),
    "read_window": N_("lecture de fenêtre"),
    "focus_window": N_("passage à la fenêtre"),
    "act": N_("action dans une fenêtre"),
    "show_numbers": N_("numéros affichés"),
    "hide_numbers": N_("numéros enlevés"),
    "click_number": N_("clic sur un numéro"),
    "press_keys": N_("touches"),
    "type_text": N_("texte tapé"),
    "dictate": N_("dictée"),
    "get_selection": N_("lecture de la sélection"),
    "replace_selection": N_("remplacement de la sélection"),
    "get_clipboard": N_("lecture du presse-papiers"),
    "copy_to_clipboard": N_("copie dans le presse-papiers"),
    "find_contact": N_("recherche de contact"),
    "compose_email": N_("rédaction de message"),
    "send_email": N_("envoi de message"),
    "send_open_email": N_("envoi du message en cours de rédaction"),
    "read_document": N_("lecture de document"),
    "save_corrected_copy": N_("copie corrigée"),
    "export_pdf": N_("création de PDF"),
    "plan_steps": N_("plan"),
    "step_done": N_("étape du plan"),
    "run_macro": N_("macro"),
    "save_macro": N_("enregistrement de macro"),
    "list_macros": N_("liste des macros"),
    "delete_macro": N_("suppression de macro"),
    "list_emails": N_("liste des messages reçus"),
    "read_email": N_("lecture de message"),
    "reply_email": N_("réponse à un message"),
    "save_attachment": N_("enregistrement de pièce jointe"),
    "schedule_reminder": N_("rappel programmé"),
    "schedule_tool": N_("tâche programmée"),
    "schedule_request": N_("demande programmée"),
    "list_tasks": N_("liste des tâches programmées"),
    "cancel_task": N_("annulation de tâche programmée"),
    "delegate_work": N_("travail confié à Claude Code"),
    "delegated_work_status": N_("état du travail de Claude Code"),
    "stop_delegated_work": N_("arrêt de Claude Code"),
}
ACT_VERBS = {
    "cliquer": N_("cliquer sur"), "saisir": N_("saisir"), "remplacer": N_("remplacer"),
    "inserer": N_("insérer"),
    "cocher": N_("cocher"), "decocher": N_("décocher"),
}  # fmt: skip


def default_journal_path() -> Path:
    return state_dir() / "actions.jsonl"


def to_record(result: AgentResult, when: datetime | None = None) -> dict[str, Any]:
    actions = []
    for action in result.actions:
        entry = asdict(action)
        entry["duration_s"] = round(action.duration_s, 3)
        if not entry["server"]:
            del entry["server"]  # the agent's own tools: plan, macros
        del entry["for_session"], entry["by_click"]  # the question's buttons
        for key in ("why", "fallback", "heard"):  # only for a question
            if not entry[key]:
                del entry[key]
        if len(entry["result"]) > MAX_RESULT_CHARS:
            entry["result"] = entry["result"][:MAX_RESULT_CHARS] + " […]"
        actions.append(entry)
    return {
        "time": (when or datetime.now()).isoformat(timespec="seconds"),
        "request": result.request,
        "answer": result.answer,
        "error": result.error,
        "models": list(dict.fromkeys(result.models)),
        "fallbacks": list(result.fallbacks),
        "turns": result.turns,
        "llm_s": list(result.llm_s),
        "duration_s": round(result.duration_s, 2),
        "actions": actions,
        **({"voice": result.voice} if result.voice else {}),
        **({"context": result.context} if result.context else {}),
        **({"desktop": result.desktop} if result.desktop else {}),
        **({"plan": result.plan} if result.plan else {}),
        **({"closed": list(result.closed)} if result.closed else {}),
        **({"apps": list(result.apps)} if result.apps else {}),
        **({"tokens": token_totals(result.usage)} if result.usage else {}),
    }


def token_totals(turns: list[dict[str, Any]]) -> dict[str, Any]:
    """A request's tokens: its totals, then each turn (``Usage.as_record``) under « turns »."""
    totals: dict[str, Any] = {"in": 0, "out": 0}
    for turn in turns:
        for key in ("in", "out", "cached", "written", "reasoning"):
            if turn.get(key):
                totals[key] = totals.get(key, 0) + turn[key]
        if turn.get("cost") is not None:
            totals["cost"] = round(totals.get("cost", 0.0) + turn["cost"], 8)
    totals["turns"] = list(turns)
    return totals


def thousands(n: float) -> str:
    """« 52 300 »: French grouping by thin spaces."""
    return f"{n:,.0f}".replace(",", "\u202f")


def token_stats(records: list[dict[str, Any]]) -> list[str]:
    """Lines of statistics on the tokens of the requests sent to a model: totals, per request,
    per turn, per model. ``records``: as read from the journal (any order)."""
    counted = [r for r in records if r.get("tokens")]
    if not counted:
        return ["Aucune demande avec un décompte de jetons dans le journal."]
    times = sorted(r.get("time", "") for r in counted)
    ins = sorted(r["tokens"].get("in", 0) for r in counted)
    turns = [t for r in counted for t in r["tokens"].get("turns") or []]
    total_in, total_out = sum(ins), sum(r["tokens"].get("out", 0) for r in counted)
    costs = [r["tokens"]["cost"] for r in counted if r["tokens"].get("cost") is not None]
    biggest = max(counted, key=lambda r: r["tokens"].get("in", 0))
    lines = [
        f"{len(counted)} demandes envoyées à un modèle, {len(turns)} échanges, "
        f"du {times[0][:10]} au {times[-1][:10]}",
        f"Total : {thousands(total_in)} jetons envoyés, {thousands(total_out)} reçus"
        + (f", coût {sum(costs):.4f} $" if costs else ""),
        f"Par demande : {thousands(total_in / len(counted))} envoyés en moyenne, "
        f"médiane {thousands(ins[len(ins) // 2])}, au plus {thousands(ins[-1])} "
        f"(« {biggest.get('request', '')[:60]} »)",
    ]
    if turns:
        tools = [t.get("tools", 0) for t in turns]
        lines.append(
            f"Par échange : {thousands(sum(t.get('in', 0) for t in turns) / len(turns))} envoyés en moyenne, "
            f"{sum(tools) / len(tools):.0f} outils offerts en moyenne"
        )
    by_model: dict[str, list[dict[str, Any]]] = {}
    for turn in turns:
        by_model.setdefault(turn.get("model") or "?", []).append(turn)
    if by_model:
        lines.append("Par modèle :")
    for model, model_turns in sorted(by_model.items(), key=lambda kv: -sum(t.get("in", 0) for t in kv[1])):
        sent = sum(t.get("in", 0) for t in model_turns)
        received = sum(t.get("out", 0) for t in model_turns)
        model_costs = [t["cost"] for t in model_turns if t.get("cost") is not None]
        lines.append(
            f"  {short_model(model)} : {len(model_turns)} échanges, {thousands(sent)} envoyés "
            f"({thousands(sent / len(model_turns))} par échange), {thousands(received)} reçus"
            + (f", coût {sum(model_costs):.4f} $" if model_costs else "")
        )
    return lines + family_stats(counted)


# Kinds of action for the statistics: by the server of the tool (the agent's own tools by name)
FAMILY_BY_SERVER = {
    "vscode": "Éditeur VS Code", "libreoffice": "LibreOffice", "wordcraft": "WordCraft",
    "blender": "Blender", "gimp": "GIMP", "symbolical": "Symbolical",
    "mail": "Courrier", "mailcraft": "Courrier",
    "desktop": "Fenêtres, presse-papiers", "files": "Fichiers, documents",
    "documents": "Fichiers, documents", "web": "Web", "apps": "Lancement d'applications",
    "assistant": "Réglages de l'assistant", "tasks": "Tâches programmées",
    "claude_code": "Claude Code",
    "processes": "Système", "system": "Système", "session": "Système",
}  # fmt: skip
MACRO_TOOLS = {"run_macro", "save_macro", "list_macros", "delete_macro", "save_quick_command"}
UNCOUNTED_TOOLS = {"plan_steps", "step_done", "use_app"}  # around the actions, not one of them
NO_TOOL_FAMILY = "Sans outil"


def action_family(action: dict[str, Any]) -> str:
    tool, server = action.get("tool", ""), action.get("server", "")
    if tool in MACRO_TOOLS:
        return "Macros, commandes rapides"
    if tool.startswith("editor_"):
        return FAMILY_BY_SERVER["vscode"]
    return FAMILY_BY_SERVER.get(server, server or "Autre")


def request_family(record: dict[str, Any]) -> str:
    """The kind of action a request mostly did: the family of most of its tool calls (the first
    one on a tie), « Sans outil » for an answer alone."""
    families = [action_family(a) for a in record.get("actions") or [] if a.get("tool") not in UNCOUNTED_TOOLS]
    if not families:
        return NO_TOOL_FAMILY
    best = max(families.count(f) for f in families)
    return next(f for f in families if families.count(f) == best)


def family_stats(counted: list[dict[str, Any]]) -> list[str]:
    """One line per kind of action (request_family), the heaviest first: requests, tokens sent
    (median, maximum), turns, the first turn (instructions and tools offered: sent again at
    every turn), share read from the provider's cache, cost."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for record in counted:
        groups.setdefault(request_family(record), []).append(record)
    width = max(len(f) for f in groups)
    lines = [
        "Par famille d'action (envoyés : médiane / plus forte ; 1er échange : consignes et outils) :",
        f"  {'':{width}}  demandes  envoyés            échanges  1er échange  cache  coût",
    ]
    for family, records in sorted(
        groups.items(), key=lambda kv: -sum(r["tokens"].get("in", 0) for r in kv[1])
    ):
        ins = sorted(r["tokens"].get("in", 0) for r in records)
        turns = [r["tokens"].get("turns") or [] for r in records]
        firsts = sorted(t[0].get("in", 0) for t in turns if t)
        cached = sum(r["tokens"].get("cached", 0) for r in records)
        costs = [r["tokens"]["cost"] for r in records if r["tokens"].get("cost") is not None]
        sent = f"{thousands(ins[len(ins) // 2])} / {thousands(ins[-1])}"
        first = thousands(firsts[len(firsts) // 2]) if firsts else "-"
        lines.append(
            f"  {family:{width}}  {len(records):>8}  {sent:<17}  "
            f"{sum(len(t) for t in turns) / len(records):>8.1f}  {first:>11}  "
            f"{100 * cached / max(sum(ins), 1):>4.0f} %  " + (f"{sum(costs):.3f} $" if costs else "-")
        )
    return lines


def application_of(action: dict[str, Any], record: dict[str, Any]) -> str:
    """The application whose own tool did the action (agent/connectors.py), else empty."""
    server = action.get("server", "")
    return server if server and server in (record.get("apps") or []) else ""


def describe_tokens(record: dict[str, Any]) -> str:
    """« 52 300 jetons envoyés, 900 reçus (dont 600 de réflexion), 61 outils, 0 $ » ; empty when the
    request was not sent to a model, or the API did not count."""
    tokens = record.get("tokens")
    if not tokens:
        return ""
    text = tr("{count} jetons envoyés").format(count=thousands(tokens.get("in", 0)))
    if cached := tokens.get("cached"):
        text += tr(" (dont {count} en cache)").format(count=thousands(cached))
    text += tr(", {count} reçus").format(count=thousands(tokens.get("out", 0)))
    if reasoning := tokens.get("reasoning"):
        text += tr(" (dont {count} de réflexion)").format(count=thousands(reasoning))
    tools = [t.get("tools", 0) for t in tokens.get("turns") or []]
    if tools and max(tools):
        text += tr(", {count} outils offerts").format(count=max(tools))
    if (cost := tokens.get("cost")) is not None:
        text += tr(", coût {cost} $").format(cost=f"{cost:.4f}") if cost else tr(", gratuit")
    return text


class ActionJournal:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_journal_path()
        self._lock = threading.Lock()

    def record(self, result: AgentResult) -> None:
        """Append one request. Never raises: a journal failure is logged, the command goes on."""
        line = json.dumps(to_record(result), ensure_ascii=False)
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
        except OSError as exc:
            log.error("Journal not written (%s): %s", self.path, exc)


def read_journal(path: Path | None = None, limit: int | None = None) -> list[dict[str, Any]]:
    """Recorded requests, most recent first. Damaged lines are skipped."""
    path = path or default_journal_path()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    records = []
    for line in reversed(lines):
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
        if limit is not None and len(records) >= limit:
            break
    return records


def heard_differently(record: dict[str, Any]) -> str:
    """What Whisper heard, when it differs from the request given to the model (slash converted,
    hallucination removed); empty otherwise."""
    heard = (record.get("voice") or {}).get("heard", "")
    return heard if " ".join(heard.split()) != record.get("request", "") else ""


def short_model(model: str) -> str:
    """« nemotron-3.5-lightning:free » for « nvidia/nemotron-3.5-lightning:free »."""
    return model.rsplit("/", 1)[-1] if model else "-"


# --- accounts --------------------------------------------------------------------------------


def action_label(action: Action | dict[str, Any]) -> str:
    """« mise à la corbeille « ~/Documents/a.txt » »: the tool and its main argument."""
    a = action if isinstance(action, dict) else asdict(action)
    label = tr(TOOL_LABELS.get(a["tool"], a["tool"]))
    args = a.get("arguments") or {}
    if a["tool"] == "act" and args.get("label"):  # « saisir « Jean » dans « Nom » »
        verb = ACT_VERBS.get(str(args.get("action") or "cliquer"), str(args.get("action")))
        text, field = args.get("text") or "", args["label"]
        if verb == "saisir":
            done = tr(" et valider") if args.get("submit") else ""
            return tr("saisir « {text} » dans « {field} »").format(text=text, field=field) + done
        if verb == "remplacer" and not text:
            return tr("supprimer « {find} » dans « {field} »").format(
                find=(args.get("find") or "").strip(), field=field
            )
        if verb == "remplacer":
            return tr("remplacer « {find} » par « {text} » dans « {field} »").format(
                find=args.get("find") or "", text=text, field=field
            )
        if verb == "insérer":
            if not args.get("find"):
                return tr("insérer « {text} » à la fin de « {field} »").format(text=text, field=field)
            if args.get("position") == "avant":
                return tr("insérer « {text} » avant « {find} » dans « {field} »").format(
                    text=text, find=args["find"], field=field
                )
            return tr("insérer « {text} » après « {find} » dans « {field} »").format(
                text=text, find=args["find"], field=field
            )
        return tr("{verb} « {label} »").format(verb=tr(verb), label=args["label"])
    if a["tool"] == "click_number" and args.get("number"):
        if args.get("action") == "ouvrir":
            return tr("ouvrir le numéro {number}").format(number=args["number"])
        return tr("cliquer sur le numéro {number}").format(number=args["number"])
    if a["tool"] == "press_keys" and args.get("keys"):
        where = tr(" dans « {window} »").format(window=args["window"]) if args.get("window") else ""
        return tr("appuyer sur « {keys} »").format(keys=args["keys"]) + where
    if a["tool"] == "type_text" and args.get("text"):
        text = str(args["text"])
        shown = text if len(text) <= 80 else text[:80] + "…"
        where = tr(" dans « {window} »").format(window=args["window"]) if args.get("window") else ""
        return tr("taper « {text} »").format(text=shown) + where
    if a["tool"] == "schedule_tool" and args.get("tool"):
        from orapheo.agent.tasks import scheduled_request

        return f"{label} : {scheduled_request(args)}"
    if a["tool"] == "cancel_task" and args.get("number") is not None:
        if args["number"]:
            return tr("{label} n° {number}").format(label=label, number=args["number"])
        return tr("{label} : toutes").format(label=label)
    if a["tool"] == "open_path" and args.get("path") and args.get("app"):
        return tr("{label} « {target} » avec {app}").format(label=label, target=args["path"], app=args["app"])
    keys = (
        "message", "request", "work", "path", "source", "project", "name", "window", "query", "folder", "to",
    )  # fmt: skip
    value = next((args[k] for k in keys if args.get(k)), "")
    target = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
    return tr("{label} « {target} »").format(label=label, target=target) if target else label


# What well-known shortcuts do, for the confirmation (« fermer « COSMIC Files » » rather than
# « appuyer sur « alt+F4 » »): only shortcuts meaning the same in every application. Key:
# (modifiers, key) as keys.parse gives them; value: (with the window, without it).
KEY_MEANINGS = {
    (("alt",), "F4"): (N_("fermer « {window} »"), N_("fermer la fenêtre au premier plan")),
    (("ctrl",), "q"): (N_("quitter « {window} »"), N_("quitter l'application au premier plan")),
    (("ctrl",), "w"): (N_("fermer l'onglet ou le document en cours dans « {window} »"),
                       N_("fermer l'onglet ou le document en cours")),
    (("ctrl",), "s"): (N_("enregistrer dans « {window} »"), N_("enregistrer")),
    (("ctrl", "shift"), "s"): (N_("enregistrer sous un autre nom dans « {window} »"),
                               N_("enregistrer sous un autre nom")),
    (("ctrl",), "p"): (N_("imprimer depuis « {window} »"), N_("imprimer")),
    (("ctrl",), "z"): (N_("annuler la dernière modification dans « {window} »"),
                       N_("annuler la dernière modification")),
    (("ctrl",), "a"): (N_("tout sélectionner dans « {window} »"), N_("tout sélectionner")),
    (("ctrl",), "x"): (N_("couper la sélection dans « {window} »"), N_("couper la sélection")),
    (("ctrl",), "v"): (N_("coller dans « {window} »"), N_("coller")),
    ((), "Return"): (N_("valider dans « {window} »"), N_("valider")),
    ((), "Delete"): (N_("supprimer la sélection dans « {window} »"), N_("supprimer la sélection")),
    (("shift",), "Delete"): (N_("supprimer définitivement la sélection dans « {window} »"),
                             N_("supprimer définitivement la sélection")),
}  # fmt: skip
TOOL_VERBS = {
    "open_path": N_("ouvrir"), "launch_app": N_("lancer"), "open_project": N_("ouvrir le projet"),
    "focus_window": N_("passer à la fenêtre"), "read_window": N_("lire la fenêtre"),
    "compose_email": N_("écrire un message à"), "web_search": N_("chercher sur le web"),
    "send_email": N_("envoyer un message à"), "export_pdf": N_("créer le PDF de"),
    "save_corrected_copy": N_("enregistrer une copie corrigée de"), "read_document": N_("lire le document"),
    "search_files": N_("chercher les fichiers"),
}  # fmt: skip

PROCESS_VERBS = {
    "terminate": N_("arrêter"),
    "kill": N_("forcer l'arrêt de"),
    "suspend": N_("suspendre"),
    "resume": N_("reprendre"),
}
POWER_VERBS = {
    "suspend": N_("mettre l'ordinateur en veille"),
    "hibernate": N_("mettre l'ordinateur en veille prolongée"),
    "poweroff": N_("éteindre l'ordinateur"), "reboot": N_("redémarrer l'ordinateur"),
    "logout": N_("fermer la session"),
}  # fmt: skip

MAX_WORK_CHARS = 200  # of a work handed over, in its question: whole in the window

PERMISSION_VERBS = {
    "allow": N_("autoriser sans confirmation"), "confirm": N_("demander confirmation pour"),
    "deny": N_("interdire"),
}  # fmt: skip


# What cannot be undone in a window (desktop/irreversible.py): {element} is the button's real
# name, or the keys
IRREVERSIBLE_VERBS = {
    "send": N_("envoyer ou publier, avec « {element} »"),
    "delete": N_("supprimer, avec « {element} »"),
    "lose": N_("perdre les modifications non enregistrées, avec « {element} »"),
    "pay": N_("payer ou commander, avec « {element} »"),
    "sign": N_("signer, avec « {element} »"),
}


def action_request(action: Action | dict[str, Any]) -> str:
    """What the action will do, for the confirmation (« fermer « COSMIC Files » »,
    « mettre à la corbeille « ~/a.txt » »): built from the action, never from the model's
    words; the arguments themselves stay in the window."""
    a = action if isinstance(action, dict) else asdict(action)
    args = a.get("arguments") or {}
    tool = a["tool"]
    if args.get("irreversible") in IRREVERSIBLE_VERBS:  # built by the agent, from the real element
        what = tr(IRREVERSIBLE_VERBS[args["irreversible"]]).format(element=args.get("element") or "?")
        where = tr(" dans « {window} »").format(window=args["window"]) if args.get("window") else ""
        return what + where + (f" : « {args['message']} »" if args.get("message") else "")
    if tool == PLAN_TOOL and args.get("steps"):
        plan = Plan.of_lines([str(step) for step in args["steps"]]).spoken()
        if args.get("need"):  # a step needs it: the whole plan is asked
            return tr("{need} (pour : {plan})").format(need=args["need"], plan=plan)
        if args.get("macro"):
            return tr("lancer la macro « {name} » : {plan}").format(name=args["macro"], plan=plan)
        return tr("suivre ce plan : {plan}").format(plan=plan)
    if tool == "save_macro" and args.get("name") and args.get("steps"):
        plan = Plan.of_lines([str(step) for step in args["steps"]]).spoken()
        verb = (
            tr("remplacer la macro « {name} » par")
            if args.get("replaces")
            else tr("enregistrer la macro « {name} » :")
        )
        return f"{verb.format(name=args['name'])} {plan}"
    if tool == "save_quick_command" and args.get("name") and args.get("steps"):
        plan = Plan.of_lines([str(step) for step in args["steps"]]).spoken()
        verb = (
            tr("remplacer la commande rapide « {name} » par")
            if args.get("replaces")
            else tr("enregistrer la commande rapide « {name} » :")
        )
        return f"{verb.format(name=args['name'])} {plan}"
    if tool == "delete_macro" and args.get("name") and args.get("quick"):
        return tr("supprimer la commande rapide « {name} »").format(name=args["name"])
    if tool == "delete_macro" and args.get("name"):
        return tr("supprimer la macro « {name} »").format(name=args["name"])
    if tool == "run_macro" and args.get("name"):
        return tr("lancer la macro « {name} »").format(name=args["name"])
    if tool == "press_keys" and args.get("keys"):
        return _keys_meaning(str(args["keys"]), args.get("window")) or action_label(a)
    if tool == "schedule_tool" and args.get("tool"):
        from orapheo.agent.tasks import scheduled_request

        return scheduled_request(args)
    if tool == "search_files" and whole_home_search(Action(tool, args)):
        what = args.get("name") or args.get("contains_text") or args.get("kind") or tr("des fichiers")
        return tr("chercher « {what} » dans tout le dossier personnel").format(what=what)
    if tool == "trash_path" and args.get("path"):
        return tr("mettre à la corbeille « {path} »").format(path=args["path"])
    if tool == "signal_process" and args.get("target"):
        verb = tr(PROCESS_VERBS.get(str(args.get("action")), N_("envoyer un signal à")))
        target = str(args["target"]).strip()
        if target.isdigit():
            return tr("{verb} le processus {target}").format(verb=verb, target=target)
        return tr("{verb} « {target} »").format(verb=verb, target=target)
    if tool == "power_action" and args.get("action") in POWER_VERBS:
        try:
            minutes = float(args.get("delay_minutes") or 0)
        except (TypeError, ValueError):
            minutes = 0
        delay = tr(" dans {minutes} min").format(minutes=f"{minutes:g}") if minutes > 0 else ""
        return tr(POWER_VERBS[args["action"]]) + delay
    if tool == "editor_apply_edit" and args.get("proposal"):
        number = args["proposal"]
        return tr("appliquer dans l'éditeur la modification proposée n° {number}").format(number=number)
    if tool == "editor_save":
        if args.get("file"):
            return tr("enregistrer « {file} » dans l'éditeur").format(file=args["file"])
        return tr("enregistrer le fichier actif de l'éditeur")
    if tool == "set_model" and args.get("number"):
        return tr("utiliser le modèle de langage n° {number}").format(number=args["number"])
    if tool == "set_model_permission" and args.get("level") in PERMISSION_VERBS:
        return tr(PERMISSION_VERBS[args["level"]]) + tr(" les actions à risque du modèle en cours")
    if tool == "send_open_email":
        return tr("envoyer le message en cours de rédaction") + (
            tr(" « {window} »").format(window=args["window"]) if args.get("window") else ""
        )
    if tool == "delegate_work" and args.get("work"):  # its folder found before asking (delegate.py)
        work = " ".join(str(args["work"]).split())
        work = work if len(work) <= MAX_WORK_CHARS else work[:MAX_WORK_CHARS].rstrip() + "…"
        said = N_("confier à Claude Code, dans « {folder} » : « {work} »")
        if args.get("follow"):
            said = N_("dire à Claude Code, dans « {folder} » : « {work} »")
        return tr(said).format(folder=args.get("folder") or "?", work=work)
    if tool == "copy_path" and args.get("source") and args.get("destination"):
        return tr("copier « {source} » vers « {destination} »").format(
            source=args["source"], destination=args["destination"]
        )
    if tool == "create_folder" and args.get("path"):
        return tr("créer le dossier « {path} »").format(path=args["path"])
    if tool == "write_text_file" and args.get("path"):
        verb = {"replace": N_("remplacer le texte de"), "append": N_("ajouter du texte à la fin de")}
        return tr("{verb} « {path} »").format(
            verb=tr(verb.get(str(args.get("mode")), N_("créer le fichier"))), path=args["path"]
        )
    if tool == "move_path" and args.get("source") and args.get("destination"):
        source, dest = args["source"], str(args["destination"])
        if "/" not in dest and not dest.startswith("~"):
            return tr("renommer « {source} » en « {name} »").format(source=source, name=dest.strip())
        return tr("déplacer « {source} » vers « {destination} »").format(source=source, destination=dest)
    if tool in TOOL_VERBS:
        label = action_label(a)
        target = label[len(tr(TOOL_LABELS[tool])) :]
        return tr(TOOL_VERBS[tool]) + target if target else action_label(a)
    return action_label(a)  # « act »: already « saisir « Jean » dans « Nom » »


def _keys_meaning(keys: str, window: str | None) -> str | None:
    from orapheo.desktop.keys import KeyNameError, parse

    try:
        combos = parse(keys)
    except KeyNameError:
        return None
    if len(combos) != 1:  # « Tab Tab Entrée »: said as such
        return None
    modifiers, key = combos[0]
    meaning = KEY_MEANINGS.get((tuple(sorted(set(modifiers))), key if len(key) > 1 else key.lower()))
    if meaning is None:
        return None
    return tr(meaning[0]).format(window=window) if window else tr(meaning[1])


def describe_action(action: Action | dict[str, Any]) -> str:
    """« mise à la corbeille « ~/Documents/a.txt » : refusé par l'utilisateur »."""
    a = action if isinstance(action, dict) else asdict(action)
    text = action_label(a)
    if a.get("decision") in (REFUSED, DENIED, INVALID):
        return f"{text} : {tr(DECISION_LABELS[a['decision']])}"
    return f"{text} : {tr('fait') if a.get('ok') else tr('échec')}"


def account(result: AgentResult) -> str:
    """What was really done, from the recorded actions (not from the model's answer)."""
    if not result.actions:
        return tr("Aucune action effectuée.")
    done = [a for a in result.actions if a.ok]
    lines = [
        tr("{done} action(s) effectuée(s) sur {count} demandée(s).").format(
            done=len(done), count=len(result.actions)
        )
    ]
    lines += [f"- {describe_action(a)}" for a in result.actions]
    return "\n".join(lines)


MAX_NOTIFIED_ACTIONS = 4


def plain_text(text: str) -> str:
    """The answer without Markdown emphasis or code marks (models add them despite the prompt)."""
    text = re.sub(r"(\*\*|__)(.+?)\1", r"\2", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"^#+\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"[ \t]+$", "", text, flags=re.MULTILINE)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def notification(result: AgentResult) -> str:
    """Notification text: the model's answer (or the error), then what was really done."""
    if result.cancelled:
        lines = [tr("Demande annulée.")]
    else:
        lines = [
            plain_text(result.answer) or (f"⚠ {result.error}" if result.error else tr("(pas de réponse)"))
        ]
    if result.error and result.answer and not result.cancelled:
        lines.append(f"⚠ {result.error}")
    if not result.actions:
        lines.append(tr("Aucune action effectuée."))
    for a in result.actions[:MAX_NOTIFIED_ACTIONS]:
        lines.append(("✓ " if a.ok else "✗ ") + describe_action(a))
    if len(result.actions) > MAX_NOTIFIED_ACTIONS:
        lines.append(
            tr("… et {count} autre(s) (voir le journal)").format(
                count=len(result.actions) - MAX_NOTIFIED_ACTIONS
            )
        )
    return "\n".join(lines)

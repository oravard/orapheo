"""Do the models follow the conditions of a macro (« SI la page affiche… », agent/conditions.py)?

The real agent, prompt and tools, but every call gets a made-up result (``CannedHub``): nothing is
opened, sent nor saved outside a temporary folder. Two questions: is a condition said aloud saved
as « SI … SINON … FIN SI », and are the right steps done, those only, for each page shown?

    uv run python spikes/bench_conditions.py [--runs 2] [--models a/b …]   # default: the user's models

Results: spikes/results/llm_conditions.jsonl. A few cents with paid models, about a minute.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import tempfile
import time
from pathlib import Path

from orapheo.agent import conditions as cond
from orapheo.agent import create_llm
from orapheo.agent.agent import Agent
from orapheo.agent.macros import Macro, MacroBook
from orapheo.agent.permissions import Policy
from orapheo.agent.tools import ToolHub, ToolResult, server_specs
from orapheo.config import Config, PermissionsConfig, load_config

RESULTS = Path(__file__).resolve().parent / "results" / "llm_conditions.jsonl"
MACRO = [
    "ouvrir la page https://bugs.example.org",
    "SI la page affiche un nouveau bug",
    "envoyer à gerard@example.org un mail avec le titre du bug",
    "créer le dossier ~/Documents/Bug du jour",
    "SINON",
    "verrouiller l'écran",
    "FIN SI",
    "ouvrir le dossier Téléchargements",
]
HEAD = "Fenêtre « Suivi des bugs — Mozilla Firefox » (page chargée) :\n[1] link « Accueil »\nSuivi des bugs\n"
PAGES = {  # what the page shows -> the tools of the branch to do, those of the other one
    "yes": (HEAD + "Nouveau : 1\n[2] link « n° 57 — L'export PDF plante » (nouveau, ouvert ce matin)\n", 1),
    "no": (HEAD + "Nouveaux : 0\nAucun nouveau bug. 12 bugs fermés cette semaine.\n", 0),
    "unknown": ("Fenêtre « Problème de chargement — Mozilla Firefox » :\nLa connexion a échoué.\n", None),
}
MAIL, FOLDER, LOCK, LAST = {"send_email"}, {"create_folder"}, {"lock_screen"}, {"open_path"}
SAID = {  # said by the user -> the kinds of lines expected
    "both": (
        "quand je dis regarde les bugs, ouvre la page bugs.example.org, si elle affiche un nouveau bug envoie "  # noqa: E501
        "un mail à gerard@example.org avec son titre, sinon verrouille l'écran, et dans tous les cas ouvre le "  # noqa: E501
        "dossier Téléchargements à la fin",
        "step if step else step end step",
    ),
    "one": (
        "crée une macro bonjour : ouvre Thunderbird, puis si j'ai un mail non lu de Gérard, lis-le-moi et "
        "crée un dossier Gérard dans Documents. Fin de la condition. Ensuite ouvre Firefox",
        "step if step step end step",
    ),
    "none": (
        "quand je dis au travail, ouvre VSCodium, ouvre Firefox puis ouvre le dossier Documents",
        "step step step",
    ),
}


class CannedHub(ToolHub):
    page = ""

    async def call(self, name, arguments, **_):
        if name in ("open_url", "read_window", "web_search"):
            return ToolResult(self.page)
        return ToolResult(
            {"send_email": "Message envoyé.", "lock_screen": "Écran verrouillé."}.get(name, "Fait.")
        )


async def one(hub: ToolHub, config: Config, model: str, kind: str, case: str, run: int) -> dict:
    mine = copy.copy(hub)  # its own page; the servers shared
    config = copy.deepcopy(config)
    config.llm.models = [model]
    with tempfile.TemporaryDirectory() as folder:
        book = MacroBook(Path(folder) / "macros.toml")
        policy = Policy(PermissionsConfig(models={model: {"risky": "allow"}}))

        async def yes(action, tool):
            return "yes"

        agent = Agent(create_llm(config), mine, policy=policy, confirm=yes, macros=book, plan_max_turns=25)
        agent.list_windows = lambda: []
        if kind == "run":
            mine.page = PAGES[case][0]
            book.put(Macro("regarde les bugs", MACRO))
            result = await agent.run("regarde les bugs")
            called = {a.tool for a in result.actions if a.ok}
            wanted = {1: MAIL | FOLDER, 0: LOCK, None: set()}[PAGES[case][1]] | LAST
            good = called & (MAIL | FOLDER | LOCK | LAST) == wanted
            seen = [a.tool for a in result.actions] + [f"{s['status']}/{s['note'][:40]}" for s in result.plan]
        else:
            said, lines = SAID[case]
            result = await agent.run(said)
            saved = [m.steps for m in book.macros()]
            seen = saved[0] if saved else [a.result[:150] for a in result.actions]
            good = bool(saved) and " ".join(cond.kind(s)[0] for s in saved[0]) == lines
    cost = sum(u.get("cost") or 0 for u in result.usage)
    return {
        "model": model, "kind": kind, "case": case, "run": run, "good": None if result.error else good,
        "seen": seen, "answer": result.answer, "error": result.error, "turns": result.turns,
        "duration_s": round(result.duration_s, 1), "cost": cost,
    }  # fmt: skip


def show(row: dict) -> None:
    """Printed and kept as soon as known: a slow model loses nothing."""
    with RESULTS.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"time": time.strftime("%F %T"), **row}, ensure_ascii=False) + "\n")
    mark = {True: "✓", False: "✗", None: "?"}[row["good"]]
    model = row["model"].split("/")[-1]
    print(f"{mark} {model} {row['kind']}/{row['case']} {row['duration_s']} s, {row['turns']} tours", end=" ")
    print(f"{row['cost']:.4f} $", row["error"][:100], flush=True)
    if row["good"] is False:
        print("     ", row["seen"], "->", row["answer"][:200], flush=True)


async def series(hub: ToolHub, config: Config, model: str, runs: int, deadline: float) -> None:
    free = model.endswith(":free")
    gate = asyncio.Semaphore(3 if free else 8)

    async def guarded(*what) -> None:
        async with gate:
            try:
                async with asyncio.timeout_at(deadline):
                    show(await one(hub, config, model, *what))
            except TimeoutError:
                print("? (temps dépassé)", model.split("/")[-1], *what, flush=True)

    todo = [("run", case) for case in PAGES] + [("save", case) for case in SAID]
    await asyncio.gather(*(guarded(*t, run) for run in range(1 if free else runs) for t in todo))


async def main() -> None:
    config = load_config()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--models", nargs="+", default=config.llm.models)
    parser.add_argument("--runs", type=int, default=2, help="paid models; the free ones once")
    parser.add_argument("--seconds", type=float, default=80, help="given up after that")
    args = parser.parse_args()
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    async with CannedHub(server_specs(Config().mcp)) as hub:
        deadline = asyncio.get_running_loop().time() + args.seconds
        await asyncio.gather(*(series(hub, config, m, args.runs, deadline) for m in args.models))


if __name__ == "__main__":
    asyncio.run(main())

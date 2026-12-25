"""Step 3.8 — do the models still pick the right tool among the agent's real tools?

Like spikes/bench_llm.py (3.0), but with what the agent really sends: the tools declared by
the built-in MCP servers and the in-app ``assistant`` and ``tasks`` servers (39 tools, schemas frozen in
spikes/llm_tools/tools_mcp.json by ``--snapshot``), the agent's system prompt (fixed date,
standard folders only) and, for follow-up requests, the recent exchanges written as the
agent's conversation tracking writes them. Tools are offered as to a model with a profile
(risky tools confirmed): every tool. They are never executed: only the first reply is scored.

Commands: spikes/llm_tools/commands_mcp.json (the 3.0 commands on the real tools, requests
taken from real use with names and places changed, follow-ups with their context). Scores:
right tool on the first call; right tool and arguments; no tool when none is needed.

``--desktop`` (step 3.14): every request goes with the window in front, as the agent sends it
— the command's own (``window``: program and title) or DEFAULT_WINDOW, which the request must
not be drawn to; the commands having a ``window`` (group « fen ») are only run then. Results
kept apart from those without it.

``--reasoning off`` (17 December 2026): the models' hidden reasoning turned off (OpenRouter's
``reasoning: {enabled: false}``), as translated dictation does: does the tool choice suffer?
``--reasoning on``: the same request as without the option (the models' default: the Nemotron
models reason), measured the same day; both kept apart from the older results.

Results are appended to spikes/results/llm_mcp.jsonl and reused (an interrupted run resumes).
Free models (":free") only, plus the paid models of REFERENCE (a few cents per run).

Usage:
    uv run python spikes/bench_mcp.py --snapshot            # refresh tools_mcp.json (no request)
    uv run python spikes/bench_mcp.py --models nvidia/nemotron-3.5-lightning:free
    uv run python spikes/bench_mcp.py                       # every free model with tools
    uv run python spikes/bench_mcp.py --report [--details] [--by-group]
    uv run python spikes/bench_mcp.py --desktop --models … # with the window in front
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_llm import API, api_key, free_tool_models

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "spikes" / "llm_tools"
TOOLS = DATA / "tools_mcp.json"
COMMANDS = DATA / "commands_mcp.json"
RESULTS = ROOT / "spikes" / "results" / "llm_mcp.jsonl"

REFERENCE = {"anthropic/claude-haiku-5.5"}  # paid, accepted as a reference
NOW = datetime(2026, 12, 8, 10, 0)  # a Tuesday
FOLDERS = ["Bureau", "Documents", "Téléchargements", "Images", "Musique", "Vidéos"]
# The window in front given with the commands that have none: an ordinary page, not a cue.
DEFAULT_WINDOW = {
    "app_id": "org.mozilla.firefox",
    "title": "Wikipédia, l'encyclopédie libre — Mozilla Firefox",
}
MIN_INTERVAL_S = 3.2  # free models: 20 requests per minute
GIVE_UP_AFTER = 6  # consecutive errors: the model is skipped (saturated provider)


# --- what the agent sends -------------------------------------------------------------


def current_tools() -> list[dict]:
    """The tools as the servers declare them now. No tool is called."""
    import asyncio
    import tempfile

    from orapheo.agent import tasks
    from orapheo.agent.settings_tools import build_server
    from orapheo.agent.tools import ServerSpec, ToolHub, server_specs
    from orapheo.config import Config

    class Controls:  # the running service, for the in-app settings server
        def __init__(self, config):
            self.config = config

        def set_punctuation(self, mode): ...
        def set_speech(self, enabled):
            return ""

        def set_voice(self, voice):
            return ""

        def settings_changed(self): ...

    async def tools() -> list[dict]:
        config = Config()
        specs = server_specs(config.mcp)
        specs.append(ServerSpec("assistant", "", instance=build_server(Controls(config))))
        with tempfile.TemporaryDirectory() as folder:  # never the user's own tasks
            scheduler = tasks.Scheduler(announce=lambda *a: None, path=Path(folder) / "tasks.json")
            specs.append(ServerSpec(tasks.SERVER, "", instance=tasks.build_server(scheduler)))
            return await listed(specs)

    async def listed(specs) -> list[dict]:
        async with ToolHub(specs) as hub:
            return [{"server": t.server, "risky": t.risky, **t.as_openai()} for t in hub.tools]

    return asyncio.run(tools())


def snapshot() -> None:
    """Freeze the tools as the servers declare them."""
    found = current_tools()
    TOOLS.write_text(json.dumps(found, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(found)} outils enregistrés dans {TOOLS.relative_to(ROOT)}")


def load_tools() -> list[dict]:
    return json.loads(TOOLS.read_text(encoding="utf-8"))


def system_prompt(tools: list[dict]) -> str:
    from orapheo.agent import agent
    from orapheo.help import commands_for_model
    from orapheo.i18n import get_rules

    agent.standard_folders = lambda home=None: FOLDERS  # nothing personal is sent
    names = {t["function"]["name"] for t in tools}
    return agent.system_prompt(
        NOW,
        screen="read_window" in names,
        tasks="schedule_tool" in names,
        selection="get_selection" in names,
        commands=commands_for_model(get_rules("fr")),
    )


def front_window(command: dict) -> str:
    """The window in front, as the agent describes it (desktop/context.py)."""
    from orapheo.desktop.context import describe_front
    from orapheo.desktop.wayland import ACTIVATED, Window

    window = command.get("window") or DEFAULT_WINDOW
    return describe_front(Window("w", window["title"], window["app_id"], {ACTIVATED}), ["keepassxc"])


def user_message(command: dict, desktop: bool = False) -> str:
    """The request, after the recent exchanges and the window in front as the agent writes them."""
    from orapheo.agent.agent import user_content

    return user_content(command["text"], recent(command), front_window(command) if desktop else "")


def recent(command: dict) -> str:
    """The command's context: the recent exchanges, as the agent's conversation tracking writes them."""
    from orapheo.agent.agent import Action, AgentResult
    from orapheo.agent.conversation import Conversation

    context = command.get("context") or []
    if not context:
        return ""
    clock = [0.0]
    conversation = Conversation(size=5, clock=lambda: clock[0])
    for ex in context:
        result = AgentResult(ex["request"], answer=ex["answer"])
        result.actions = [Action(a["tool"], a["args"], a["result"], ok=True) for a in ex["actions"]]
        conversation.add(result)
        clock[0] += 40.0
    clock[0] += 20.0
    return conversation.describe(conversation.recent())


# --- scoring --------------------------------------------------------------------------


def _match_value(value, pattern: str) -> bool:
    if isinstance(value, list):
        value = " ".join(map(str, value))
    if pattern.startswith("!"):
        return pattern[1:].lower() not in str(value).lower()
    if pattern.startswith("date:"):
        low, high = pattern[5:].split("..")
        m = re.search(r"\d{4}-\d{2}-\d{2}", str(value))
        return bool(m) and low <= m.group() <= high
    if pattern.startswith("num:"):
        low, high = map(float, pattern[4:].split(".."))
        try:
            return low <= float(value) <= high
        except (TypeError, ValueError):
            return False
    text = str(value).lower()
    if pattern.startswith("="):
        return any(text == alt.lstrip("=") for alt in pattern[1:].lower().split("|"))
    return any(alt in text for alt in pattern.lower().split("|"))


def _match_args(args: dict, expected: dict) -> bool:
    for names, patterns in expected.items():
        values = [args[n] for n in names.split("|") if args.get(n) not in (None, "")]
        if patterns == "absent":
            if values:
                return False
            continue
        for pattern in patterns if isinstance(patterns, list) else [patterns]:
            if not any(_match_value(v, pattern) for v in values):
                return False
    return True


def score(result: dict, command: dict) -> tuple[bool, bool]:
    """(right tool, right tool and arguments) among the tool calls of the first reply."""
    if result.get("error"):
        return False, False
    calls = result.get("tool_calls") or []
    tool_ok = full_ok = False
    for exp in command["expect"]:
        if exp["tool"] is None:
            if not calls:
                return True, True
            continue
        for call in calls:  # calls of one reply are all made: any of them may be the right one
            if call["name"] == exp["tool"]:
                tool_ok = True
                full_ok |= isinstance(call["args"], dict) and _match_args(call["args"], exp["args"])
    return tool_ok, full_ok


def kind(result: dict, command: dict) -> str:
    """How a reply went: ok, args (right tool, wrong arguments), tool (another tool),
    silent (no tool where one was needed), extra (a tool where none was needed), error."""
    if result.get("error"):
        return "error"
    tool_ok, full_ok = score(result, command)
    if full_ok:
        return "ok"
    if tool_ok:
        return "args"
    if not result.get("tool_calls"):
        return "silent"
    if any(e["tool"] is None for e in command["expect"]) and len(command["expect"]) == 1:
        return "extra"
    return "tool"


# --- requests -------------------------------------------------------------------------


def ask(
    client: httpx.Client, model: str, messages: list[dict], tools: list[dict], reasoning: str = "default"
) -> dict:
    """The agent's request (agent/llm.py): temperature 0, tools, tool_choice auto."""
    from orapheo.agent.agent import clean_arguments

    schemas = {t["function"]["name"]: t["function"]["parameters"] for t in tools}
    body = {
        "model": model,
        "messages": messages,
        "temperature": 0,
        "tools": [{"type": t["type"], "function": t["function"]} for t in tools],
        "tool_choice": "auto",
    }
    if reasoning == "off":
        body["reasoning"] = {"enabled": False}
    for attempt in range(4):
        t = time.perf_counter()
        try:
            resp = client.post(f"{API}/chat/completions", json=body)
        except httpx.HTTPError as exc:
            return {"error": f"network: {type(exc).__name__} {exc}"[:300]}
        latency = time.perf_counter() - t
        if resp.status_code == 429 and attempt < 3:
            time.sleep(10 * (attempt + 1))
            continue
        try:
            data = resp.json()
        except ValueError:
            return {"error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
        if resp.status_code != 200 or "error" in data or not data.get("choices"):
            err = data.get("error", {})
            msg = err.get("message", err) if isinstance(err, dict) else err
            return {"error": f"HTTP {resp.status_code}: {msg}"[:300]}
        msg = data["choices"][0].get("message") or {}
        calls = []
        for call in msg.get("tool_calls") or []:
            fn = call.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = fn.get("arguments")  # invalid JSON: kept as text, scored as wrong
            if isinstance(args, dict) and fn.get("name") in schemas:  # as the agent does
                args = clean_arguments(args, schemas[fn["name"]])
            calls.append({"name": fn.get("name"), "args": args})
        usage = data.get("usage") or {}
        return {
            "latency_s": round(latency, 2),
            "tool_calls": calls,
            "content": (msg.get("content") or "")[:400],
            "provider": data.get("provider"),
            "tokens": usage.get("total_tokens"),
            "reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
            "cost": usage.get("cost"),
        }
    return {"error": "HTTP 429: rate limited"}


def load_results(n_tools: int, desktop: bool = False, reasoning: str = "default") -> list[dict]:
    """The results obtained with this many tools (before the tasks server: 33, unmarked), with
    the window in front or without it."""
    if not RESULTS.exists():
        return []
    rows = [json.loads(line) for line in RESULTS.read_text(encoding="utf-8").splitlines() if line]
    return [
        r
        for r in rows
        if r.get("tools", 33) == n_tools
        and r.get("desktop", False) == desktop
        and r.get("reasoning", "default") == reasoning
    ]


def run(
    models: list[str],
    commands: list[dict],
    tools: list[dict],
    runs: int,
    desktop: bool = False,
    reasoning: str = "default",
) -> None:
    done = {
        (r["model"], r["id"], r["run"])
        for r in load_results(len(tools), desktop, reasoning)
        if not r.get("error")
    }
    prompt = system_prompt(tools)
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    headers = {"Authorization": f"Bearer {api_key()}", "X-Title": "AIVoiceControl spike"}
    last = 0.0
    with httpx.Client(timeout=90, headers=headers) as client, RESULTS.open("a", encoding="utf-8") as out:
        for model in models:
            if not (model.endswith(":free") or model in REFERENCE):
                sys.exit(f"{model} n'est ni gratuit ni dans REFERENCE : refusé.")
            errors_in_row = 0
            for run_no in range(runs):
                for cmd in commands:
                    if (model, cmd["id"], run_no) in done:
                        continue
                    if model.endswith(":free"):
                        time.sleep(max(0.0, last + MIN_INTERVAL_S - time.monotonic()))
                    last = time.monotonic()
                    messages = [
                        {"role": "system", "content": prompt},
                        {"role": "user", "content": user_message(cmd, desktop)},
                    ]
                    result = ask(client, model, messages, tools, reasoning)
                    record = {"model": model, "id": cmd["id"], "run": run_no, "tools": len(tools), **result}
                    if desktop:
                        record["desktop"] = True
                    if reasoning != "default":
                        record["reasoning"] = reasoning
                    out.write(json.dumps(record, ensure_ascii=False) + "\n")
                    out.flush()
                    k = kind(result, cmd)
                    mark = {"ok": "✓", "args": "~"}.get(k, "✗")
                    shown = result.get("error") or result.get("tool_calls") or result.get("content")
                    print(f"{mark} {model:<46} {cmd['id']:<24} {result.get('latency_s', '-')}s {shown}"[:230])
                    error = str(result.get("error", "")).lower()
                    if "quota" in error or "per-day" in error:
                        print("Quota atteint : relancer plus tard (les résultats sont conservés).")
                        return
                    errors_in_row = errors_in_row + 1 if k == "error" else 0
                    if errors_in_row >= GIVE_UP_AFTER:
                        print(f"{model} : {GIVE_UP_AFTER} erreurs de suite, modèle abandonné.")
                        break
                else:
                    continue
                break


# --- report ---------------------------------------------------------------------------


def group(command_id: str) -> str:
    return command_id.split("-")[0]


def report(
    commands: list[dict],
    n_tools: int,
    details: bool,
    by_group: bool,
    desktop: bool = False,
    reasoning: str = "default",
) -> None:
    by_id = {c["id"]: c for c in commands}
    rows: dict[str, list[dict]] = {}
    # the latest result of each (model, command, run) wins
    for r in load_results(n_tools, desktop, reasoning):
        if r["id"] in by_id:
            rows.setdefault(r["model"], []).append(r)
    table = []
    for model, results in rows.items():
        latest = list({(r["id"], r["run"]): r for r in results}.values())
        kinds = [kind(r, by_id[r["id"]]) for r in latest]
        answered = [k for k in kinds if k != "error"]
        n = len(latest)
        lat = [r["latency_s"] for r in latest if "latency_s" in r]
        cost = sum(r.get("cost") or 0 for r in latest)
        thought = [r["reasoning_tokens"] for r in latest if r.get("reasoning_tokens") is not None]
        tool_ok = sum(k in ("ok", "args") for k in kinds)
        table.append({
            "model": model, "n": n, "errors": n - len(answered),
            "full": kinds.count("ok") / max(1, len(answered)),
            "tool": tool_ok / max(1, len(answered)),
            "silent": kinds.count("silent"), "extra": kinds.count("extra"),
            "median": statistics.median(lat) if lat else float("nan"),
            "p90": statistics.quantiles(lat, n=10)[-1] if len(lat) > 1 else float("nan"),
            "cost": cost, "latest": latest, "kinds": kinds,
            "thought": statistics.median(thought) if thought else float("nan"),
        })  # fmt: skip
    print(
        f"{'modèle':<48} {'n':>3} {'err':>4} {'outil':>6} {'+args':>6} {'muet':>5} {'trop':>5}"
        f" {'médiane':>8} {'p90':>6} {'réfl.':>6} {'coût':>7}"
    )
    for row in sorted(table, key=lambda r: (r["full"], r["tool"]), reverse=True):
        print(
            f"{row['model']:<48} {row['n']:>3} {row['errors']:>4} {row['tool']:>6.0%} {row['full']:>6.0%}"
            f" {row['silent']:>5} {row['extra']:>5} {row['median']:>7.1f}s {row['p90']:>5.1f}s"
            f" {row['thought']:>6.0f}"
            f" {f'${row["cost"]:.3f}' if row['cost'] else '':>7}"
        )
        if by_group:
            groups: dict[str, list[str]] = {}
            for r, k in zip(row["latest"], row["kinds"], strict=True):
                groups.setdefault(group(r["id"]), []).append(k)
            print("     " + "  ".join(f"{g} {ks.count('ok')}/{len(ks)}" for g, ks in sorted(groups.items())))
        if details:
            for r, k in zip(row["latest"], row["kinds"], strict=True):
                if k != "ok":
                    shown = r.get("error") or r.get("tool_calls") or repr(r.get("content"))
                    print(f"     {k:<6} {r['id']:<24} {shown}"[:240])


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--snapshot", action="store_true", help="refresh tools_mcp.json from the servers")
    parser.add_argument("--models", nargs="+", help="model ids (default: every free model with tools)")
    parser.add_argument("--only", nargs="+", help="command ids, or groups (app, ctx, sans…)")
    parser.add_argument("--tools", type=int, help="report the results obtained with this many tools")
    parser.add_argument("--runs", type=int, default=1, help="repetitions per command")
    parser.add_argument("--report", action="store_true", help="only print the scores")
    parser.add_argument("--details", action="store_true", help="list the failures of each model")
    parser.add_argument("--by-group", action="store_true", help="scores per group of commands")
    parser.add_argument("--show-prompt", action="store_true", help="print what is sent for --only")
    parser.add_argument("--desktop", action="store_true", help="each request with the window in front")
    parser.add_argument(
        "--reasoning", choices=["default", "on", "off"], default="default", help="hidden reasoning"
    )
    args = parser.parse_args()

    if args.snapshot:
        snapshot()
        return
    commands = json.loads(COMMANDS.read_text(encoding="utf-8"))
    if not args.desktop:  # these need the window in front
        commands = [c for c in commands if "window" not in c]
    tools = load_tools()
    if args.report and args.tools:
        report(commands, args.tools, args.details, args.by_group, args.desktop, args.reasoning)
        return
    if args.only:
        commands = [c for c in commands if c["id"] in args.only or group(c["id"]) in args.only]
    if args.show_prompt:
        print(system_prompt(tools), "\n---")
        for c in commands:
            print(user_message(c, args.desktop), "\n---")
        return
    if not args.report:
        with httpx.Client(timeout=30) as client:
            models = args.models or free_tool_models(client)
        print(f"{len(models)} modèles × {len(commands)} commandes × {args.runs}, {len(tools)} outils\n")
        run(models, commands, tools, args.runs, args.desktop, args.reasoning)
        print()
    report(commands, len(tools), args.details, args.by_group, args.desktop, args.reasoning)


if __name__ == "__main__":
    main()

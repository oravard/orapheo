"""Spike 3.0 — which free OpenRouter model picks the right tool for French voice commands?

Sends each command of spikes/llm_tools/commands.json, with the tools of
spikes/llm_tools/tools.json, to free OpenRouter models, and scores the first tool call
(right tool; right tool and arguments) and the latency. Tools are not executed.

Results are appended to spikes/results/llm_tools.jsonl and reused: an interrupted run
(rate limit, daily quota) resumes where it stopped. Only free models (":free") are
accepted, so the run never spends credits.

Usage:
    uv run python spikes/bench_llm.py                 # every free model supporting tools
    uv run python spikes/bench_llm.py --models google/gemma-4-31b-it:free --runs 2
    uv run python spikes/bench_llm.py --report        # scores only, no request
    uv run python spikes/bench_llm.py --report --details

API key: OPENROUTER_API_KEY, else the .openrouter-api-key file at the project root.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "spikes" / "llm_tools"
RESULTS = ROOT / "spikes" / "results" / "llm_tools.jsonl"
API = "https://openrouter.ai/api/v1"

# Fixed date and a neutral home directory: reproducible, and nothing personal is sent.
SYSTEM_PROMPT = """Tu es l'assistant vocal d'un ordinateur sous Linux (Fedora, bureau COSMIC).
Les demandes de l'utilisateur sont dictées en français puis transcrites automatiquement : \
elles peuvent contenir des erreurs de transcription.
Utilise les outils pour agir. Si la demande ne nécessite aucun outil, réponds brièvement, sans outil.
Date du jour : jeudi 3 décembre 2026.
Dossier personnel : /home/utilisateur (sous-dossiers : Documents, Téléchargements, Images, Bureau, \
Musique, Vidéos, projets).
Projets de développement : /home/utilisateur/projets."""


def api_key() -> str:
    if key := os.environ.get("OPENROUTER_API_KEY"):
        return key.strip()
    return (ROOT / ".openrouter-api-key").read_text(encoding="utf-8").strip()


def free_tool_models(client: httpx.Client) -> list[str]:
    models = client.get(f"{API}/models").raise_for_status().json()["data"]
    return sorted(
        m["id"] for m in models
        if m["id"].endswith(":free") and "tools" in (m.get("supported_parameters") or [])
    )  # fmt: skip


# --- scoring --------------------------------------------------------------------------


def _match_value(value, pattern: str) -> bool:
    if isinstance(value, list):
        value = " ".join(map(str, value))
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
        return text == pattern[1:]
    return any(alt in text for alt in pattern.lower().split("|"))


def _match_args(args: dict, expected: dict) -> bool:
    for names, pattern in expected.items():
        values = [args[n] for n in names.split("|") if args.get(n) not in (None, "")]
        if not any(_match_value(v, pattern) for v in values):
            return False
    return True


def score(result: dict, command: dict) -> tuple[bool, bool]:
    """(right tool, right tool and arguments) for the first tool call of the answer."""
    if result.get("error"):
        return False, False
    calls = result.get("tool_calls") or []
    first = calls[0] if calls else None
    tool_ok = full_ok = False
    for exp in command["expect"]:
        if exp["tool"] is None:
            if first is None:
                return True, True
            continue
        if first and first["name"] == exp["tool"]:
            tool_ok = True
            full_ok |= isinstance(first["args"], dict) and _match_args(first["args"], exp["args"])
    return tool_ok, full_ok


# --- requests -------------------------------------------------------------------------


def ask(client: httpx.Client, model: str, text: str, tools: list[dict]) -> dict:
    body = {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": text}],
        "tools": [{"type": "function", "function": t} for t in tools],
        "tool_choice": "auto",
        "temperature": 0,
    }
    for attempt in range(4):
        t = time.perf_counter()
        try:
            resp = client.post(f"{API}/chat/completions", json=body)
        except httpx.HTTPError as exc:
            return {"error": f"network: {exc}"}
        latency = time.perf_counter() - t
        if resp.status_code == 429 and attempt < 3:
            time.sleep(10 * (attempt + 1))
            continue
        try:
            data = resp.json()
        except ValueError:
            return {"error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
        if resp.status_code != 200 or "error" in data:
            err = data.get("error", {})
            return {"error": f"HTTP {resp.status_code}: {err.get('message', err)}"[:300]}
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        calls = []
        for call in msg.get("tool_calls") or []:
            fn = call.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = fn.get("arguments")  # invalid JSON: kept as text, scored as wrong
            calls.append({"name": fn.get("name"), "args": args})
        return {
            "latency_s": round(latency, 2),
            "tool_calls": calls,
            "content": (msg.get("content") or "")[:300],
            "provider": data.get("provider"),
            "tokens": (data.get("usage") or {}).get("total_tokens"),
        }
    return {"error": "HTTP 429: rate limited"}


def load_results() -> list[dict]:
    if not RESULTS.exists():
        return []
    return [json.loads(line) for line in RESULTS.read_text(encoding="utf-8").splitlines() if line]


def run(models: list[str], commands: list[dict], tools: list[dict], runs: int) -> None:
    done = {(r["model"], r["id"], r["run"]) for r in load_results() if not r.get("error")}
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    headers = {"Authorization": f"Bearer {api_key()}", "X-Title": "AIVoiceControl spike"}
    with httpx.Client(timeout=90, headers=headers) as client, RESULTS.open("a", encoding="utf-8") as out:
        for model in models:
            if not (model.endswith(":free") or model == "openrouter/free"):
                sys.exit(f"{model} n'est pas un modèle gratuit : refusé.")
            for run_no in range(runs):
                for cmd in commands:
                    if (model, cmd["id"], run_no) in done:
                        continue
                    result = ask(client, model, cmd["text"], tools)
                    tool_ok, full_ok = score(result, cmd)
                    record = {"model": model, "id": cmd["id"], "run": run_no, **result}
                    out.write(json.dumps(record, ensure_ascii=False) + "\n")
                    out.flush()
                    mark = "✓" if full_ok else ("~" if tool_ok else "✗")
                    shown = result.get("error") or result.get("tool_calls") or result.get("content")
                    print(f"{mark} {model:<50} {cmd['id']:<24} {result.get('latency_s', '-')}s {shown}"[:220])
                    if "quota" in str(result.get("error", "")).lower():
                        print("Quota atteint : relancer plus tard (les résultats sont conservés).")
                        return


# --- report ---------------------------------------------------------------------------


def report(commands: list[dict], details: bool) -> None:
    by_id = {c["id"]: c for c in commands}
    rows: dict[str, list[dict]] = {}
    for r in load_results():  # the latest result of each (model, command, run) wins
        if r["id"] in by_id:
            rows.setdefault(r["model"], []).append(r)
    table = []
    for model, results in rows.items():
        latest = {(r["id"], r["run"]): r for r in results}.values()
        scores = [score(r, by_id[r["id"]]) for r in latest]
        lat = [r["latency_s"] for r in latest if "latency_s" in r]
        errors = sum(1 for r in latest if r.get("error"))
        n = len(scores)
        table.append((
            sum(f for _, f in scores) / n, sum(t for t, _ in scores) / n, model, n, errors,
            statistics.median(lat) if lat else float("nan"),
            statistics.quantiles(lat, n=10)[-1] if len(lat) > 1 else float("nan"),
            [(r["id"], r) for r in latest if not score(r, by_id[r["id"]])[1]],
        ))  # fmt: skip
    print(f"{'modèle':<52} {'n':>3} {'outil':>6} {'+args':>6} {'err':>4} {'médiane':>8} {'p90':>6}")
    for full, tool, model, n, errors, med, p90, failures in sorted(table, reverse=True):
        print(f"{model:<52} {n:>3} {tool:>6.0%} {full:>6.0%} {errors:>4} {med:>7.1f}s {p90:>5.1f}s")
        if details:
            for cid, r in failures:
                shown = r.get("error") or r.get("tool_calls") or repr(r.get("content"))
                print(f"     ✗ {cid:<24} {shown}"[:200])


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--models", nargs="+", help="model ids (default: every free model with tools)")
    parser.add_argument("--only", nargs="+", help="command ids")
    parser.add_argument("--runs", type=int, default=1, help="repetitions per command")
    parser.add_argument("--report", action="store_true", help="only print the scores")
    parser.add_argument("--details", action="store_true", help="list the failures of each model")
    args = parser.parse_args()

    commands = json.loads((DATA / "commands.json").read_text(encoding="utf-8"))
    tools = json.loads((DATA / "tools.json").read_text(encoding="utf-8"))
    if args.only:
        commands = [c for c in commands if c["id"] in args.only]
    if not args.report:
        with httpx.Client(timeout=30) as client:
            models = args.models or free_tool_models(client)
        print(f"{len(models)} modèles × {len(commands)} commandes × {args.runs}\n")
        run(models, commands, tools, args.runs)
        print()
    report(commands, args.details)


if __name__ == "__main__":
    main()

"""Probe: hand a piece of work to the user's own Claude Code and follow it.

    python spikes/probe_claude_code.py <folder> "<work>" [--mode manual] [--model sonnet]
        [--deny TOOL] [--resume ID]

Starts the installed ``claude`` in print mode, JSON lines both ways, and prints with their time
the events an assistant would use: session, tools called, permissions asked, questions, result.
Permissions are granted (or refused with --deny), the first choice answers each question.
"""

import argparse
import json
import os
import subprocess
import sys
import time


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("folder")
    parser.add_argument("work")
    parser.add_argument("--mode", default="manual")
    parser.add_argument("--model", default="sonnet")
    parser.add_argument("--deny", default="")
    parser.add_argument("--resume", default="")
    parser.add_argument("--raw", action="store_true")
    args = parser.parse_args()
    command = ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json"]
    command += ["--verbose", "--permission-prompt-tool", "stdio"]
    command += ["--permission-mode", args.mode, "--model", args.model]
    if args.resume:
        command += ["--resume", args.resume]
    # started from a Claude Code session, the child must not take itself for a part of it
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "AI_AGENT"))}
    start = time.monotonic()
    process = subprocess.Popen(
        command,
        cwd=args.folder,
        env=env,
        text=True,
        bufsize=1,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )

    def send(message: dict) -> None:
        process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        process.stdin.flush()

    def show(kind: str, text: object) -> None:
        print(f"{time.monotonic() - start:6.1f} s  {kind:<10} {str(text)[:600]}", flush=True)

    send({"type": "control_request", "request_id": "init", "request": {"subtype": "initialize"}})
    send({"type": "user", "message": {"role": "user", "content": args.work}})
    for line in process.stdout:
        event = json.loads(line)
        if args.raw:
            print(line[:1500], file=sys.stderr)
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            keys = ("session_id", "model", "permissionMode", "apiKeySource")
            show("session", {k: event.get(k) for k in keys})
        elif kind == "assistant":
            for block in event["message"]["content"]:
                if block["type"] == "text":
                    show("says", block["text"])
                elif block["type"] == "tool_use":
                    show("tool", f"{block['name']} {json.dumps(block['input'], ensure_ascii=False)}")
        elif kind == "control_request":
            request = event["request"]
            show("ASKS", json.dumps(request, ensure_ascii=False))
            answer = {"behavior": "allow", "updatedInput": request.get("input", {})}
            if request.get("tool_name") == "AskUserQuestion":
                questions = request["input"]["questions"]
                chosen = {q["question"]: q["options"][0]["label"] for q in questions}
                answer["updatedInput"] = {**request["input"], "answers": chosen}
            elif args.deny and request.get("tool_name") == args.deny:
                answer = {"behavior": "deny", "message": "The user refused."}
            send(
                {
                    "type": "control_response",
                    "response": {"subtype": "success", "request_id": event["request_id"], "response": answer},
                }
            )
        elif kind == "result":
            keys = ("subtype", "is_error", "duration_ms", "num_turns", "total_cost_usd")
            show("RESULT", {k: event.get(k) for k in keys})
            show("result", event.get("result"))
            process.stdin.close()
    return process.wait()


if __name__ == "__main__":
    raise SystemExit(main())

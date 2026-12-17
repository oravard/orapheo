"""The assistant's VS Code / VSCodium extension (extensions/vscode), checked in a real editor.

    uv run python scripts/check_vscode.py               # VSCodium (codium), else VS Code (code)
    uv run python scripts/check_vscode.py --editor code
    uv run python scripts/check_vscode.py --screenshot  # also a picture of the diff view
    uv run python scripts/check_vscode.py --package     # then the .vsix shipped with the assistant

Builds the extension (npm), starts the editor off screen (Xvfb: nothing shows on the desktop)
with a profile and an extensions folder of its own, a test folder and a token of its own, then
calls every tool the way the assistant does (its MCP client, Streamable HTTP) and checks the
answers. The user's own editor, settings and files are not touched.

To run now and then, and when VS Code's release notes announce an API change (« Extension
authoring »): the editor's API is stable, the protocol is the MCP SDK frozen in the extension.
Exit status 0 when every check passes.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXTENSION = ROOT / "extensions" / "vscode"
START_TIMEOUT_S = 60
LISTED: dict = {}  # what the extension listed: kept by --package (offered before ever joined)

SOURCE = 'def add(a, b):\n    return a + b\n\n\ndef greet(name):\n    print("Bonjour " + name)\n'


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def build() -> None:
    if not (EXTENSION / "node_modules").exists():
        subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=EXTENSION, check=True)
    subprocess.run(["npm", "run", "--silent", "check"], cwd=EXTENSION, check=True)
    subprocess.run(["npm", "run", "--silent", "build"], cwd=EXTENSION, check=True, stdout=subprocess.DEVNULL)


def start(editor: str, folder: Path, port: int, token_file: Path) -> subprocess.Popen:
    env = {k: v for k, v in os.environ.items() if k != "WAYLAND_DISPLAY"}
    env.update(AIVC_VSCODE_TOKEN_FILE=str(token_file), AIVC_VSCODE_PORT=str(port))
    command = [
        "xvfb-run", "-a", "-s", "-screen 0 1600x1000x24",
        editor, "--ozone-platform=x11", "--disable-gpu", "--wait",
        f"--user-data-dir={folder / 'profile'}", f"--extensions-dir={folder / 'extensions'}",
        f"--extensionDevelopmentPath={EXTENSION}", "--disable-workspace-trust",
        "--skip-welcome", "--skip-release-notes",
        str(folder / "ws"), str(folder / "ws" / "src" / "calc.py"),
    ]  # fmt: skip
    return subprocess.Popen(
        command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True
    )


def wait_listening(port: int, process: subprocess.Popen) -> None:
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        if process.poll() is not None:
            sys.exit("l'éditeur s'est arrêté avant d'ouvrir l'extension")
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.3)
    sys.exit(f"l'extension n'écoute pas sur le port {port} après {START_TIMEOUT_S} s")


def screenshot(process: subprocess.Popen, path: Path) -> None:
    """The Xvfb screen of the editor (xvfb-run picks a free display: found in its children)."""
    display = None
    for line in subprocess.run(
        ["ps", "-o", "args=", "--ppid", str(process.pid)], capture_output=True, text=True
    ).stdout.splitlines():
        parts = line.split()
        if parts and parts[0].endswith("Xvfb"):
            display = next((p for p in parts if p.startswith(":")), None)
    if display and shutil.which("import"):
        subprocess.run(["import", "-display", display, "-window", "root", str(path)], check=False)
        print(f"capture : {path}")


async def check(port: int, token: str, folder: Path, shot) -> list[str]:
    import httpx
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    from aivoicecontrol.agent.remote import _as_record

    url = f"http://127.0.0.1:{port}/mcp"
    failures: list[str] = []

    def expect(what: str, ok: bool, detail: str = "") -> None:
        print(f"{'✓' if ok else '✗'} {what}")
        if not ok:
            failures.append(f"{what}: {detail[:400]}")

    def text(result) -> str:
        return "".join(getattr(c, "text", "") for c in result.content)

    async with httpx.AsyncClient() as plain:
        expect("refusé sans jeton", (await plain.post(url, json={})).status_code == 401)
        response = await plain.post(url, json={}, headers={"Authorization": "Bearer " + "x" * 43})
        expect("refusé avec un autre jeton", response.status_code == 401)
        response = await plain.post(
            url, json={}, headers={"Authorization": f"Bearer {token}", "Origin": "http://evil.example"}
        )
        expect("refusé depuis une page web", response.status_code == 403)
        response = await plain.post(
            url,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": f"Bearer {token}", "Mcp-Session-Id": "ancienne"},
        )
        expect(
            "session inconnue dite comme le SDK (l'assistant rejoint)",
            response.status_code == 404 and "Session not found" in response.text,
            response.text,
        )

    http = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
    async with http, Client(streamable_http_client(url, http_client=http)) as client:
        listed = (await client.list_tools()).tools
        names = {t.name for t in listed}
        LISTED.update(
            instructions=client.instructions or "",
            tools={t.name: _as_record(t) for t in listed},  # as the assistant keeps them
        )
        wanted = {
            "editor_state", "editor_read", "editor_propose_edit", "editor_apply_edit", "editor_discard_edit",
            "editor_diagnostics", "editor_open", "editor_save",
        }  # fmt: skip
        expect("outils annoncés", names == wanted, str(names ^ wanted))
        state = text(await client.call_tool("editor_state", {}))
        expect("état : fichier actif", "calc.py (python), 7 lignes" in state, state)
        read = text(await client.call_tool("editor_read", {"start_line": 5, "end_line": 6}))
        expect("lecture numérotée", '6│    print("Bonjour " + name)' in read, read)
        missing = await client.call_tool(
            "editor_propose_edit", {"edits": [{"old_text": "Hello", "new_text": "x"}]}
        )
        expect("texte introuvable refusé", missing.is_error and "introuvable" in text(missing), text(missing))
        twice = await client.call_tool(
            "editor_propose_edit", {"edits": [{"old_text": "def ", "new_text": "def  "}]}
        )
        expect("texte en double refusé", twice.is_error and "2 fois" in text(twice), text(twice))
        edits = [
            {
                "old_text": '    print("Bonjour " + name)',
                "new_text": '    """Salue quelqu\'un."""\n    print(f"Bonjour {name} !")',
            },
            {"old_text": "def add(a, b):", "new_text": "def add(a: int, b: int) -> int:"},
        ]  # fmt: skip
        proposed = text(await client.call_tool("editor_propose_edit", {"edits": edits}))
        expect("proposition montrée", proposed.startswith("Proposition n° 1 montrée"), proposed)
        state = text(await client.call_tool("editor_state", {}))
        expect(
            "diff devant, fichier nommé",
            "proposition n° 1" in state and "calc.py (python), 7 lignes" in state,
            state,
        )
        await asyncio.sleep(1)
        shot()
        expect("disque inchangé", '"Bonjour " + name' in (folder / "ws/src/calc.py").read_text())
        applied = text(await client.call_tool("editor_apply_edit", {"proposal": 1}))
        expect("proposition appliquée", "appliquée" in applied, applied)
        again = await client.call_tool("editor_apply_edit", {"proposal": 1})
        expect("pas appliquée deux fois", again.is_error, text(again))
        read = text(await client.call_tool("editor_read", {"file": "src/calc.py"}))
        expect(
            "tampon modifié, non enregistré",
            "def add(a: int, b: int) -> int:" in read and "Salue" in read and "non enregistrées" in read,
            read,
        )
        expect("disque toujours inchangé", "Salue" not in (folder / "ws/src/calc.py").read_text())
        proposed = text(
            await client.call_tool(
                "editor_propose_edit", {"edits": [{"old_text": "Salue", "new_text": "Accueille"}]}
            )
        )
        discarded = text(await client.call_tool("editor_discard_edit", {"proposal": 2}))
        expect("proposition abandonnée", "abandonnée" in discarded, proposed + discarded)
        edits = [
            {"old_text": "Salue quelqu'un.", "new_text": "Dit bonjour."},
            {"old_text": "return a + b", "new_text": "return b + a"},
        ]
        proposed = text(await client.call_tool("editor_propose_edit", {"edits": edits}))
        expect("modifications numérotées de haut en bas", "(1 : ligne 2 ; 2 : ligne 6)" in proposed, proposed)
        state = text(await client.call_tool("editor_state", {}))
        expect("proposition en attente", "n° 3 (~" in state or "n° 3 (" in state, state)
        unknown = await client.call_tool("editor_apply_edit", {"proposal": 3, "changes": [5]})
        expect("modification inconnue refusée", unknown.is_error and "1 à 2" in text(unknown), text(unknown))
        applied = text(await client.call_tool("editor_apply_edit", {"proposal": 3, "changes": [2]}))
        read = text(await client.call_tool("editor_read", {"file": "src/calc.py"}))
        expect(
            "une seule modification appliquée",
            "Dit bonjour" in read and "return a + b" in read and "Salue" not in read
            and "modification 2" in applied and "laissée(s) de côté : 1" in applied,
            applied + "\n" + read,
        )  # fmt: skip
        diagnostics = text(await client.call_tool("editor_diagnostics", {}))
        expect("diagnostics", "calc.py" in diagnostics, diagnostics)
        saved = text(await client.call_tool("editor_save", {}))
        on_disk = (folder / "ws/src/calc.py").read_text()
        expect("enregistré", "enregistré" in saved and "Dit bonjour" in on_disk, saved)
        (folder / "ws" / "notes.txt").write_text("une\ndeux\ntrois\n")
        opened = text(await client.call_tool("editor_open", {"file": "notes.txt", "line": 2}))
        state = text(await client.call_tool("editor_state", {}))
        expect(
            "fichier ouvert à la ligne",
            "notes.txt" in opened and "Curseur : ligne 2" in state,
            opened + state,
        )
        outside = await client.call_tool("editor_read", {"file": "/etc/hostname"})
        expect("fichier hors de la fenêtre refusé", outside.is_error, text(outside))
    return failures


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--editor", help="codium or code (default: the first one found)")
    parser.add_argument("--screenshot", action="store_true", help="save a picture of the diff view")
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument(
        "--package", action="store_true", help="once checked, build the .vsix shipped with the assistant"
    )
    args = parser.parse_args()
    editor = args.editor or next((e for e in ("codium", "code") if shutil.which(e)), None)
    if not editor or not shutil.which(editor):
        sys.exit("ni VSCodium (codium) ni VS Code (code) trouvé")
    if not shutil.which("xvfb-run"):
        sys.exit(
            "xvfb-run manque (paquet xorg-x11-server-Xvfb) : l'éditeur ne s'ouvre pas hors écran sans lui"
        )
    if not args.no_build:
        build()
    folder = Path(tempfile.mkdtemp(prefix="aivc-vscode-"))
    (folder / "ws" / "src").mkdir(parents=True)
    (folder / "ws" / "src" / "calc.py").write_text(SOURCE)
    token = secrets.token_urlsafe(32)
    token_file = folder / "vscode-token"
    token_file.write_text(token)
    port = free_port()
    version = subprocess.run([editor, "--version"], capture_output=True, text=True).stdout.split("\n")[0]
    print(f"{editor} {version}, port {port}")
    process = start(editor, folder, port, token_file)
    try:
        wait_listening(port, process)
        shot_path = ROOT / "extensions" / "vscode" / "dist" / "diff.png"
        failures = asyncio.run(
            check(
                port,
                token,
                folder,
                (lambda: screenshot(process, shot_path)) if args.screenshot else (lambda: None),
            )
        )
    finally:
        os.killpg(process.pid, 15)
        process.wait(timeout=10)
        shutil.rmtree(folder, ignore_errors=True)
    if failures:
        print("\n".join(["", "Échecs :", *failures]))
        sys.exit(1)
    print("\nTout est bon.")
    if args.package:
        package()


def package() -> None:
    """The .vsix next to src/aivoicecontrol/vscode_ext.py, where the installation takes it."""
    import json

    from aivoicecontrol import vscode_ext

    version = json.loads((EXTENSION / "package.json").read_text(encoding="utf-8"))["version"]
    if version != vscode_ext.VERSION:
        sys.exit(f"version de l'extension {version} ≠ vscode_ext.VERSION {vscode_ext.VERSION}")
    subprocess.run(["npm", "run", "--silent", "package"], cwd=EXTENSION, check=True)
    shutil.copy2(EXTENSION / "dist" / "aivoicecontrol-vscode.vsix", vscode_ext.VSIX)
    vscode_ext.KNOWN_TOOLS.write_text(
        json.dumps({"version": version, **LISTED}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    print(f"{vscode_ext.VSIX.relative_to(ROOT)} ({vscode_ext.VSIX.stat().st_size // 1024} Ko)")


if __name__ == "__main__":
    main()

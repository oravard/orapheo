"""Work handed over to the user's own Claude Code (« demande à Claude de corriger ce bogue »).

The installed ``claude``, signed in by the user, is run in print mode in the project's folder,
once per instruction; a following one resumes its conversation. Only documented options are used
(code.claude.com/docs/en/headless). The end is announced aloud, with a summary Claude writes for
that (``--json-schema``); a question of Claude's comes the same way, and the user's answer is a
following instruction.

What it may do, nobody being there to answer it (``--permission-prompts none``):

- mode « auto » (the default): Claude Code judges each action itself; « acceptEdits »: it changes
  files, and runs only the commands its settings already allow;
- never a commit nor a push: the user reads the changes first;
- none of the user's tool servers (mail, drive…) nor its tools acting outside of the folder;
- in a folder the user never trusted in Claude Code, the folder's own settings are left out:
  print mode does not ask about them, and they may run commands (hooks).

Every hand-over is confirmed (agent/permissions.py, ALWAYS_CONFIRM), its folder being found
first (:meth:`Works.prepare`), so that the question names it.

One work at a time. It lives with the agent: leaving the assistant stops it, which is said at
the next start; its conversation is kept by Claude Code, and can go on from there.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from orapheo.appdirs import replace_file, state_dir
from orapheo.config import ClaudeCodeConfig
from orapheo.mcp_servers._common import DESTRUCTIVE, OPENS, READ_ONLY, without_own_python
from orapheo.translations import N_, tr
from orapheo.userdirs import resolve_user_path

if TYPE_CHECKING:
    from orapheo.agent.conversation import Conversation
    from orapheo.agent.journal import ActionJournal

log = logging.getLogger(__name__)

SERVER = "claude_code"
DELEGATE_TOOL = "delegate_work"
RUNNING, STOPPED = "running", "stopped"
DONE, PARTLY, FAILED, NEEDS_USER = "done", "partly", "failed", "needs_user"  # said by Claude
STOP_WAIT_S = 10.0  # to end by itself once asked to, before being killed
MAX_LINE = 64 * 1024 * 1024  # one JSON event: a whole file read, an image
SPOKEN_CHARS = 600

LANGUAGES = {"fr": "French", "en": "English"}
INSTRUCTIONS = (
    "You were given this work by voice, through the user's assistant (Orapheo): the text may hold "
    "transcription errors. The user is away from the screen and cannot answer while you work. Your final "
    "structured output is read aloud to them: in `spoken`, write one to three short sentences in "
    "{language}, plain words, without code, symbols, file paths or formatting: what was wrong or done, "
    "and whether it was checked. If you cannot go on without a decision of theirs, stop, set `status` to "
    "needs_user and ask one question in `spoken`: their answer comes as the next message. Never commit, "
    "push, publish or send anything: the user reads the changes first."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "spoken": {"type": "string", "description": "Read aloud to the user"},
        "status": {"enum": [DONE, PARTLY, FAILED, NEEDS_USER]},
    },
    "required": ["spoken", "status"],
}
SHELLS = ("Bash", "PowerShell") if sys.platform == "win32" else ("Bash",)
DISALLOWED = [
    *(f"{shell}({command} *)" for shell in SHELLS for command in ("git commit", "git push")),
    "CronCreate", "ScheduleWakeup", "RemoteTrigger", "SendMessage", "EnterWorktree",
]  # fmt: skip

TITLES = {
    DONE: N_("Claude Code a terminé"),
    PARTLY: N_("Claude Code n'a fait qu'une partie"),
    FAILED: N_("Claude Code n'a pas réussi"),
    NEEDS_USER: N_("Claude Code a une question"),
    STOPPED: N_("Claude Code est arrêté"),
}
# Read aloud before Claude's own sentences
SPOKEN = {
    DONE: N_("Claude a terminé. {said}"),
    PARTLY: N_("Claude n'a fait qu'une partie du travail. {said}"),
    FAILED: N_("Claude n'a pas réussi. {said}"),
    NEEDS_USER: N_("Claude a une question. {said}"),
}
STATUS_FOR_MODEL = {
    RUNNING: "en cours", DONE: "terminé", PARTLY: "fait en partie", FAILED: "échoué",
    NEEDS_USER: "en attente d'une réponse de l'utilisateur", STOPPED: "arrêté",
}  # fmt: skip


@dataclass
class Work:
    folder: str  # full path
    work: str  # the last instruction
    status: str = RUNNING
    session: str = ""  # Claude Code's conversation, to go on with it
    started: float = 0.0
    ended: float = 0.0
    spoken: str = ""  # said at the end
    actions: int = 0
    last: str = ""  # what it did last, for « où en est Claude ? »
    files: list[str] = field(default_factory=list)  # changed with its editing tools

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Work:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


# --- Claude Code -------------------------------------------------------------------------------


def find_program() -> str:
    """The user's ``claude``, or "": in PATH, or where its installer puts it (a tray started
    with the session may have a shorter PATH)."""
    if found := shutil.which("claude"):
        return found
    local = Path.home() / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
    return str(local) if local.is_file() else ""


def _claude_projects() -> dict[str, Any]:
    """Claude Code's own record of the folders it was used in; {} when it cannot be read (its
    format is not documented: only to know more, never needed)."""
    folder = os.environ.get("CLAUDE_CONFIG_DIR")
    path = (Path(folder) if folder else Path.home()) / ".claude.json"
    try:
        projects = json.loads(path.read_text(encoding="utf-8")).get("projects")
    except (OSError, ValueError, AttributeError):
        return {}
    return projects if isinstance(projects, dict) else {}


def trusted(folder: Path) -> bool:
    """The user trusted this folder, or one above it, in Claude Code."""
    projects = _claude_projects()
    return any(
        isinstance(entry := projects.get(path.as_posix()), dict) and entry.get("hasTrustDialogAccepted")
        for path in (folder, *folder.parents)
    )


def child_env() -> dict[str, str]:
    """The user's environment, without our Python's; nor the marks of a Claude Code session the
    assistant would have been started from (a terminal in it): the child is not a part of it."""
    env = without_own_python(dict(os.environ))
    if "CLAUDECODE" in env:
        marks = ("CLAUDECODE", "AI_AGENT", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_CODE_", "CLAUDE_AGENT_")
        env = {k: v for k, v in env.items() if not k.startswith(marks)}
    return env


def command_line(
    program: str, config: ClaudeCodeConfig, *, language: str, session: str, own_settings: bool
) -> list[str]:
    """The instruction itself goes to the standard input. ``own_settings``: the folder's are used."""
    line = [program, "-p", "--output-format", "stream-json", "--verbose"]
    line += ["--permission-mode", config.mode, "--permission-prompts", "none", "--strict-mcp-config"]
    line += ["--json-schema", json.dumps(SCHEMA)]
    line += ["--append-system-prompt", INSTRUCTIONS.format(language=LANGUAGES.get(language, "French"))]
    if not own_settings:
        line += ["--setting-sources", "user"]
    if config.model:
        line += ["--model", config.model]
    if session:
        line += ["--resume", session]
    return [*line, "--disallowedTools", *DISALLOWED]


def failure_text(error: str) -> str:
    """Why Claude Code gave no result, for the user, from its own message."""
    said = " ".join(error.split())[:300]
    low = said.lower()
    if "unknown option" in low:
        return tr(
            "Cette version de Claude Code est trop ancienne : lancez « claude update » dans un terminal."
        )
    if "login" in low or "authenticat" in low or "oauth" in low:
        return tr("Claude Code n'est pas connecté : lancez « claude » dans un terminal pour vous connecter.")
    if re.search(r"\blimit\b", low):
        return tr("La limite de votre forfait Claude est atteinte ({error}).").format(error=said)
    return said or tr("Claude Code s'est arrêté sans rien dire.")


# --- the folder ----------------------------------------------------------------------------------


def _projects() -> list[Path]:
    from orapheo.mcp_servers.apps import list_projects, project_dirs

    known = [Path(p) for p in _claude_projects()]
    found = [*list_projects(project_dirs()), *(p for p in known if p.is_dir())]
    return list(dict.fromkeys(p for p in found if not _too_wide(p)))


def _too_wide(folder: Path) -> bool:
    """The home folder, or one holding it: never given whole."""
    return Path.home().resolve().is_relative_to(folder.resolve())


def find_folder(said: str) -> Path:
    """The folder of a path, or of a project's name as transcribed. LookupError: what to tell the
    model."""
    from orapheo.mcp_servers.apps import MIN_SCORE, score

    said = said.strip()
    if said.startswith(("~", "/")) or Path(said).is_absolute():
        path = resolve_user_path(said)
        if path.is_file():
            path = path.parent
        if not path.is_dir():
            raise LookupError(f"Dossier introuvable : {said}.")
        if _too_wide(path):
            raise LookupError("Tout le dossier personnel ne peut pas être confié : donner celui d'un projet.")
        return path
    projects = _projects()
    ranked = sorted(((score(said, p.name), p) for p in projects), key=lambda sp: -sp[0])
    if not ranked or ranked[0][0] < MIN_SCORE:
        names = ", ".join(dict.fromkeys(p.name for p in projects[:40])) or "aucun"
        raise LookupError(f"Aucun projet ne correspond à « {said} ». Projets connus : {names}.")
    best = [p for s, p in ranked if s == ranked[0][0]]
    if len(best) > 1:
        listed = ", ".join(shown(p) for p in best[:5])
        raise LookupError(f"Plusieurs projets correspondent à « {said} » : {listed}. Demander lequel.")
    return best[0]


def shown(folder: Path | str) -> str:
    from orapheo.agent.tools import home_as_tilde

    return home_as_tilde(str(folder))


def _lasted(seconds: float) -> str:
    seconds = max(0, round(seconds))
    if seconds < 60:
        return f"{seconds} s"
    return f"{seconds // 60} min" if seconds < 3600 else f"{seconds // 3600} h {seconds % 3600 // 60:02d}"


def _is_true(value: Any) -> bool:
    """A flag as models give it: true, or « "true" »."""
    return value is True or str(value).strip().lower() == "true"


def folders_of_editor(state: str | None) -> list[str]:
    """The folders open in the editor's window, from its extension's ``editor_state``."""
    first = (state or "").partition("\n")[0]
    label, _, listed = first.partition(" : ")
    if not label.startswith("Dossiers de la fenêtre"):
        return []
    return [f.strip() for f in listed.split(", ") if f.strip()]


# --- the work --------------------------------------------------------------------------------------

Announce = Callable[[str, str, str], None]  # title, message, sentence read aloud


class Works:
    """The work handed over: started, followed and stopped on the agent's event loop; read from
    any thread."""

    def __init__(
        self,
        *,
        announce: Announce,
        config: ClaudeCodeConfig,
        language: str = "fr",
        path: Path | None = None,
        program: Callable[[], str] = find_program,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.announce = announce
        self.config = config
        self.language = language
        self.path = path or state_dir() / "claude_code.json"
        self.program = program
        self.clock = clock
        self.journal: ActionJournal | None = None
        self.conversation: Conversation | None = None
        self.editor_state: Callable[[], Awaitable[str | None]] | None = None
        self.waiting: list[str] = []  # instructions given while it works, for after
        self._lock = threading.Lock()
        self._process: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task | None = None
        self._stopping = False
        self.last: Work | None = self._load()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    # --- store: the last work only, to go on with it after a restart

    def _load(self) -> Work | None:
        try:
            return Work.from_dict(json.loads(self.path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            log.warning("Last work of Claude Code not read: %s", exc)
            return None

    def _save(self) -> None:
        if self.last is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(self.last), ensure_ascii=False, indent=1), encoding="utf-8")
            replace_file(tmp, self.path)
        except OSError as exc:
            log.warning("Last work of Claude Code not saved: %s", exc)

    def opened(self) -> None:
        """At the assistant's start: a work it left unfinished is said."""
        work = self.last
        if work is None or work.status != RUNNING or self.running:
            return
        work.status, work.ended = STOPPED, self.clock()
        self._save()
        said = tr(
            "Le travail confié à Claude Code a été interrompu par l'arrêt ou un réglage de l'assistant."
        )
        self._tell(tr(TITLES[STOPPED]), f"{said}\n« {work.work} »", said)

    # --- handing over

    async def prepare(self, arguments: dict[str, Any]) -> str:
        """Before the user is asked: the folder found, and written in ``arguments`` for the
        question to name it. Why the work cannot be handed over, or ""."""
        if not str(arguments.get("work") or "").strip():
            return "Travail vide."
        if not self.program():
            return "Claude Code n'est pas installé sur cet ordinateur (commande « claude » introuvable)."
        if _is_true(arguments.get("follow")):
            if self.last is None or not self.last.session:
                return "Aucun travail à poursuivre : donner un nouveau travail (follow=false)."
            arguments["folder"] = shown(self.last.folder)
            return ""
        if self.running:
            return (
                f"Claude Code travaille déjà dans {shown(self.last.folder)} : un seul travail à la fois. "
                "Une consigne de plus pour ce travail : follow=true."
            )
        folder = str(arguments.get("folder") or "").strip()
        if not folder:
            state = await self.editor_state() if self.editor_state is not None else None
            open_folders = folders_of_editor(state)
            if len(open_folders) != 1:
                names = ", ".join(open_folders) or ", ".join(p.name for p in _projects()[:40])
                return (
                    "Quel projet ? Le demander à l'utilisateur, puis le donner dans folder. "
                    f"Projets : {names or 'aucun connu'}."
                )
            folder = open_folders[0]
        try:
            arguments["folder"] = shown(await asyncio.to_thread(find_folder, folder))
        except LookupError as exc:
            return str(exc)
        return ""

    def start(self, work: str, folder: str, follow: bool) -> str:
        """Hand over ``work``, once agreed to; returns at once, with what to tell the model."""
        work = work.strip()
        if follow and self.running:
            with self._lock:
                self.waiting.append(work)
            return "Consigne gardée : Claude Code la suivra dès qu'il aura fini ce qu'il fait."
        if self.running:
            raise ToolError("Claude Code travaille déjà : un seul travail à la fois")
        program = self.program()
        if not program:
            raise ToolError("Claude Code n'est pas installé sur cet ordinateur")
        if follow and (self.last is None or not self.last.session):
            raise ToolError("aucun travail à poursuivre")
        path = Path(self.last.folder) if follow else resolve_user_path(folder)
        if not path.is_dir():
            raise ToolError(f"dossier introuvable : {folder}")
        self._stopping = False
        self._begin(path, work, self.last.session if follow else "")
        self._task = asyncio.create_task(self._run(program), name="claude-code")
        return (
            f"Travail confié à Claude Code dans {shown(path)}. Il travaille en arrière-plan ; "
            "l'assistant annoncera la fin de lui-même : ne pas attendre ni vérifier."
        )

    def _begin(self, folder: Path, work: str, session: str) -> None:
        self.last = Work(str(folder), work, session=session, started=self.clock())
        self._save()

    async def _run(self, program: str) -> None:
        """The work begun, then the instructions given meanwhile."""
        while True:
            try:
                await self._work(program, self.last)
            except asyncio.CancelledError:
                raise  # the assistant stops: said at its next start (``opened``)
            except Exception as exc:
                log.exception("Claude Code failed")
                self.last.status, self.last.spoken = FAILED, str(exc)
            self.last.ended = self.clock()
            if self._stopping:
                self.last.status, self.last.spoken = STOPPED, ""
            self._save()
            self._record(self.last)
            with self._lock:
                following = self.waiting.pop(0) if self.waiting else ""
                if self.last.status not in (DONE, PARTLY) or not self.last.session:
                    self.waiting.clear()  # a question, a failure: the user decides
                    following = ""
            if not self._stopping:
                self._tell_end(self.last)
            if not following:
                return
            self._begin(Path(self.last.folder), following, self.last.session)

    async def _work(self, program: str, work: Work) -> None:
        folder = Path(work.folder)
        line = command_line(
            program,
            self.config,
            language=self.language,
            session=work.session,
            own_settings=await asyncio.to_thread(trusted, folder),
        )
        log.info("Claude Code started in %s (%s)", folder, self.config.mode)
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        process = self._process = await asyncio.create_subprocess_exec(
            *line,
            cwd=folder,
            env=child_env(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=MAX_LINE,
            **options,
        )
        errors = asyncio.create_task(process.stderr.read())
        result: dict[str, Any] | None = None
        try:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):  # ended at once: said below
                process.stdin.write(work.work.encode("utf-8"))
                await process.stdin.drain()
                process.stdin.close()
            async for raw in process.stdout:
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    result = self._followed(work, event) or result
            await process.wait()
            stderr = (await errors).decode("utf-8", "replace")
        finally:
            errors.cancel()
            await self._end_process(process)
            self._process = None
        self._judge(work, result, stderr)

    def _followed(self, work: Work, event: dict[str, Any]) -> dict[str, Any] | None:
        """What an event tells of the work; the result, when it is one."""
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            work.session = str(event.get("session_id") or work.session)
            mode = event.get("permissionMode")
            if mode != self.config.mode:
                log.warning("Claude Code works in mode %s, not %s", mode, self.config.mode)
            self._save()
        elif kind == "assistant" and not event.get("parent_tool_use_id"):
            for block in (event.get("message") or {}).get("content") or []:
                if block.get("type") == "tool_use" and block.get("name") != "StructuredOutput":
                    self._did(work, str(block.get("name")), block.get("input") or {})
        elif kind == "result":
            return event
        return None

    def _did(self, work: Work, tool: str, arguments: dict[str, Any]) -> None:
        work.actions += 1
        file = str(arguments.get("file_path") or arguments.get("notebook_path") or "")
        detail = arguments.get("description") or arguments.get("command") or file or arguments.get("pattern")
        work.last = f"{tool} {' '.join(str(detail or '').split())[:120]}".strip()
        if file and tool in ("Edit", "Write", "NotebookEdit"):
            with contextlib.suppress(ValueError):
                file = str(Path(file).relative_to(work.folder))
            if file not in work.files:
                work.files.append(file)

    @staticmethod
    def _judge(work: Work, result: dict[str, Any] | None, stderr: str) -> None:
        if result is None or result.get("is_error"):
            text = str((result or {}).get("result") or "") or stderr
            work.status, work.spoken = FAILED, failure_text(text)
            return
        output = result.get("structured_output")
        if isinstance(output, dict) and str(output.get("spoken") or "").strip():
            status = output.get("status")
            work.status = status if status in (DONE, PARTLY, FAILED, NEEDS_USER) else DONE
            work.spoken = str(output["spoken"]).strip()[:SPOKEN_CHARS]
        else:  # no summary: what it wrote
            work.status = DONE
            work.spoken = " ".join(str(result.get("result") or "").split())[:SPOKEN_CHARS]

    # --- telling

    def _tell(self, title: str, message: str, spoken: str) -> None:
        if self.conversation is not None:
            self.conversation.add_notice("Claude Code", f"{title} : {message}")
        self.announce(title, message, spoken)

    def _tell_end(self, work: Work) -> None:
        title = f"{tr(TITLES[work.status])} — {Path(work.folder).name}"
        self._tell(title, work.spoken, tr(SPOKEN[work.status]).format(said=work.spoken).strip())

    def _record(self, work: Work) -> None:
        if self.journal is None:
            return
        from orapheo.agent.agent import AgentResult

        label = f"Travail confié à Claude Code ({shown(work.folder)}) : {work.work}"
        answer = work.spoken or tr(TITLES.get(work.status, ""))
        self.journal.record(AgentResult(label, answer=answer, duration_s=work.ended - work.started))

    def describe(self) -> str:
        """For the model, « où en est Claude ? »."""
        work = self.last
        if work is None:
            return "Aucun travail confié à Claude Code."
        now = self.clock()
        lines = [f"Dossier : {shown(work.folder)}", f"Travail : {work.work}"]
        if self.running:
            lines.append(f"État : en cours depuis {_lasted(now - work.started)}")
            if work.last:
                lines.append(f"{work.actions} action(s) ; la dernière : {work.last}")
            lines += [f"Consigne en attente : {text}" for text in self.waiting]
        else:
            ago = _lasted(now - work.ended)
            lines.append(f"État : {STATUS_FOR_MODEL.get(work.status, work.status)}, il y a {ago}")
            if work.spoken:
                lines.append(f"Son résumé : {work.spoken}")
        if work.files:
            lines.append(f"Fichiers modifiés (au moins) : {', '.join(work.files[:20])}")
        return "\n".join(lines)

    # --- stopping

    async def stop(self) -> str:
        if not self.running:
            return "Claude Code ne travaille pas en ce moment."
        self._stopping = True
        with self._lock:
            self.waiting.clear()
        if self._process is not None:
            await self._end_process(self._process)
        await asyncio.wait([self._task], timeout=STOP_WAIT_S)
        files = f" Fichiers déjà modifiés : {', '.join(self.last.files[:20])}." if self.last.files else ""
        return f"Claude Code est arrêté.{files} Ce qu'il a modifié reste en place."

    async def _end_process(self, process: asyncio.subprocess.Process) -> None:
        """Ended with the commands it started: SIGTERM lets it stop them (an interruption would
        leave those in the background, 25 December 2026)."""
        if process.returncode is not None:
            return
        if os.name == "nt":
            await asyncio.to_thread(
                subprocess.run,
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
        try:
            await asyncio.wait_for(process.wait(), STOP_WAIT_S)
        except TimeoutError:
            log.warning("Claude Code did not stop: killed")
            with contextlib.suppress(ProcessLookupError):
                process.kill()

    async def close(self) -> None:
        """The assistant stops, or its settings changed: so does the work, still « running » in
        its file, which the next start says."""
        if self.running:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task


def build_server(works: Works) -> MCPServer:
    server = MCPServer(SERVER, log_level="WARNING")

    @server.tool(annotations=DESTRUCTIVE)
    async def delegate_work(
        work: Annotated[
            str,
            Field(
                description="Le travail, fidèle aux mots de l'utilisateur et complet : Claude Code ne voit "
                "pas votre conversation. Ne rien inventer"
            ),
        ],
        folder: Annotated[
            str | None,
            Field(
                description="Projet : son nom, ou le chemin de son dossier. Absent : celui ouvert dans "
                "l'éditeur de code"
            ),
        ] = None,
        follow: Annotated[
            bool,
            Field(
                description="true : suite du dernier travail (consigne de plus, réponse à une question de "
                "Claude Code)"
            ),
        ] = False,
    ) -> str:
        """Confier un travail de programmation à Claude Code, un autre assistant, qui le fait seul \
en arrière-plan dans le dossier d'un projet (« demande à Claude de corriger ce bogue ») ; la fin \
est annoncée à voix haute. Seulement quand l'utilisateur le demande."""
        return works.start(work, folder or "", follow)

    @server.tool(annotations=READ_ONLY)
    def delegated_work_status() -> str:
        """Où en est le travail confié à Claude Code, ou ce qu'a donné le dernier."""
        return works.describe()

    @server.tool(annotations=OPENS)
    async def stop_delegated_work() -> str:
        """Arrêter le travail en cours de Claude Code (« arrête Claude »)."""
        return await works.stop()

    return server

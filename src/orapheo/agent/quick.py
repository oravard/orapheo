"""Quick paths: frequent requests recognized on the computer and done without the model.

« Quelle heure est-il ? », « verrouille l'écran », « ouvre le dossier Documents », « lance
Writer », « ferme le gestionnaire de fichiers »: answered at once (no request to the model,
none taken from its free quota, offline too). The phrases are in the language's rules
(``i18n``, ``quick_phrases``).

Only a request recognized whole takes a quick path, and only when what it names is found on
the computer without any doubt: an application matching well and alone, an existing folder
that the folder opened just before does not hold under the same name, the only window of an
application. Anything else goes to the model (« ouvre Firefox sur la météo », « ouvre
LibreOffice »: Writer, Calc or Impress?).

The calls go through the agent like the model's (agent/agent.py): same permissions (those of
the first model), confirmations, journal and recent exchanges.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from orapheo.agent.quick_book import QuickBook
from orapheo.i18n import LanguageRules, QuickPhrase
from orapheo.userdirs import ALIASES, display_path, normalize, resolve_user_path, user_dirs

log = logging.getLogger(__name__)

QUICK_MODEL = "chemin rapide"  # in the journal, in place of a model
APP_MIN_SCORE = 0.9  # an application named by the user: every word of its name, or nearly
HOLE = re.compile(r"\{(\w+)\}")
NUMBER_HOLES = ("numero", "number")
CLOSE_KEYS = "alt+F4"  # closes the window, the application asking about unsaved work


@dataclass
class QuickMatch:
    """A request recognized: the calls to make (none for the time), and what to say."""

    phrase: QuickPhrase | None  # None: one of the user's quick commands (agent/quick_book.py)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    answer: str = ""  # empty: the first line of the last call's result
    command: str = ""  # the user's quick command: its name


def fold(text: str) -> str:
    """Lowercase, no accents, words separated by single spaces, apostrophes kept:
    « Est-ce que tu peux m’ouvrir le dossier Documents ? » → "est ce que tu peux m'ouvrir le
    dossier documents"."""
    text = normalize(text).replace("’", "'").replace("`", "'")
    text = re.sub(r"[^\w']+", " ", text)
    text = re.sub(r"(?<!\w)'|'(?!\w)", " ", text)
    return " ".join(text.split())


def compile_pattern(pattern: str, number_words: Iterable[str] = ()) -> re.Pattern[str]:
    """« ouvre|lance [le|mon] dossier {dossier} » → a regex on folded text, the hole named.
    Alternatives of several words go between parentheses (required) or brackets (optional):
    « coupe (le son|le volume) », « verrouille [l'écran|mon écran] ». ``number_words``: those a
    ``{numero}`` may be said with (« douze »); any other word there is another request (« ouvre le
    navigateur » is not « ouvre le {numero} »)."""
    words = "|".join(sorted({re.escape(w) for said in number_words for w in said.split()}))
    figure = r"\d{1,3}" + (rf"|(?:{words})(?: (?:{words}))*" if words else "")
    parts = []
    for token in re.findall(r"\[[^\]]*\]|\([^)]*\)|\S+", pattern):
        optional = token.startswith("[")
        token = token.strip("[]()")
        if hole := HOLE.fullmatch(token):
            name = hole.group(1)
            part = rf"(?P<{name}>{figure if name in NUMBER_HOLES else '.+?'}) "
        else:
            part = "(?:" + "|".join(re.escape(fold(choice)) for choice in token.split("|")) + ") "
        parts.append(f"(?:{part})?" if optional else part)
    return re.compile("".join(parts))


def _strip_start(words: list[str], phrases: Iterable[str]) -> list[str]:
    """Take ``phrases`` off the start, as long as one is found (longest first)."""
    folded = sorted((fold(p).split() for p in phrases), key=len, reverse=True)
    changed = True
    while changed and words:
        changed = False
        for phrase in folded:
            if phrase and words[: len(phrase)] == phrase and len(words) > len(phrase):
                words, changed = words[len(phrase) :], True
                break
    return words


def _strip_end(words: list[str], phrases: Iterable[str]) -> list[str]:
    folded = sorted((fold(p).split() for p in phrases), key=len, reverse=True)
    changed = True
    while changed and words:
        changed = False
        for phrase in folded:
            if phrase and len(words) > len(phrase) and words[-len(phrase) :] == phrase:
                words, changed = words[: -len(phrase)], True
                break
    return words


def core(request: str, rules: LanguageRules) -> str:
    """The request without what does not change its meaning: a name or a word before a comma
    (« Jason, », « bon, »), lead-ins (« est-ce que tu peux »), courtesy words, the pronoun of
    the verb (« ouvre-moi », « m'ouvrir »)."""
    text = request.strip()
    if m := re.match(r"^\s*[\w’'-]+\s*,\s*(?=\S)", text):  # « Jason, ferme Firefox »
        text = text[m.end() :]
    words = fold(text).split()
    words = _strip_start(words, list(rules.quick_lead_ins) + list(rules.quick_courtesy))
    words = _strip_end(words, rules.quick_courtesy)
    if words:
        for prefix in rules.quick_pronoun_prefixes:
            if prefix.endswith("'"):  # « m'ouvrir »
                if words[0].startswith(prefix) and len(words[0]) > len(prefix):
                    words[0] = words[0][len(prefix) :]
            elif words[0] == prefix.strip() and len(words) > 1:  # « me lancer »
                words = words[1:]
        if len(words) > 2 and words[1] in rules.quick_pronouns:  # « ouvre-moi le dossier »
            words = [words[0], *words[2:]]
    return " ".join(words)


class QuickPaths:
    """Recognizes the requests of ``rules.quick_phrases`` and finds what they name.

    ``choices``: the applications chosen for each usage (``[desktop] apps``), read at each
    request (they can be changed by voice). ``apps`` and ``windows`` give the installed
    applications and the open windows (replaced in tests)."""

    def __init__(
        self,
        rules: LanguageRules,
        *,
        choices: Callable[[], dict[str, str]] = dict,
        home: Path | None = None,
        apps: Callable[[], list] | None = None,
        windows: Callable[[], list] | None = None,
        now: Callable[[], datetime] = datetime.now,
        book: QuickBook | None = None,
    ) -> None:
        self.rules = rules
        self.choices = choices
        self.home = home or Path.home()
        self._apps = apps
        self._windows = windows
        self.now = now
        self.book = book  # the user's quick commands, found before the phrases of the rules
        words = rules.number_words
        self.phrases = [(p, [compile_pattern(x, words) for x in p.patterns]) for p in rules.quick_phrases]

    def match(self, request: str, folder: Path | None = None) -> QuickMatch | None:
        """The quick path of ``request``, or None: the model. ``folder``: the one opened just
        before (a folder named after it may be inside it)."""
        text = core(request, self.rules)
        if not text:
            return None
        if self.book is not None:
            for command in self.book.commands():
                if core(command.name, self.rules) == text:
                    return QuickMatch(None, list(command.calls), command=command.name)
        for phrase, patterns in self.phrases:
            for pattern in patterns:
                m = pattern.fullmatch(text + " ")
                if m is None:
                    continue
                holes = {k: v for k, v in m.groupdict().items() if v is not None}
                try:
                    found = self._resolve(phrase, holes, folder)
                except Exception:  # a quick path never stands in the way: the model
                    log.exception("Quick path « %s » not resolved", text)
                    return None
                if found is None:
                    log.info("Quick path « %s »: not sure of %s, left to the model", text, holes)
                return found  # the first phrase recognized decides, even to leave it to the model
        return None

    # --- what the request names -------------------------------------------------------------

    def _hole(self, value: str) -> str | None:
        """The hole's words, without a leading article; None when they ask for more."""
        words = value.split()
        if not words or len(words) > self.rules.quick_max_words:
            return None
        if any(w in self.rules.quick_stops or w.isdigit() for w in words):
            return None
        articles = {fold(a) for a in self.rules.quick_articles}
        while words and (
            words[0] in articles or any(words[0].startswith(a) for a in articles if a.endswith("'"))
        ):
            if words[0] in articles:
                words = words[1:]
            else:
                words[0] = words[0].split("'", 1)[1]
        return " ".join(words) or None

    def _resolve(self, phrase: QuickPhrase, holes: dict[str, str], folder: Path | None) -> QuickMatch | None:
        action = phrase.action
        if action == "time":
            now = self.now()
            time = self.rules.spoken_time(now.hour, now.minute)
            return QuickMatch(phrase, answer=self.rules.quick_time.format(time=time))
        if action == "date":
            now = self.now()
            date = self.rules.spoken_date(now.weekday(), now.day, now.month, now.year)
            return QuickMatch(phrase, answer=self.rules.quick_date.format(date=date))
        if action == "tool":
            return QuickMatch(phrase, [(phrase.tool, dict(phrase.arguments))], phrase.answer)
        if action == "number":
            said = next(iter(holes.values()), "")
            number = int(said) if said.isdigit() else self.rules.number_words.get(said)
            if number is None:
                return None
            call = (phrase.tool, {**phrase.arguments, "number": number})
            return QuickMatch(phrase, [call], phrase.answer.format(name=number))
        value = self._hole(next(iter(holes.values()), ""))
        if value is None:
            return None
        if action == "folder":
            path = self._folder(value, folder)
            if path is None:
                return None
            name = self.rules.quick_home_name if path == self.home else path.name
            shown = display_path(path, self.home)
            return QuickMatch(phrase, [("open_path", {"path": shown})], phrase.answer.format(name=name))
        if action == "app":
            app = self._app(value)
            if app is None or self._folder(value, None) is not None:  # « ouvre Documents »: which?
                return None
            return QuickMatch(phrase, [("launch_app", {"name": value})], phrase.answer.format(name=app.name))
        if action == "close":
            found = self._window(value)
            if found is None:
                return None
            window, name = found
            call = ("press_keys", {"keys": CLOSE_KEYS, "window": window})
            return QuickMatch(phrase, [call], phrase.answer.format(name=name))
        log.warning("Unknown quick path action: %s", action)
        return None

    def _folder(self, name: str, opened: Path | None) -> Path | None:
        """A standard folder (Documents, Téléchargements…), the home folder, or a folder right in
        it; not when the folder opened before holds one of that name (« ouvre le dossier
        cours » after ~/Documents: ~/Documents/cours, the model knows)."""
        home = self.home
        if name in self.rules.quick_home_words or name in {
            f"dossier {w}" for w in self.rules.quick_home_words
        }:
            return home
        wanted = {name, name.replace(" ", ""), name + "s", name.removesuffix("s")} - {""}
        if opened is not None and opened != home and _child(opened, wanted) is not None:
            return None
        for key, value in user_dirs(home).items():
            if wanted & ({normalize(value)} | set(ALIASES.get(key, []))):
                return home / value
        return _child(home, wanted)

    def _app(self, name: str):
        from orapheo.desktop.applications import installed_apps
        from orapheo.mcp_servers.apps import choose_app

        apps = self._apps() if self._apps is not None else installed_apps()
        app, others, score = choose_app(name, apps, self.choices())
        if app is None or others or score < APP_MIN_SCORE:
            return None
        return app

    def _window(self, name: str) -> tuple[str, str] | None:
        """The only window of the application ``name`` designates (by its usage too: « le
        gestionnaire de fichiers »): what press_keys is given to find it, and its name."""
        from orapheo.mcp_servers.apps import score

        windows = self._windows() if self._windows is not None else _open_windows()
        if not windows:
            return None
        app = self._app(name)
        ids = set()
        if app is not None:
            full = normalize(app.id.removesuffix(".desktop"))
            ids = {full, full.split(".")[-1]}
        mine = [
            w
            for w in windows
            if normalize(w.app_id) in ids or (w.app_id and score(name, w.label, w.app_id) >= APP_MIN_SCORE)
        ]
        if len(mine) != 1:
            return None
        window = mine[0]
        same = [w for w in windows if w.label == window.label]
        target = window.label if len(same) == 1 else window.title
        if not target:
            return None
        return target, app.name if app is not None else window.label


def _child(folder: Path, wanted: set[str]) -> Path | None:
    """The folder right inside ``folder`` whose name, folded, is one of ``wanted``."""
    try:
        for child in folder.iterdir():
            if child.is_dir() and not child.name.startswith(".") and normalize(child.name) in wanted:
                return child
    except OSError:
        pass
    return None


def _open_windows() -> list:
    from orapheo.desktop import wayland

    try:
        return wayland.list_windows()
    except (wayland.WindowsUnavailable, OSError) as exc:
        log.debug("No window list: %s", exc)
        return []


OPEN_PATH = re.compile(r"^open_path (\{.*?\}) → ")


def last_folder(actions: Iterable[str], home: Path | None = None) -> Path | None:
    """The last folder opened in the recent exchanges (their actions, as conversation.py
    sums them up): the one the user is in."""
    found = None
    for line in actions:
        m = OPEN_PATH.match(line)
        if m is None:
            continue
        try:
            path = json.loads(m.group(1)).get("path")
        except ValueError:
            continue
        if isinstance(path, str):
            target = resolve_user_path(path, home)
            if target.is_dir():
                found = target
    return found


TOOL_ERROR = re.compile(r"^Error executing tool \w+: ")  # how the MCP SDK words a tool's error


def first_line(result: str) -> str:
    """What a tool's result says first (« Écran verrouillé. »), its remarks left out."""
    for line in result.splitlines():
        line = TOOL_ERROR.sub("", line.strip())
        if line and not line.startswith("Remarque"):
            return line
    return ""

"""Voice commands cheat sheet: its lines, and the help asked by voice, answered without the model.

Two kinds of requests are recognized here (SPEC.md §7):

- the cheat sheet itself (« aide », « qu'est-ce que je peux te dire ? »): the window opens;
- a question about one of the assistant's own commands (« comment je fais pour effacer un
  mot ? », « quelle est la commande pour finir la dictée ? »): the phrase to say is answered
  by voice. Also during a hands-free dictation (« Jason, comment j'arrête la dictée ? »),
  where the model is not asked and where one gets stuck.

A question matching none of these commands (« comment faire pour changer le fond d'écran ? »)
goes to the model, which is told the same commands (:func:`commands_for_model`).

Lines come from the language rules (i18n/), with the assistant's name and the configured keys.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from orapheo.config import Config, key_label
from orapheo.i18n import HelpEntry, LanguageRules, get_rules
from orapheo.wake.names import is_phrase, starts_with_name, strip_name, tokens


@dataclass(frozen=True)
class HelpItem:
    """A line of the cheat sheet, placeholders filled."""

    section: str
    phrase: str
    explain: str
    answer: str  # said when it answers a question; "" : shown only
    keywords: tuple[tuple[tuple[str, ...], ...], ...] = ()  # alternatives of groups of word starts
    dictation: bool = False

    def score(self, words: list[str]) -> int:
        """Words of the question matched by the best alternative whose every group is found;
        0: no alternative matches."""
        best = 0
        for groups in self.keywords:
            if not all(any(w.startswith(group) for w in words) for group in groups):
                continue
            stems = tuple(s for group in groups for s in group)
            best = max(best, sum(1 for w in words if w.startswith(stems)))
        return best


@dataclass(frozen=True)
class HelpRequest:
    """``item`` None for the whole cheat sheet."""

    item: HelpItem | None = None

    @property
    def general(self) -> bool:
        return self.item is None


def _keywords(spec: str) -> tuple[tuple[tuple[str, ...], ...], ...]:
    alternatives = []
    for alternative in spec.split(";"):
        groups = tuple(
            tuple(t for stem in group.split("|") for t in tokens(stem)) for group in alternative.split("+")
        )
        groups = tuple(g for g in groups if g)
        if groups:
            alternatives.append(groups)
    return tuple(alternatives)


class HelpCatalog:
    def __init__(
        self,
        rules: LanguageRules,
        name: str,
        *,
        dictation_key: str = "",
        command_key: str = "",
        available: Callable[[Iterable[str]], bool] | None = None,
        quick: bool = True,
        own_quick: Iterable[str] = (),
        macros: bool = True,
        own_macros: Iterable[str] = (),
    ) -> None:
        """``available``: whether one of these tools is offered to the model (None: all).
        ``quick``: the quick paths are on (agent/quick.py); ``own_quick``: the user's quick
        commands. ``macros``: the model is offered the macros (agent/macros.py); ``own_macros``:
        the user's, as they are said (« prépare le TP {numéro} »)."""
        self.rules = rules
        self.name = name
        keys = {
            "name": name if name != name.lower() else name.title(),  # « jarvis » in the settings
            "dictation_key": key_label(dictation_key),
            "command_key": key_label(command_key),
        }
        has = {"command_key": bool(command_key), "macros": macros, "quick": quick and macros}
        self.items = [
            self._item(entry, keys, rules.help_say)
            for entry in rules.help_entries
            if has.get(entry.needs, True)
            and not ("{dictation_key}" in entry.phrase and not dictation_key)
            and not ("{command_key}" in entry.phrase and not command_key)
        ]
        self._macros_section = next((e.section for e in rules.help_entries if e.needs == "macros"), "")
        self.capabilities = [c for c in rules.help_capabilities if available is None or available(c.tools)]
        self.quick = [
            p.example
            for p in rules.quick_phrases
            if quick and p.example and (not p.tool or available is None or available((p.tool,)))
        ]
        self.own_quick = list(own_quick) if quick else []
        self.own_macros = list(own_macros) if macros else []
        self._lead_ins = sorted((tokens(p) for p in rules.help_lead_ins), key=len, reverse=True)

    @staticmethod
    def _item(entry: HelpEntry, keys: dict[str, str], help_say: str) -> HelpItem:
        phrase = entry.phrase.format(**keys)
        answer = entry.answer.format(**keys) if entry.answer else help_say.format(phrase=phrase.rstrip(".…"))
        return HelpItem(
            entry.section,
            phrase,
            entry.explain.format(**keys),
            answer if entry.keywords else "",
            _keywords(entry.keywords),
            entry.dictation,
        )

    def sections(self) -> list[tuple[str, list[tuple[str, str]]]]:
        """(title, [(phrase, explanation, words a search may start with)]) in order, then what
        the assistant can do."""
        sections: dict[str, list[tuple[str, str, tuple[str, ...]]]] = {}
        for item in self.items:
            stems = tuple(s for groups in item.keywords for group in groups for s in group)
            sections.setdefault(item.section, []).append((item.phrase, item.explain, stems))
        if self.own_macros and self._macros_section in sections:
            rows = [(f"« {name} »", self.rules.macro_own_explain, ()) for name in self.own_macros]
            sections[self._macros_section] += rows
        if self.quick:  # after how to make one, when a line says it (same title)
            rows = [(f"« {e} »", self.rules.quick_explain, ()) for e in self.quick]
            rows += [(f"« {name} »", self.rules.quick_own_explain, ()) for name in self.own_quick]
            sections.setdefault(self.rules.quick_title, []).extend(rows)
        result = list(sections.items())
        if self.capabilities:
            shown = set(self.quick)  # already said among the quick commands
            rows = [
                (f"« {e} »", c.label, ()) for c in self.capabilities for e in c.examples if e not in shown
            ]
            result.append((self.rules.help_capabilities_title, rows))
        return result

    @staticmethod
    def found(search: str, phrase: str, explain: str, stems: tuple[str, ...]) -> bool:
        """Every word of ``search`` starts a word of the line, or one of its ``stems`` starts
        it (« finir » for « fin »)."""
        words = tokens(f"{phrase} {explain}")
        return all(any(w.startswith(t) for w in words) or t.startswith(stems) for t in tokens(search))

    # --- requests by voice -------------------------------------------------------------

    def request(self, text: str, *, dictation: bool = False) -> HelpRequest | None:
        """``text`` asks for the cheat sheet, or how to do something one of its lines does;
        None otherwise (a question about anything else, for the model). ``dictation``: said
        during a hands-free dictation, only its own commands are answered."""
        text = strip_name(text, self.name) if starts_with_name(text, self.name) else text
        rules = self.rules
        if rules.help_requests and is_phrase(text, rules.help_requests, rules.politeness):
            return HelpRequest()
        words = self._question(text)
        if dictation:  # « …la dictée point d'interrogation »: not a word of the question
            words = self._without_end(words)
        if not words:
            return None
        item = self.match(words, dictation=dictation)
        return HelpRequest(item) if item is not None else None

    def _question(self, text: str) -> list[str]:
        """What follows « comment faire pour » (fillers skipped); [] if not such a question."""
        words = tokens(text)
        courtesy = [tokens(p) for p in self.rules.politeness]
        for lead in self._lead_ins:
            if lead and words[: len(lead)] == lead:
                rest = words[len(lead) :]
                break
        else:
            return []
        while rest and rest[0] in self.rules.help_fillers:
            rest = rest[1:]
        for c in courtesy:
            if c and rest[-len(c) :] == c:
                rest = rest[: -len(c)]
        return rest

    def _without_end(self, words: list[str]) -> list[str]:
        """``words`` without the sentence end spoken last (« point », « point d'interrogation »)."""
        for symbol in self.rules.symbols:
            if symbol.symbol not in self.rules.sentence_end:
                continue
            end = tokens(" ".join(symbol.phrase))
            if len(words) > len(end) and words[-len(end) :] == end:
                return words[: -len(end)]
        return words

    def match(self, words: list[str], *, dictation: bool = False) -> HelpItem | None:
        """The line answering the question ``words`` (folded tokens): the one matching the
        most words; the first one listed when they match as many."""
        best, best_score = None, 0
        for item in self.items:
            if not item.answer or (dictation and not item.dictation):
                continue
            score = item.score(words)
            if score > best_score:
                best, best_score = item, score
        return best

    def dictation_summary(self) -> str:
        name = self.name if self.name != self.name.lower() else self.name.title()
        return self.rules.help_in_dictation.format(name=name)


def catalog_for(
    config: Config, available: Callable[[Iterable[str]], bool] | None = None, *, macros: bool = True
) -> HelpCatalog:
    """``macros``: the model is offered the macros (False: no agent with them)."""
    return HelpCatalog(
        get_rules(config.language),
        config.wake.name,
        dictation_key=config.hotkey.dictation_key,
        command_key=config.hotkey.command_key,
        available=available,
        quick=config.llm.quick_paths,
        own_quick=_own_quick() if config.llm.quick_paths else (),
        macros=macros,
        own_macros=_own_macros() if macros else (),
    )


def _own_quick() -> list[str]:
    """The names of the user's quick commands (agent/quick_book.py)."""
    from orapheo.agent.quick_book import QuickBook

    return [c.name for c in QuickBook().commands()]


def _own_macros() -> list[str]:
    """The user's macros as they are said: their parameters not in the name added
    (« prépare le TP {numéro} »)."""
    from orapheo.agent.macros import PARAM, MacroBook, name_key

    said = []
    for macro in MacroBook().macros():
        in_name = {name_key(p) for p in PARAM.findall(macro.name)}
        extra = "".join(f" {{{p}}}" for p in macro.params if name_key(p) not in in_name)
        said.append(macro.name + extra)
    return said


def commands_for_model(rules: LanguageRules) -> str:
    """The assistant's own commands, for the model's prompt (answered without it, but asked
    about): « « fin de dictée » (termine…) ; … »."""
    parts = []
    for entry in rules.help_entries:
        if not entry.keywords or "{name}" not in entry.phrase or "…" in entry.phrase:
            continue
        phrase = entry.phrase.replace("{name}, ", "").replace("{name}", "")
        explain = entry.explain.replace("{name}", "").strip()
        parts.append(f"« {phrase} » ({explain})")
    return " ; ".join(parts)

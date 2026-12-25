"""Language-dependent data: spoken punctuation, voice commands, typography, known hallucinations.

Each language is a module exposing ``RULES``; the post-processing code itself is language-neutral.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

NBSP = "\u00a0"  # no-break space
NNBSP = "\u202f"  # narrow no-break space

HYPHEN = "\u2010"  # key of the joining hyphen (typed as "-"); "-" alone is a dash used as a word


@dataclass(frozen=True)
class SpokenSymbol:
    """A spoken phrase replaced by a symbol, unless its context shows it is an ordinary word.

    Phrases are lowercase token tuples (apostrophes kept inside tokens: ``("point", "d'interrogation")``).
    Context patterns: an exact token, ``"d'*"`` (prefix), ``"#"`` (a number).
    """

    phrase: tuple[str, ...]
    symbol: str
    # previous token making the phrase a plain noun (also after one of the language's
    # ``noun_adjectives``: « le dernier point »)
    word_if_before: frozenset[str] = frozenset()
    word_if_after: tuple[tuple[str, ...], ...] = ()  # following tokens making it a plain noun
    line_start_only: bool = False  # recognized only at the start of a line (misheard variants)


@dataclass(frozen=True)
class Spacing:
    """Space before and after a symbol. ``None`` before = the previous item's space after."""

    before: str | None
    after: str
    text: str | None = None  # text typed for the symbol, when it differs from its key


@dataclass(frozen=True)
class HelpEntry:
    """One line of the voice commands cheat sheet (help.py), also answered by voice.

    Placeholders: ``{name}`` (the assistant's), ``{dictation_key}``, ``{command_key}``.
    ``keywords`` match the end of « comment faire pour … ? »: alternatives separated by « ; »,
    each one groups joined by « + », a group being word starts (folded: no accents) joined by
    « | ». Every group of an alternative must be found; « effac|supprim + mot » matches
    « effacer le dernier mot ».
    """

    section: str
    phrase: str  # what to say (or press), shown in bold and said in the answer
    explain: str  # a few words
    keywords: str = ""  # "" : shown only, never the answer to a question
    answer: str = ""  # spoken answer; "" : « Dites : <phrase>. »
    dictation: bool = False  # also answered during a hands-free dictation
    # what the line needs, left out otherwise: a key set ("command_key"), the macros ("macros"),
    # the quick paths ("quick")
    needs: str = ""


@dataclass(frozen=True)
class HelpCapability:
    """What the assistant can do, shown with example requests; left out when none of
    ``tools`` is offered to the model."""

    label: str
    examples: tuple[str, ...]
    tools: tuple[str, ...]


@dataclass(frozen=True)
class BareCommand:
    """Words said alone, without the name, pressing keys (wake/bare.py): « plus bas »."""

    phrases: tuple[str, ...]
    keys: str  # as press_keys takes them (desktop/keys.py)


@dataclass(frozen=True)
class QuickPhrase:
    """A request done on the computer, without the model (agent/quick.py).

    ``patterns``: the request as said, once the lead-ins are taken off (« est-ce que tu
    peux… », courtesy words); words are folded (no accents, lower case), alternatives joined by
    « | », optional words between brackets (``[le|mon]``), and at most one hole between braces,
    whose kind is the ``action``: ``{application}``, ``{dossier}``, ``{fenetre}``; ``{numero}`` only
    takes a number, in figures or in words (``number_words``).

    ``action``: "time", "date" (answered here), "tool" (``tool`` with ``arguments``), "app"
    (launch_app), "folder" (open_path), "close" (the only window of an application closed),
    "number" (``tool`` with ``arguments`` and the ``number`` said).
    ``answer``: what is said, ``{name}`` being what the hole designates; empty: the tool's
    result. ``example``: shown in the cheat sheet.
    """

    patterns: tuple[str, ...]
    action: str
    tool: str = ""
    arguments: dict[str, object] = field(default_factory=dict)
    answer: str = ""
    example: str = ""


@dataclass(frozen=True)
class LanguageRules:
    code: str
    # Lowercase example text with spelled-out punctuation, used as Whisper prompt in "dictee" mode.
    dictee_style: str = ""
    # Example voice command, used as Whisper prompt for commands: shows paths spoken with "slash"
    # (without it, Whisper drops the word or writes a dot: "workspace.surveo.target").
    command_style: str = ""
    # Whisper prompt confirming the name heard in the user's voice ({name}: the assistant's): a
    # sentence, then the name starting a command, so that a sentence end before it is written
    # (spike 4.4).
    name_confirm_prompt: str = "{name}."
    # When Whisper's text after the name begins like that prompt's command (its echo on noise),
    # the alert is transcribed again with each of these prompts (other commands): a real name
    # stays at a sentence start, an echo becomes their own command.
    name_check_prompts: tuple[str, ...] = ()
    # Spoken path separators in voice commands, turned into "/"
    path_separators: tuple[str, ...] = ("slash",)
    symbols: tuple[SpokenSymbol, ...] = ()
    spacing: dict[str, Spacing] = field(default_factory=dict)
    sentence_end: frozenset[str] = frozenset({".", "!", "?", "…"})
    # Commands inside the dictation: phrase -> action ("delete_word", "delete_sentence")
    edit_commands: dict[tuple[str, ...], str] = field(default_factory=dict)
    # Commands making up a whole dictation: normalized text -> action
    # ("undo", "punctuation_auto", "punctuation_dictee")
    voice_commands: dict[str, str] = field(default_factory=dict)
    # Known hallucinations: whole transcription (normalized) / patterns removed anywhere
    hallucinations: frozenset[str] = frozenset()
    hallucination_patterns: tuple[re.Pattern[str], ...] = ()
    fillers: frozenset[str] = frozenset()
    # Elision: first word -> (elided form, next words triggering it), e.g. "que on" -> "qu'on"
    elisions: dict[str, tuple[str, frozenset[str]]] = field(default_factory=dict)
    noun_adjectives: frozenset[str] = frozenset()
    space_before_percent: bool = False
    # Capitalize the first word of a quotation introduced by a colon
    capitalize_quote_after_colon: bool = False
    # Hands-free mode: requests closing the microphone / turning listening back on (whole request)
    stop_listening: tuple[str, ...] = ()
    resume_listening: tuple[str, ...] = ()
    # Courtesy words around a request, ignored when recognizing the two above
    politeness: tuple[str, ...] = ()
    # Said when the microphone closes at the user's request
    stopped_listening: str = ""
    # Said when nothing was understood after the name (the user may repeat without it)
    not_understood: str = ""
    # Said when a hands-free request started with the name lasted too long (not sent)
    request_too_long: str = ""
    # End of a hands-free request (SPEC.md §4.4): words a sentence cannot end with (folded:
    # lowercase, no accents), and endings sending the request at once.
    unfinished_endings: frozenset[str] = frozenset()
    natural_endings: tuple[str, ...] = ()
    # Universal stop (SPEC.md §4.3): the request alone, or the end of one after a pause or a
    # comma (« …ouvre le navigateur, non, laisse tomber »), with these words before it ignored.
    cancel_phrases: tuple[str, ...] = ()
    cancel_lead_ins: tuple[str, ...] = ()
    # Said when a request was cancelled
    cancelled: str = ""
    # Spoken confirmation of an action (SPEC.md §6.2): answers accepted (only these, mixed with
    # courtesy words), answers refusing (anywhere in the answer: a mixed answer refuses), the
    # Whisper prompt for the answer, and what is said.
    yes_answers: tuple[str, ...] = ()
    no_answers: tuple[str, ...] = ()
    answer_prompt: str = ""
    confirm_question: str = "{action} needs your permission. May I go on?"
    fallback_question: str = "The main model is not answering; the fallback model is asking. {question}"
    plan_question: str = "I will {plan}. May I go ahead?"  # one confirmation for a planned request
    plan_need_question: str = "To go on, I must {need}, for: {plan}. May I do the whole plan?"
    macro_question: str = "Shall I run the macro “{name}”{values}?"  # the user knows its steps
    macro_save_question: str = "I save the macro “{name}”: {plan}. All right?"
    macro_replace_question: str = "I replace the macro “{name}” with: {plan}. All right?"
    macro_delete_question: str = "I delete the macro “{name}”. All right?"
    # Allowed by a click only (paying, signing): what is asked, and said to a spoken yes
    click_question: str = "{action}: to allow it, click Allow in the window. Or say no."
    click_needed: str = "I can't take a spoken yes for this: click Allow in the window, or say no."
    confirm_again: str = ""
    confirm_not_understood: str = ""
    confirm_nothing_heard: str = ""
    # Streaming dictation, hands-free (dictation/stream.py): the request starting it, and the
    # commands said after the name during it, ending it (what is said is typed) or dropping the
    # sentence not typed yet; what is said when it ends.
    dictation_start: tuple[str, ...] = ()
    dictation_end: tuple[str, ...] = ()
    dictation_cancel: tuple[str, ...] = ()
    dictation_finished: str = ""
    agent_dictation_intro: str = "I'm listening. Say « {name}, I'm done » when you have finished."
    # Cheat sheet (help.py): the requests opening it (whole request), the starts of a question
    # about a command (« comment faire pour… »), the words skipped after them (« je », « faire »,
    # « pour »), its lines, what the assistant can do, and what is said.
    help_requests: tuple[str, ...] = ()
    help_lead_ins: tuple[str, ...] = ()
    help_fillers: frozenset[str] = frozenset()
    help_entries: tuple[HelpEntry, ...] = ()
    help_capabilities: tuple[HelpCapability, ...] = ()
    help_opened: str = ""
    help_in_dictation: str = ""  # the cheat sheet asked during a dictation: no window, said
    help_capabilities_title: str = ""
    help_say: str = "Say: {phrase}."  # answer of a cheat sheet line without its own
    # Quick paths (agent/quick.py): requests done without the model. Lead-ins taken off the
    # start (« est-ce que tu peux »), courtesy words off both ends, the pronoun glued to the verb
    # (« m'ouvrir », « ouvre-moi »); a hole holding one of ``quick_stops`` (« ferme Firefox dans
    # 10 minutes ») or more than ``quick_max_words`` words goes to the model.
    quick_phrases: tuple[QuickPhrase, ...] = ()
    # Commands without the name (wake/bare.py): words said alone, silence before and after.
    bare_commands: tuple[BareCommand, ...] = ()
    quick_lead_ins: tuple[str, ...] = ()
    quick_courtesy: tuple[str, ...] = ()
    quick_pronoun_prefixes: tuple[str, ...] = ()
    quick_pronouns: tuple[str, ...] = ()
    quick_stops: frozenset[str] = frozenset()
    quick_articles: tuple[str, ...] = ()  # taken off the start of a hole (« mes documents »)
    quick_max_words: int = 5
    quick_home_words: frozenset[str] = frozenset()  # « dossier personnel »: the home folder
    quick_home_name: str = "home"  # said for it
    quick_time: str = "It is {time}."
    quick_date: str = "Today is {date}."
    # The time and the date as said: (hour, minute) and (weekday 0-6, day, month 1-12, year)
    # Numbers in words, folded (« vingt et un » -> 21), for the quick paths
    number_words: dict[str, int] = field(default_factory=dict)
    spoken_time: Callable[[int, int], str] = lambda hour, minute: f"{hour}:{minute:02d}"
    spoken_date: Callable[[int, int, int, int], str] = lambda weekday, day, month, year: (
        f"{year}-{month:02d}-{day:02d}"
    )
    quick_refused: str = "All right, I won't."
    quick_denied: str = "I am not allowed to: {action}."
    quick_failed: str = "That did not work: {error}"
    quick_save_question: str = "I save the quick command “{name}”: {plan}. All right?"
    quick_replace_question: str = "I replace the quick command “{name}” with: {plan}. All right?"
    quick_delete_question: str = "I delete the quick command “{name}”. All right?"
    quick_title: str = "Quick commands"  # cheat sheet section
    quick_explain: str = "done at once, without the model"
    quick_own_explain: str = "your own quick command"
    macro_own_explain: str = "your own macro"  # cheat sheet: a macro of the user's


DEFAULT_SPACING = {
    ",": Spacing("", " "),
    ".": Spacing("", " "),
    "…": Spacing("", " "),
    ";": Spacing("", " "),
    ":": Spacing("", " "),
    "!": Spacing("", " "),
    "?": Spacing("", " "),
    ")": Spacing("", " "),
    "(": Spacing(None, ""),
    "\n": Spacing("", ""),
    "\n\n": Spacing("", ""),
    "-": Spacing(None, " "),  # dash used as a word (list item)
    HYPHEN: Spacing("", "", "-"),  # hyphen joining two words
}

GENERIC = LanguageRules(code="", spacing=DEFAULT_SPACING)


def get_rules(language: str) -> LanguageRules:
    if language == "fr":
        from orapheo.i18n.fr import RULES

        return RULES
    if language == "en":
        from orapheo.i18n.en import RULES as EN

        return EN
    return GENERIC

"""English: spoken punctuation, voice commands, known Whisper hallucinations.

Written for a beta tester speaking English (16 December 2026): the same commands as in
French (i18n/fr.py), said the way an English speaker would.
"""

from __future__ import annotations

import re

from orapheo.i18n import (
    DEFAULT_SPACING,
    HYPHEN,
    BareCommand,
    HelpCapability,
    HelpEntry,
    LanguageRules,
    QuickPhrase,
    Spacing,
    SpokenSymbol,
)


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Proper names and days keep their capital: Whisper copies the style of its prompt.
DICTEE_STYLE = (
    "Dear John comma I am writing about the project colon new line dash the schedule new line "
    "dash the budget period new line Could you answer by Monday question mark Thanks period"
)

# --- ambiguity: when a punctuation word is an ordinary noun ------------------------------
_DETERMINERS = _words("the a an this that each every any some no my your his her its our their which what")
NOUN_ADJECTIVES = _words("first last second third next previous other same new short long whole trial grace")
_PERIOD_NOUN_AFTER = tuple(
    tuple(p.split()) for p in ("of", "pain", "pains", "drama", "costume", "costumes", "piece", "pieces")
)
_COLON_NOUN_AFTER = (("cancer",), ("surgery",))
_LINE_NOUN_AFTER = (("#",), ("of", "code"), ("of", "text"), ("manager",), ("managers",))

_OPEN = "open"
_CLOSE = "close end"


def _verb_object(verbs: str, objects: tuple[str, ...], symbol: str) -> list[SpokenSymbol]:
    return [SpokenSymbol((v, *o.split()), symbol) for v in verbs.split() for o in objects]


_QUOTES = ("quotes", "quote", "quotation marks", "quotation mark", "the quotes")
_PARENS = ("parenthesis", "parentheses", "paren", "bracket", "brackets", "the parenthesis")

SYMBOLS = (
    SpokenSymbol(("question", "mark"), "?", _DETERMINERS),
    SpokenSymbol(("exclamation", "mark"), "!", _DETERMINERS),
    SpokenSymbol(("exclamation", "point"), "!", _DETERMINERS),
    SpokenSymbol(("dot", "dot", "dot"), "…"),
    SpokenSymbol(("ellipsis",), "…", _DETERMINERS),
    SpokenSymbol(("semicolon",), ";", _DETERMINERS),
    SpokenSymbol(("semi", "colon"), ";", _DETERMINERS),
    SpokenSymbol(("full", "stop"), ".", _DETERMINERS),
    SpokenSymbol(("period",), ".", _DETERMINERS, _PERIOD_NOUN_AFTER),
    SpokenSymbol(("comma",), ",", _DETERMINERS),
    SpokenSymbol(("colon",), ":", _DETERMINERS, _COLON_NOUN_AFTER),
    SpokenSymbol(("new", "paragraph"), "\n\n", _DETERMINERS),
    SpokenSymbol(("new", "line"), "\n", _DETERMINERS, _LINE_NOUN_AFTER),
    SpokenSymbol(("newline",), "\n", _DETERMINERS),
    SpokenSymbol(("next", "line"), "\n", _DETERMINERS, _LINE_NOUN_AFTER),
    *_verb_object(_OPEN, _QUOTES, "“"),
    *_verb_object(_CLOSE, _QUOTES, "”"),
    SpokenSymbol(("unquote",), "”"),
    *_verb_object(_OPEN, _PARENS, "("),
    *_verb_object(_CLOSE, _PARENS, ")"),
    SpokenSymbol(("dash",), "-", _DETERMINERS),
    SpokenSymbol(("hyphen",), HYPHEN, _DETERMINERS),
)

SPACING = {
    **DEFAULT_SPACING,
    "“": Spacing(None, ""),
    "”": Spacing("", " "),
}

EDIT_COMMANDS = {
    **{
        tuple(p.split()): "delete_word"
        for p in ("delete the last word", "delete last word", "erase the last word", "remove the last word")
    },
    **{
        tuple(p.split()): "delete_sentence"
        for p in (
            "delete the last sentence",
            "delete last sentence",
            "delete the sentence",
            "delete that sentence",
            "erase the sentence",
            "erase the last sentence",
            "scratch that",
        )
    },
}

VOICE_COMMANDS = {
    "undo": "undo",
    "undo that": "undo",
    "undo the last dictation": "undo",
    "automatic punctuation": "punctuation_auto",
    "auto punctuation": "punctuation_auto",
    "punctuation automatic": "punctuation_auto",
    "spoken punctuation": "punctuation_dictee",
    "dictated punctuation": "punctuation_dictee",
    "punctuation spoken": "punctuation_dictee",
}

# Whisper's English hallucinations on silence or noise (training data: subtitled videos).
HALLUCINATIONS = frozenset(
    {
        "you",
        "thank you",
        "thanks",
        "thank you for watching",
        "thanks for watching",
        "thank you very much",
        "please subscribe",
        "bye",
        "subtitles by the amara.org community",
    }
)
HALLUCINATION_PATTERNS = (
    re.compile(r"subtitles by the amara\.org community[.!]?", re.IGNORECASE),
    re.compile(r"thanks? (you )?for watching[.!]?", re.IGNORECASE),
    re.compile(r"please (like and )?subscribe[.!]?", re.IGNORECASE),
)

# A request ending with one of these words is not finished, whatever the silence: hesitations,
# conjunctions, prepositions, articles, possessives, subject pronouns, auxiliaries. Not the
# object pronouns: « close it », « open them » are finished.
UNFINISHED_ENDINGS = frozenset(
    """um umm uh uhm er erm hmm and or but so then because if when while than that which who
    whose of the a an to for with without on in into onto at by from about as like my your his
    her its our their this these those i you he she we they is are was were be will would can
    could should shall must do does very more less""".split()  # noqa: SIM905
)

# Words said before « never mind » at the end of a request (« …no, actually, never mind »)
CANCEL_LEAD_INS = ("no", "well", "ah", "oh", "uh", "um", "actually", "in fact", "finally", "ok", "okay",
                   "so", "but", "wait", "hold on", "anyway", "oh well")  # fmt: skip

# Answers to a spoken confirmation: a yes must hold nothing else (courtesy words aside); a no
# anywhere refuses (« yes… wait, no », « yes, but not that one »)
YES_ANSWERS = ("yes", "yeah", "yep", "yup", "sure", "ok", "okay", "go ahead", "go on", "do it",
               "confirm", "i confirm", "confirmed", "of course", "absolutely", "exactly", "right",
               "all right", "alright", "please do", "continue", "yes please", "sure thing")  # fmt: skip
NO_ANSWERS = ("no", "nope", "never mind", "nevermind", "cancel", "abort", "stop", "wait", "don't",
              "do not", "not", "never", "forget it")  # fmt: skip

# Cheat sheet (help.py). Phrases are taken from the lists above and below (tests check they
# are recognized); keywords match « how do I <…> ? » (see HelpEntry).
_DICTATION, _REQUESTS, _KEYS = "Dictation", "Requests", "Keys"
_MACROS, _QUICK = "Macros", "Quick commands"  # _QUICK: as quick_title, the provided ones follow
_DELETE = "delet|eras|remov|correct|undo|scratch"
HELP_ENTRIES = (
    HelpEntry(_DICTATION, "{name}, dictation", "types what you say",
              "dictat|note ; start|begin|launch|activ|mode|turn + writ|typ|dictat"),
    HelpEntry(_DICTATION, "{name}, I'm done", "ends it, the current sentence typed",
              "end|finish|stop|quit|leav|exit|clos|done + dictat|writ|typ|note ; leav|quit|exit + mode",
              dictation=True),
    HelpEntry(_DICTATION, "{name}, delete the last word", "deletes the last word typed",
              f"{_DELETE} + word", dictation=True),
    HelpEntry(_DICTATION, "{name}, delete the sentence", "deletes the last sentence",
              f"{_DELETE} + sentenc", dictation=True),
    HelpEntry(_DICTATION, "{name}, never mind", "stops without typing the current sentence",
              "abandon|drop|forget|discard|cancel + dictat|current|everyth ; stop + without + typ|writ",
              dictation=True),
    HelpEntry(_DICTATION, "{name}, undo", "takes back the last piece typed",
              f"{_DELETE} + last|piece|typed|text|dictat|just",
              dictation=True),
    HelpEntry(_DICTATION, "{name}, spoken punctuation", "« comma », « period »… said",
              "punctuat + spok|say|said|voic|manual|dictat", dictation=True),
    HelpEntry(_DICTATION, "{name}, automatic punctuation", "punctuation added by itself",
              "punctuat + auto|itself", dictation=True),
    HelpEntry(_DICTATION, "Comma, period, new line…", "with spoken punctuation",
              "comma|period|line|quot|parenthes|dash|question|exclamat|paragraph|punctuat|full stop",
              answer="With spoken punctuation, say the sign: comma, period, new line, open quotes.",
              dictation=True),
    HelpEntry(_REQUESTS, "{name}, … your request", "e.g. « {name}, open the browser »",
              "talk|speak|call|wake|ask|request",
              answer="Say my name, then your request. For example: {name}, what time is it?"),
    HelpEntry(_REQUESTS, "{name}, never mind", "stops the request or the reading",
              "stop|cancel|abort|interrupt|cut + request|read|talk|speak|answer|search|voic ; quiet|shut",
              answer="Say: {name}, never mind. Pressing {dictation_key} also stops the reading."),
    HelpEntry(_REQUESTS, "Yes · No", "answers a confirmation",
              "confirm|accept|allow|authoriz|valid|refus|declin",
              answer="When I ask for a confirmation, just answer yes or no."),
    HelpEntry(_REQUESTS, "{name}, new conversation", "forgets the previous exchanges",
              "forget|new|restart|reset|start|clear|" + _DELETE
              + " + conversation|discussion|exchang|history"),
    HelpEntry(_REQUESTS, "{name}, stop listening", "closes the microphone",
              "stop|cut|clos|turn|disabl|paus|mute|don't + listen|micro|hear"),
    HelpEntry(_REQUESTS, "Start listening", "with the command key",
              "start|resum|reactiv|reopen|restart|turn|open|enabl + listen|micro",
              answer="Hold {command_key} and say: start listening. "
              "Or tick listening in the icon's menu.", needs="command_key"),
    HelpEntry(_REQUESTS, "{name}, help", "opens this cheat sheet",
              "help ; command + list|all|see|show|open|display",
              answer="Say: {name}, help. Or ask me: how do I, followed by what you want to do.",
              dictation=True),
    HelpEntry(_REQUESTS, "{name}, how do I… ?", "finds the command"),
    HelpEntry(_MACROS, "When I say « … », do …", "makes a macro: your steps, done again on a word",
              "macro + creat|make|defin|add|new|writ|program|prepar|record",
              answer="Say for example: when I say prepare the lab, create the folder lab and open the "
              "assignment. Or, right after a request: remember that as a macro called prepare the lab.",
              needs="macros"),
    HelpEntry(_MACROS, "… if the page shows « … », do …, otherwise …", "in a macro: steps under a condition",
              "macro + condition|otherwise|else",
              answer="When making the macro, say the condition with if and otherwise: for example, open the "
              "page, if it shows a new message tell me, otherwise close it.", needs="macros"),
    HelpEntry(_MACROS, "Remember that as a macro « … »", "the request just made",
              "macro + remember|memoriz|sav|keep|record|again|previous|last|just",
              answer="Right after a request, say: remember that as a macro called, "
              "followed by the sentence that will start it.", needs="macros"),
    HelpEntry(_MACROS, "« prepare lab 3 »", "runs the macro; 3: what changes",
              "macro + run|start|launch|execut|use|call|paramet",
              answer="Just say the macro's sentence, followed by what changes: "
              "for example, prepare lab 3.", needs="macros"),
    HelpEntry(_MACROS, "List my macros", "and the quick commands",
              "macro + list|see|which|what|show|display|know|availab",
              answer="Say: list my macros. They are also in this cheat sheet.", needs="macros"),
    HelpEntry(_MACROS, "Delete the macro « … »", "or the quick command « … »",
              f"macro|quick + {_DELETE}|forget", needs="macros"),
    HelpEntry(_MACROS, "Icon menu › Macros…", "review, rename or delete them",
              "macro|quick + modif|chang|renam|edit|window|menu",
              answer="Open Macros… in the icon's menu: you can change, rename or delete your macros "
              "and quick commands there.", needs="macros"),
    HelpEntry(_QUICK, "Remember that as a quick command « … »", "does the same actions again at once",
              "command + quick|direct|immediat|instant",
              answer="Right after a request, say: remember that as a quick command called, followed by "
              "the sentence. Or: when I say music, open YouTube directly.",
              needs="quick"),
    HelpEntry(_KEYS, "{dictation_key} held", "dictation: speak, then release",
              "key|keyboard|shortcut|button + dictat|writ|typ",
              answer="Hold {dictation_key} while you speak, then release it."),
    HelpEntry(_KEYS, "{dictation_key} twice", "continuous dictation, one press stops it",
              "continu|double|twice|two + dictat|writ|typ|key",
              answer="Press {dictation_key} twice: the dictation goes on until the next press."),
    HelpEntry(_KEYS, "{command_key} held", "a request to the assistant",
              "key|keyboard|shortcut|button + request|command|ask|talk|speak",
              answer="Hold {command_key} while you speak, then release it.",
              needs="command_key"),
    HelpEntry(_KEYS, "{dictation_key} or {command_key}", "a press stops the reading of an answer"),
    HelpEntry(_KEYS, "Delete the sentence, undo…", "with the key: without the name"),
)  # fmt: skip

HELP_CAPABILITIES = (
    HelpCapability("files", ("Find the PDFs received this week", "Open the Documents folder",
                             "Create the folder lab 3 and copy the template into it",
                             "Move the draft file to the trash"),
                   ("search_files", "open_path", "create_folder", "copy_path", "move_path", "trash_path")),
    HelpCapability("documents", ("Summarize the report", "Fix the spelling mistakes in the report",
                                 "Make a PDF of the report"),
                   ("read_document", "save_corrected_copy", "export_pdf")),
    HelpCapability("applications", ("Open the browser", "Open the website project",
                                    "Use Chromium as the browser"),
                   ("launch_app", "open_project", "set_default_app")),
    HelpCapability("windows", ("What is the open document about?", "Click on Send",
                               "Switch to the Firefox window"),
                   ("read_window", "act", "focus_window")),
    HelpCapability("pointing at the screen", ("Show the numbers", "Click 12", "Open 12",
                                              "Hide the numbers"), ("show_numbers",)),
    HelpCapability("selection", ("Translate the selection into French", "Fix the mistakes in the selection",
                                 "Copy your answer to the clipboard"),
                   ("get_selection", "replace_selection", "copy_to_clipboard")),
    HelpCapability("mail", ("Did I get any mail today?", "Read me the last mail from Paul",
                            "Reply to this mail", "Write a mail to Paul"),
                   ("list_emails", "read_email", "reply_email", "compose_email")),
    HelpCapability("web", ("What will the weather be like tomorrow?", "Open YouTube"),
                   ("web_search", "open_url")),
    HelpCapability("computer", ("How much space is left on the disk?",
                                "Which program is slowing the computer down?", "Is the internet working?",
                                "Close Firefox, it is not responding"),
                   ("disk_usage", "system_status", "list_processes", "network_status", "signal_process")),
    HelpCapability("session", ("Turn up the volume", "Lock the screen", "Shut down the computer in an hour",
                               "Keep the computer awake during the film"),
                   ("volume", "lock_screen", "power_action", "keep_awake")),
    HelpCapability("reminders", ("Remind me in 10 minutes to take the cake out",
                                 "Tell me about every new mail",
                                 "Every day at 9, check my mail", "Which tasks are planned?",
                                 "Cancel task 2"),
                   ("schedule_reminder", "schedule_tool", "list_tasks", "cancel_task")),
    HelpCapability("programming", ("Ask Claude to fix this bug", "How is Claude doing?",
                                   "Ask it to add a test too", "Stop Claude"),
                   ("delegate_work",)),
    HelpCapability("settings", ("Answer me in writing", "Change your voice",
                                "Translate my dictation into Spanish", "What are your settings?"),
                   ("set_speech", "set_voice", "set_dictation_translation", "assistant_settings")),
)  # fmt: skip

HELP_REQUESTS = (
    "help", "help me", "i need help", "cheat sheet", "the cheat sheet", "open the cheat sheet",
    "show the cheat sheet", "open help", "show help", "show me the help", "what can i say",
    "what can i tell you", "what can i say to you", "what are the commands", "what are your commands",
    "which commands", "the commands", "list of commands", "the list of commands",
    "give me the list of commands", "show me the commands", "show the commands", "list the commands",
    "what can you do", "what do you know how to do", "how does it work", "how do you work",
)  # fmt: skip
# The longest first is not needed: help.py sorts them.
HELP_LEAD_INS = (
    "how", "how do i", "how can i", "how should i", "how do you", "how does one", "what is the command",
    "what's the command", "which command", "what command", "what is the word", "what are the words",
    "what word", "what do i say", "what should i say", "what must i say", "what do i have to say",
    "tell me how", "explain how", "remind me how", "can you tell me how", "i'd like to know how",
    "i would like to know how", "i don't remember how", "i forgot how", "i've forgotten how",
)  # fmt: skip
HELP_FILLERS = _words(
    """do does i you one can could should must to get make have has say for the a an me it is
    ask"""
)

# Quick paths (agent/quick.py): frequent requests done at once, without the model. Folded
# words (no accents); the folder patterns come before the application ones (« open the folder
# X » is never an application).
_OPENV = "open|show"
_LAUNCH = "open|launch|start|run"
_SOUND = "(the sound|the volume|the audio|sound|volume)"
_COMPUTER = "the computer|my computer|the pc|my pc|the machine|my machine"
_NUMBER = "[number] {number}"


def _number_words() -> dict[str, int]:
    """1 to 999, folded, hyphens as spaces: « twenty one », « a hundred and five »."""
    units = ("", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
             "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
             "nineteen")  # fmt: skip
    small = {word: n for n, word in enumerate(units) if word}
    tens = ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
    for ten, word in enumerate(tens, 2):
        small[word] = 10 * ten
        small |= {f"{word} {units[n]}": 10 * ten + n for n in range(1, 10)}
    words = dict(small)
    for n in range(1, 10):
        for hundred in (f"{units[n]} hundred", *(("a hundred", "hundred") if n == 1 else ())):
            words[hundred] = 100 * n
            for word, value in small.items():
                words[f"{hundred} {word}"] = words[f"{hundred} and {word}"] = 100 * n + value
    return words


QUICK_PHRASES = (
    QuickPhrase(("what time is it", "what's the time", "what is the time", "tell me the time",
                 "do you have the time", "what time is it now", "the time"),
                "time", example="What time is it?"),
    QuickPhrase(("what day is it", "what day is it today", "what's the date", "what is the date",
                 "what's today's date", "what is today's date", "what date is it", "what's the date today",
                 "what is the date today", "what day is today", "what's the day today"),
                "date", example="What day is it?"),
    QuickPhrase(("lock [the screen|my screen|the session|my session|" + _COMPUTER + "]",),
                "tool", "lock_screen", {}, "Screen locked.", example="Lock the screen"),
    QuickPhrase(("mute [the sound|the volume|the audio|the computer]", "turn off the (sound|volume|audio)",
                 "turn the (sound|volume|audio) off", "sound off"),
                "tool", "volume", {"action": "mute"}, "Sound muted.", example="Mute the sound"),
    QuickPhrase(("unmute [the sound|the volume|the audio|the computer]", "turn on the (sound|volume|audio)",
                 "turn the (sound|volume|audio) back on", "turn the (sound|volume|audio) on", "sound on"),
                "tool", "volume", {"action": "unmute"}, "Sound back on.", example="Unmute the sound"),
    QuickPhrase(("turn up " + _SOUND, "turn " + _SOUND + " up", "volume up", "louder", "speak louder",
                 "increase|raise " + _SOUND),
                "tool", "volume", {"action": "up"}, "Volume up.", example="Turn up the volume"),
    QuickPhrase(("turn down " + _SOUND, "turn " + _SOUND + " down", "volume down", "quieter",
                 "speak more quietly", "speak softer", "decrease|lower " + _SOUND),
                "tool", "volume", {"action": "down"}, "Volume down.", example="Turn down the volume"),
    QuickPhrase(("put (" + _COMPUTER + ") to sleep", "suspend [" + _COMPUTER + "]",
                 "sleep mode", "go to sleep"),
                "tool", "power_action", {"action": "suspend"}, "I'm putting the computer to sleep.",
                example="Put the computer to sleep"),
    QuickPhrase(("show|display|put [the|all the] numbers [on the screen|on screen|on the buttons]",),
                "tool", "show_numbers", {}, "Here are the numbers.", example="Show the numbers"),
    QuickPhrase(("hide|remove|clear|close [the|those|these] numbers",),
                "tool", "hide_numbers", {}, "Numbers hidden.", example="Hide the numbers"),
    QuickPhrase((f"click|press|tap [on] [the] {_NUMBER}", f"select|choose [the] {_NUMBER}"),
                "number", "click_number", {}, "Clicking {name}.", example="Click 12"),
    QuickPhrase((f"{_OPENV} [the] {_NUMBER}", f"double click [on] [the] {_NUMBER}"),
                "number", "click_number", {"action": "ouvrir"}, "Opening {name}.",
                example="Open 12"),
    QuickPhrase((f"{_OPENV}|{_LAUNCH} [the|my] folder {{folder}}",
                 f"{_OPENV}|{_LAUNCH} [the|my] {{folder}} folder",
                 "go to [the|my] folder {folder}", "go to [the|my] {folder} folder",
                 f"{_OPENV} my {{folder}}"),
                "folder", answer="Opening {name}.", example="Open the Documents folder"),
    QuickPhrase((f"{_LAUNCH} [the application|the app|the program] {{application}}",),
                "app", answer="Starting {name}.", example="Open the browser, start Writer"),
    QuickPhrase(("close|quit|exit [the application|the app|the program|the window] {window}",),
                "close", answer="Closing {name}.", example="Close the file manager"),
)  # fmt: skip
QUICK_LEAD_INS = (
    "can you", "could you", "would you", "will you", "would you please", "could you please",
    "can you please", "i want you to", "i'd like you to", "i would like you to", "i need you to",
    "please", "ok", "okay", "so", "well", "um", "uh", "and", "yes", "now", "just",
)  # fmt: skip
# Words in a hole sending the request to the model: something more is asked
# (« open Firefox on the weather », « close Writer in 10 minutes », « start Writer and write… »).
QUICK_STOPS = _words(
    """and then on with in for which that who when if but after before at to into during until
    this these those it all every each its their his her"""
)


def _time(hour: int, minute: int) -> str:
    """« 3:05 PM », « 10 AM »."""
    suffix = "AM" if hour < 12 else "PM"
    hour12 = hour % 12 or 12
    return f"{hour12}:{minute:02d} {suffix}" if minute else f"{hour12} {suffix}"


WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December")  # fmt: skip


def _date(weekday: int, day: int, month: int, year: int) -> str:
    """« Wednesday, December 16, 2026 »."""
    return f"{WEEKDAYS[weekday]}, {MONTHS[month - 1]} {day}, {year}"


RULES = LanguageRules(
    code="en",
    dictee_style=DICTEE_STYLE,
    command_style="Open the folder workspace slash projects slash invoices.",
    name_confirm_prompt="Okay, that's done. {name}, open the Documents folder.",
    name_check_prompts=("Okay, that's done. {name}, what time is it?", "There. {name}, turn the volume up."),
    path_separators=("slash", "forward slash"),
    symbols=SYMBOLS,
    spacing=SPACING,
    edit_commands=EDIT_COMMANDS,
    voice_commands=VOICE_COMMANDS,
    hallucinations=HALLUCINATIONS,
    hallucination_patterns=HALLUCINATION_PATTERNS,
    fillers=frozenset({"um", "umm", "uh", "uhm", "er", "erm", "hmm", "mmh"}),
    noun_adjectives=NOUN_ADJECTIVES,
    stop_listening=(
        "stop listening",
        "stop listening to me",
        "don't listen",
        "don't listen to me",
        "close the microphone",
        "turn off the microphone",
        "mute the microphone",
        "microphone off",
    ),
    resume_listening=(
        "start listening",
        "start listening again",
        "resume listening",
        "listen to me",
        "you can listen",
        "you can listen to me",
        "open the microphone",
        "turn on the microphone",
        "microphone on",
    ),
    politeness=("please", "thank you", "thanks", "now"),
    stopped_listening="OK, I'm no longer listening.",
    not_understood="I didn't understand. Could you say it again?",
    request_too_long="That request was too long: I didn't send it.",
    unfinished_endings=UNFINISHED_ENDINGS,
    natural_endings=("please", "thank you", "thanks", "go ahead"),
    cancel_phrases=(
        "never mind",
        "nevermind",
        "forget it",
        "forget about it",
        "forget that",
        "cancel",
        "cancel that",
        "cancel it",
        "cancel everything",
        "stop",
        "stop it",
        "stop that",
        "abort",
        "be quiet",
        "quiet",
        "shut up",
        "stop searching",
    ),
    cancel_lead_ins=CANCEL_LEAD_INS,
    cancelled="OK.",
    yes_answers=YES_ANSWERS,
    no_answers=NO_ANSWERS,
    answer_prompt="Yes. No. Go ahead. Okay. Never mind.",
    confirm_question="{action} needs your permission. May I go on?",
    fallback_question="The main model is not answering, the fallback model is asking. {question}",
    plan_question="I will {plan}. May I go ahead?",
    plan_need_question="To go on, I must {need}, for: {plan}. Shall I do the whole plan?",
    macro_question="Shall I run the macro “{name}”{values}?",
    macro_save_question="I'm saving the macro “{name}”: {plan}. All right?",
    macro_replace_question="I'm replacing the macro “{name}” with: {plan}. All right?",
    macro_delete_question="I'm deleting the macro “{name}”. All right?",
    click_question="{action}: to allow it, click Allow in the window. Or say no.",
    click_needed="I can't take a spoken yes for this: click Allow in the window, or say no.",
    confirm_again="Sorry, I didn't get that: yes or no?",
    confirm_not_understood="I didn't understand, so I won't do it.",
    confirm_nothing_heard="I didn't hear anything, so I'm not doing it. You can answer in the window.",
    dictation_start=(
        "dictation",
        "dictate",
        "dictation mode",
        "start dictation",
        "start dictating",
        "start a dictation",
        "take notes",
        "take a note",
        "take note",
        "note taking mode",
    ),
    dictation_end=(
        "i'm done",
        "i am done",
        "i'm finished",
        "i am finished",
        "that's it",
        "that's all",
        "end of dictation",
        "end dictation",
        "end the dictation",
        "stop dictation",
        "stop the dictation",
        "finish dictation",
        "finish the dictation",
        "dictation over",
        "end of notes",
        "done",
        "finished",
    ),
    # Not « undo »: during a dictation, it takes back the last piece typed (as with the key).
    dictation_cancel=(
        "never mind",
        "nevermind",
        "forget it",
        "forget that",
        "stop",
        "stop it",
    ),
    dictation_finished="Dictation finished.",
    agent_dictation_intro="I'm listening. Say “{name}, I'm done” when you have finished.",
    help_requests=HELP_REQUESTS,
    help_lead_ins=HELP_LEAD_INS,
    help_fillers=HELP_FILLERS,
    help_entries=HELP_ENTRIES,
    help_capabilities=HELP_CAPABILITIES,
    help_opened="Here is the cheat sheet.",
    help_in_dictation=(
        "To finish: {name}, I'm done. To delete: {name}, delete the last word, or delete the "
        "sentence. To drop everything: {name}, never mind."
    ),
    help_capabilities_title="What I can do",
    help_say="Say: {phrase}.",
    quick_phrases=QUICK_PHRASES,
    bare_commands=(BareCommand(("scroll up",), "pageup"), BareCommand(("scroll down",), "pagedown")),
    quick_lead_ins=QUICK_LEAD_INS,
    quick_courtesy=("please", "thank you", "thanks", "now", "quickly", "for me"),
    quick_pronoun_prefixes=(),
    quick_pronouns=("me",),
    quick_stops=QUICK_STOPS,
    quick_articles=("the", "my", "a", "an"),
    quick_home_words=frozenset({"home", "personal", "user"}),
    quick_home_name="the home folder",
    quick_time="It is {time}.",
    quick_date="Today is {date}.",
    number_words=_number_words(),
    spoken_time=_time,
    spoken_date=_date,
    quick_refused="All right, I won't.",
    quick_denied="I am not allowed to {action}: it is forbidden in the permissions.",
    quick_failed="That did not work: {error}",
    quick_save_question="I'm saving the quick command “{name}”: {plan}. All right?",
    quick_replace_question="I'm replacing the quick command “{name}” with: {plan}. All right?",
    quick_delete_question="I'm deleting the quick command “{name}”. All right?",
    quick_title=_QUICK,
    quick_explain="done at once, without the model",
    quick_own_explain="your own quick command",
    macro_own_explain="your own macro",
)

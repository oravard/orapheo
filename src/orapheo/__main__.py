"""Command-line entry point: ``orapheo`` (or ``python -m orapheo``).

Command-line front-end and development tools; ``orapheo tray`` is the desktop application.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

from orapheo.config import Config, load_config
from orapheo.version import version_label


def wait_for_exit() -> None:
    """Block until Ctrl+C or SIGTERM. Repeated signals are harmless."""
    done = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: done.set())
    while not done.wait(0.5):  # periodic wake-up keeps signal handling responsive
        pass


def _load(args: argparse.Namespace) -> Config:
    config = load_config(args.config)
    if getattr(args, "engine", None):
        config.stt.engine = args.engine
    return config


def ask_in_terminal(action) -> str:
    """Ask about an action needing a confirmation; without a terminal, refuse."""
    if not sys.stdin.isatty():
        return "no"
    question = (
        f"  ⚠ {action.model} veut utiliser {action.tool} (action à risque).\n"
        "    Autoriser ? [o]ui / [s]ession (ne plus demander) / [N]on : "
    )
    try:
        answer = input(question).strip().lower()
    except EOFError:
        return "no"
    return {"o": "yes", "oui": "yes", "s": "session", "session": "session"}.get(answer, "no")


def show_agent_event(kind: str, action) -> None:
    import json

    if kind == "tool":
        print(f"→ {action.tool} {json.dumps(action.arguments, ensure_ascii=False)}", flush=True)
    else:
        mark = "←" if action.ok else "✗"
        print(f"  {mark} {action.result}  ({action.duration_s:.2f}s, {action.decision})", flush=True)


def cmd_run(args: argparse.Namespace) -> int:
    from orapheo.install import startup_problem

    if problem := startup_problem():
        print(problem, file=sys.stderr)
        return 1

    from concurrent.futures import Future

    from orapheo.dictation.pipeline import Stage, Status
    from orapheo.dictation.service import DictationService
    from orapheo.instance import acquire_instance_lock, running_pid

    if not acquire_instance_lock():
        print(f"Orapheo est déjà lancé (processus {running_pid() or '?'}).", file=sys.stderr)
        return 1
    config = _load(args)

    def show(s: Status) -> None:
        if s.raw and args.verbose:
            print(f"  brut : {s.raw}", flush=True)
        if s.stage is Stage.LISTENING:
            if s.wake:
                print(f"● « {config.wake.name} » entendu : écoute de la demande…", flush=True)
            else:
                print("● écoute (commande)…" if s.command else "● écoute…", flush=True)
        elif s.stage is Stage.FOLLOW_UP:
            print("… une demande peut suivre sans le prénom", flush=True)
        elif s.stage is Stage.DICTATING:
            if s.text or s.deleted:
                erased = f" ⌫{s.deleted}" if s.deleted else ""
                print(f"✎{erased} {s.text!r}", flush=True)
            if s.message:
                print(f"✎ {s.message}", flush=True)
        elif s.stage in (Stage.STANDBY, Stage.SLEEP):
            print(f"◌ {s.message}" if s.message else "◌ veille", flush=True)
        elif s.stage is Stage.CANCELLED:
            print("✗ annulé", flush=True)
        elif s.stage is Stage.NO_SPEECH:
            print(f"∅ aucune parole détectée ({s.audio_s:.1f}s capturées)", flush=True)
        elif s.stage is Stage.TYPED:
            erased = f" ⌫{s.deleted}" if s.deleted else ""
            timing = f"{s.latency_s:.2f}s (parole {s.speech_s:.1f}s / capture {s.audio_s:.1f}s)"
            print(f"✓ {timing}{erased} : {s.text!r}", flush=True)
            if args.verbose:
                stages = (
                    f"VAD {s.vad_s * 1000:.0f} ms · transcription {s.stt_s:.2f}s · saisie {s.type_s:.2f}s"
                )
                print(f"  {stages}", flush=True)
            if s.message:
                print(f"⚙ {s.message}", flush=True)
        elif s.stage is Stage.COMMAND:
            print(f"⚙ {s.text}", flush=True)
        elif s.stage is Stage.REQUEST:
            print(f"? « {s.text} »  (transcription {s.stt_s:.2f}s)", flush=True)
        elif s.stage is Stage.RETRACTED:
            print(f"↩ « {s.text} » {s.message or 'repris : la demande continue'}", flush=True)
        elif s.stage is Stage.ANSWER:
            print(f"{s.message}\n  [{s.latency_s:.1f}s]", flush=True)
        elif s.stage is Stage.ERROR:
            print(f"⚠ erreur : {s.error}", flush=True)

    def confirm(request: str, action, tool) -> Future:
        future: Future = Future()

        def ask() -> None:
            answer = ask_in_terminal(action)
            if not future.done():
                future.set_result(answer)

        threading.Thread(target=ask, name="confirm", daemon=True).start()
        return future

    service = DictationService(config, show, confirm=confirm, on_agent_event=show_agent_event)
    print("Chargement du moteur…", flush=True)
    t = time.perf_counter()
    service.load()
    print(f"Prêt en {time.perf_counter() - t:.1f}s.", flush=True)
    service.start()
    keys = config.hotkey
    commands = f", {keys.command_key} pour une commande" if keys.command_key else ""
    print(f"Maintenir {keys.dictation_key} pour dicter{commands} ; Ctrl+C pour quitter.", flush=True)
    if service.wake_active:
        print(f"Mains libres : dites « {config.wake.name} » suivi de la demande.", flush=True)
    try:
        wait_for_exit()
    finally:
        service.stop()
    print("Arrêt.")
    return 0


def cmd_tray(args: argparse.Namespace) -> int:
    from orapheo import update_install

    if update_install.trial_failure():
        print(
            f"{update_install.TRIAL_FAILURE_ENV}: stopped for a trial of the update rollback", file=sys.stderr
        )
        return 3
    from orapheo.ui.tray import run

    return run(args.config)


def cmd_wizard(args: argparse.Namespace) -> int:
    from orapheo.ui.wizard import run

    return run(args.config)


def cmd_transcribe(args: argparse.Namespace) -> int:
    from orapheo.audio import read_wav
    from orapheo.dictation.service import make_formatter
    from orapheo.dictation.vad import trim_silence
    from orapheo.stt import create_engine

    config = _load(args)
    if args.punctuation:
        config.dictation.punctuation = args.punctuation
    translator = None
    if args.translate and args.translate != config.language:
        from orapheo.dictation.translate import Translator

        translator = Translator(config, args.translate)
    engine = create_engine(config)
    t = time.perf_counter()
    engine.load()
    print(f"[{engine.name}] prêt en {time.perf_counter() - t:.1f}s", file=sys.stderr)
    for path in args.files:
        formatter = make_formatter(config)  # each file is a separate dictation context
        if translator is not None:
            formatter.translate, formatter.translate_to = translator, translator.target
        prompt = args.prompt if args.prompt is not None else formatter.prompt
        audio = read_wav(path)
        t = time.perf_counter()
        if not args.no_vad:
            audio = trim_silence(audio)
        text = engine.transcribe(audio, prompt=prompt or None)
        if not args.raw and args.prompt is None and formatter.leading_mode_switch(text):
            text = engine.transcribe(audio, prompt=formatter.prompt)
        if not args.raw:
            text = formatter.format(text).text.rstrip(" ")
        print(f"{path.name}\t{time.perf_counter() - t:.2f}s\t{text!r}")
    if translator is not None:
        translator.close()
    return 0


def cmd_setup(args: argparse.Namespace) -> int:
    from orapheo import install
    from orapheo.translations import tr

    config = _load(args)  # its language: the messages below
    if args.remove:
        removed = install.uninstall()
        for path in removed:
            print(tr("supprimé : {path}").format(path=path))
        if not removed:
            print(tr("Rien à supprimer."))
        print(tr("Pour retirer le programme lui-même : uv tool uninstall orapheo"))
        return 0

    if not args.check_only:
        exe = install.orapheo_executable()
        if ".venv" in exe.parts:
            print(tr("Attention : {exe} est un environnement de développement (uv run).").format(exe=exe))
            print(tr("Pour une installation durable : uv tool install '.[cuda]' puis orapheo setup.") + "\n")
        print(tr("Intégration au bureau :"))
        for path in install.install(exe, autostart=not args.no_autostart):
            print(f"  ✓ {path}")
        if args.no_autostart:
            print("  " + tr("(pas de démarrage automatique avec la session)"))
        print()

    print(tr("Vérification du système :"))
    blocking = False
    for check in install.check_system(config):
        mark = "✓" if check.ok else ("✗" if check.required else "!")
        print(f"  {mark} {check.name}" + (f" : {check.detail}" if check.detail else ""))
        if check.fix:  # how to fix, or a recommendation when ok
            print("    " + check.fix.replace("\n", "\n    "))
        blocking |= check.required and not check.ok
    if blocking:
        print("\n" + tr("À corriger avant de lancer Orapheo (✗ ci-dessus)."))
        return 1
    if not args.check_only:
        menu = tr("le menu Démarrer") if install.WINDOWS else tr("le menu des applications")
        print("\n" + tr("Prêt : Orapheo est dans {menu} (ou : orapheo tray).").format(menu=menu))
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    from orapheo.dictation.timings import default_log_path, read_log, summarize

    path = args.file or default_log_path()
    rows = read_log(path)
    if not rows:
        print(f"Aucune dictée enregistrée dans {path}")
        return 0
    print(f"{len(rows)} dictées ({rows[0]['time'][:10]} → {rows[-1]['time'][:10]}), {path}")
    print("Médianes par étape ; p90 : 90 % des dictées sont plus rapides.\n")
    header = f"{'moteur':<28} {'parole':<7} {'nb':>4} {'VAD':>7} {'transcr.':>8}"
    header += f" {'saisie':>7} {'total':>7} {'p90':>7}"
    print(header)
    print("-" * len(header))
    for s in summarize(rows):
        m = s.median
        print(
            f"{s.engine:<28} {s.speech:<7} {s.count:>4} {m['vad_s'] * 1000:>5.0f}ms"
            f" {m['stt_s']:>7.2f}s {m['type_s']:>6.2f}s {m['latency_s']:>6.2f}s {s.p90_latency:>6.2f}s"
        )
    return 0


def cmd_ask_service(request: str) -> int:
    """The command handled by the running service (control.py): its progress, then its answer."""
    from orapheo.control import send

    try:
        for event in send(request):
            kind = event.get("event")
            if kind == "status" and event.get("message"):
                print(f"… {event['message']}", file=sys.stderr, flush=True)
            elif kind == "question":
                print(f"? {event['text']}", file=sys.stderr, flush=True)
            elif kind == "answer":
                if event.get("answer"):
                    print(event["answer"], flush=True)
                if event.get("error"):
                    print(f"⚠ {event['error']}", file=sys.stderr)
                    return 1
                return 0
    except ConnectionError as exc:
        print(f"⚠ {exc}", file=sys.stderr)
        return 2
    print("⚠ le service n'a pas répondu jusqu'au bout", file=sys.stderr)
    return 1


def cmd_ask(args: argparse.Namespace) -> int:
    import asyncio

    if args.service:
        return cmd_ask_service(args.request)

    from orapheo.agent import Action, open_agent

    config = load_config(args.config)
    if args.model:
        config.llm.models = args.model
    show = show_agent_event

    async def confirm(action: Action, tool) -> str:
        return await asyncio.to_thread(ask_in_terminal, action)

    async def main() -> int:
        t = time.perf_counter()
        async with open_agent(config, confirm=confirm) as agent:
            tools = ", ".join(tool.name for tool in agent.hub.tools) or "aucun"
            print(f"Outils : {tools} (prêts en {time.perf_counter() - t:.1f}s)", file=sys.stderr)
            result = await agent.run(args.request, on_event=show)
        if result.answer:
            print(result.answer, flush=True)
        models = ", ".join(dict.fromkeys(result.models)) or "-"
        print(f"[{result.duration_s:.1f}s, {result.turns} échange(s), {models}]", file=sys.stderr)
        if result.error:
            print(f"⚠ {result.error}", file=sys.stderr)
            return 1
        return 0

    return asyncio.run(main())


def cmd_journal(args: argparse.Namespace) -> int:
    from orapheo.agent.journal import (
        DECISION_LABELS,
        application_of,
        default_journal_path,
        describe_action,
        describe_tokens,
        heard_differently,
        read_journal,
        short_model,
        token_stats,
    )

    if args.stats:
        records = read_journal()
        if args.days:  # the tools offered change over time: the last days compare better
            from datetime import datetime, timedelta

            since = (datetime.now().date() - timedelta(days=args.days - 1)).isoformat()
            records = [r for r in records if r.get("time", "") >= since]
        print("\n".join(token_stats(records)))
        print(f"\n({default_journal_path()})")
        from orapheo.wake.trace import default_trace_path, read_trace, wake_stats

        wake = read_trace()
        if args.days:
            wake = [r for r in wake if r.get("time", "") >= since]
        print()
        print("\n".join(wake_stats(wake)))
        print(f"\n({default_trace_path()})")
        return 0
    records = read_journal(limit=args.n)
    if not records:
        print(f"Journal vide ({default_journal_path()})")
        return 0
    for r in reversed(records):  # oldest first, the latest at the bottom of the terminal
        models = r.get("models") or []
        names = ", ".join(short_model(m) for m in models) or "-"
        print(
            f"\n{r['time'].replace('T', ' ')}  « {r['request']} »  [{names}, {r.get('duration_s', 0):.1f}s]"
        )
        turns = r.get("llm_s") or []
        if turns and max(turns) >= 10:  # slow model: show where the time went
            print("  ⏱ temps de réponse du modèle : " + ", ".join(f"{t:.1f}s" for t in turns))
        if tokens := describe_tokens(r):
            print(f"  🔢 {tokens}")
        if apps := r.get("apps"):
            print(f"  🧩 outils d'application offerts : {', '.join(apps)}")
        if heard := heard_differently(r):
            print(f"  🎤 entendu : {heard}")
        if context := r.get("context"):
            print(f"  ↩ avec les {context} demande(s) précédente(s)")
        for failure in r.get("fallbacks") or []:
            print(f"  ↺ repli, en échec : {failure}")
        for a in r.get("actions") or []:
            mark = "✓" if a.get("ok") else "✗"
            decision = a.get("decision", "")
            how = f"  ({DECISION_LABELS[decision]})" if decision in ("auto", "confirmed", "session") else ""
            who = f"  [{short_model(a.get('model', ''))}]" if len(models) > 1 else ""
            app = f"  🧩 {application}" if (application := application_of(a, r)) else ""
            print(f"  {mark} {describe_action(a)}{how}{who}{app}")
        if r.get("answer"):
            print(f"  → {r['answer']}")
        if r.get("error"):
            print(f"  ⚠ {r['error']}")
    print(f"\n({default_journal_path()})")
    return 0


def cmd_say(args: argparse.Namespace) -> int:
    from orapheo.tts import create_speaker
    from orapheo.tts.fr import speakable

    config = load_config(args.config)
    if args.voice:
        config.tts.voice = args.voice
    if args.signal_db is not None:
        config.tts.wake_signal_db = args.signal_db
    if args.signal_hz is not None:
        config.tts.wake_signal_hz = args.signal_hz
    spoken = speakable(args.text) if config.language == "fr" else args.text
    print(f"Lu : {spoken}")
    speaker = create_speaker(config)
    speaker.start()
    speaker.ready.wait()
    if speaker.error:
        print(f"Erreur : {speaker.error}", file=sys.stderr)
        return 1
    if args.wake > 0:  # as for a request: the output (and the speakers) woken up beforehand
        speaker.wake_output()
        time.sleep(args.wake)
    speaker.say(args.text)
    deadline = time.monotonic() + 15  # online voice failing: the local one is loaded, then reads
    while not speaker.speaking and time.monotonic() < deadline:  # synthesis starting
        time.sleep(0.02)
    while speaker.speaking:
        time.sleep(0.1)
    speaker.close()
    if problem := getattr(speaker.engine, "problem", ""):
        print(f"Voix en ligne non utilisée : {problem}", file=sys.stderr)
    return 0


def cmd_voice(args: argparse.Namespace) -> int:
    """The assistant's name in the user's voice: show the recording, or make it from WAV files
    (the name said ~5 times with pauses, near the microphone, at the usual place, far away)."""
    from orapheo.audio.wav import read_wav
    from orapheo.wake.voice import POSITION_LABELS, Encoder, VoiceModel, build_voice, voice_path

    config = load_config(args.config)
    name = args.name or config.wake.name
    files = {"near": args.near, "usual": args.usual, "far": args.far}
    if not any(files.values()):
        model = VoiceModel.for_name(name)
        if model is None:
            print(f"« {name} » : pas encore enregistré dans votre voix (réglages, onglet Écoute).")
            return 1
        counts = ", ".join(f"{model.count(p)} {POSITION_LABELS[p]}" for p in POSITION_LABELS)
        print(f"« {name} » enregistré le {model.created} : {counts} ; seuil {model.threshold:.3f}")
        print(f"({voice_path(name)})")
        return 0
    encoder = Encoder()
    encoder.load()
    recordings = {p: read_wav(f) for p, f in files.items() if f}
    calibration = read_wav(args.calibration) if args.calibration else None
    model, tuning = build_voice(name, recordings, encoder, calibration)
    print(f"Prises trouvées : {tuning.takes}, écartées : {tuning.outliers or 'aucune'}")
    if tuning.closest_other is not None:
        print(
            f"Phrase sans le prénom : {tuning.closest_other:.3f} au plus près (seuil {model.threshold:.3f})"
        )
    for warning in tuning.warnings:
        print(f"⚠ {warning}")
    if len(model.templates) < 6:
        print("Trop peu de prises utilisables : rien n'est enregistré.", file=sys.stderr)
        return 1
    print(f"Enregistré : {model.save()} ({len(model.templates)} prises)")
    return 0


def cmd_type(args: argparse.Namespace) -> int:
    from orapheo.platform import create_text_injector

    config = load_config(args.config)
    if args.key_delay is not None:
        config.injection.key_delay_ms = args.key_delay
    injector = create_text_injector(config)
    time.sleep(args.delay)
    t = time.perf_counter()
    injector.type_text(args.text.replace("\\n", "\n"))
    print(f"{len(args.text)} caractères tapés en {time.perf_counter() - t:.2f}s", file=sys.stderr)
    return 0


def cmd_hotkey(args: argparse.Namespace) -> int:
    from orapheo.platform import create_hotkey

    config = load_config(args.config)
    key = args.key or config.hotkey.dictation_key
    logging.getLogger("orapheo.platform").setLevel(logging.DEBUG)  # the modifier keys seen
    hotkey = create_hotkey(config, key)
    hotkey.start(
        on_start=lambda: print("▶ début de capture", flush=True),
        on_finish=lambda: print("■ fin de capture (à traiter)", flush=True),
        on_cancel=lambda: print("✗ capture annulée", flush=True),
    )
    print(f"Maintenir {key} ; Ctrl+C pour quitter.", flush=True)
    try:
        wait_for_exit()
    finally:
        hotkey.stop()
    return 0


def cmd_devices(args: argparse.Namespace) -> int:
    import sounddevice as sd

    print("Micros :")
    default_in = sd.default.device[0]
    apis = [a["name"] for a in sd.query_hostapis()]
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            mark = "*" if i == default_in else " "
            api = f"  ({apis[d['hostapi']]})" if sys.platform == "win32" else ""
            print(f" {mark} [{i}] {d['name']}{api}")
    if sys.platform.startswith("linux"):
        from orapheo.platform.linux.evdev_hotkey import list_keyboards

        print("Claviers lisibles (raccourci) :")
        for path, name in list_keyboards() or [("-", "aucun : vérifier le groupe 'input'")]:
            print(f"   {path} {name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="orapheo", description="Orapheo")
    parser.add_argument("--version", action="version", version=f"%(prog)s {version_label()}")
    parser.add_argument("--config", type=Path, help="configuration file (default: user config dir)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="push-to-talk dictation into the focused window")
    p.add_argument("--engine", choices=["local", "openai"], help="override the configured engine")
    p.add_argument(
        "--wake-trace",
        action="store_true",
        help="hands-free statistics with what was heard and the sound of each alert and capture "
        "(a controlled test only: never among other people)",
    )
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("tray", help="dictation with a tray icon and a settings window")
    p.add_argument(
        "--wake-trace",
        action="store_true",
        help="hands-free statistics with what was heard and the sound of each alert and capture "
        "(a controlled test only: never among other people)",
    )
    p.set_defaults(func=cmd_tray)

    p = sub.add_parser("wizard", help="the guide of the first launch, explained aloud (being written)")
    p.set_defaults(func=cmd_wizard)

    p = sub.add_parser("transcribe", help="transcribe WAV files (16 kHz mono)")
    p.add_argument("files", nargs="+", type=Path)
    p.add_argument("--engine", choices=["local", "openai"], help="override the configured engine")
    p.add_argument("--prompt", help="style/vocabulary prompt (default: from the configuration)")
    p.add_argument(
        "--translate", metavar="LANG", help="translate the text into this language (« en »…) by the model"
    )
    p.add_argument("--punctuation", choices=["dictee", "auto"], help="override the punctuation mode")
    p.add_argument("--raw", action="store_true", help="print the transcription without post-processing")
    p.add_argument("--no-vad", action="store_true", help="do not trim silences")
    p.set_defaults(func=cmd_transcribe)

    p = sub.add_parser("ask", help="run a command through the language model and its tools")
    p.add_argument("request", help='e.g. "cherche la météo à Lyon"')
    p.add_argument("--model", action="append", help="model to use (repeatable: fallback order)")
    p.add_argument(
        "--service",
        action="store_true",
        help="give it to the running service, as if said (its confirmations, voice and dictation)",
    )
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("journal", help="show the journal of voice commands and their actions")
    p.add_argument("-n", type=int, default=20, help="number of requests (default: 20)")
    p.add_argument(
        "--stats",
        action="store_true",
        help="statistics of the tokens sent to the models and of the hands-free listening (whole journal)",
    )
    p.add_argument(
        "--days", type=int, default=0, help="with --stats: only the last DAYS days, today included"
    )
    p.set_defaults(func=cmd_journal)

    p = sub.add_parser("setup", help="install the launcher and autostart entry, check the system")
    p.add_argument("--no-autostart", action="store_true", help="do not start with the session")
    p.add_argument("--check-only", action="store_true", help="only check the system")
    p.add_argument("--remove", action="store_true", help="remove the launcher and autostart entry")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("stats", help="latency statistics of past dictations")
    p.add_argument("file", nargs="?", type=Path, help="latency log (default: user state dir)")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("say", help="read text aloud, as the answers to voice commands")
    p.add_argument("text", help='e.g. "Il te reste 52 Go libres."')
    p.add_argument(
        "--voice",
        help="Pocket TTS (estelle), OpenRouter (openrouter/heygen-nadine…) or Azure voice "
        "(fr-FR-DeniseNeural…); default: configuration",
    )
    p.add_argument(
        "--wake", type=float, default=2.0, metavar="S",
        help="wake the audio output up this long before speaking, as for a request (default: 2)",
    )  # fmt: skip
    p.add_argument("--signal-db", type=float, help="level of the wake-up tone, dBFS (0: none)")
    p.add_argument("--signal-hz", type=float, help="frequency of the wake-up tone")
    p.set_defaults(func=cmd_say)

    p = sub.add_parser(
        "voice", help="the assistant's name recorded in your voice (show, or make from WAV files)"
    )
    p.add_argument("--name", help="the assistant's name (default: the configured one)")
    p.add_argument("--near", help="WAV: the name said ~5 times near the microphone")
    p.add_argument("--usual", help="WAV: ... at the usual hands-free place")
    p.add_argument("--far", help="WAV: ... far from the microphone")
    p.add_argument("--calibration", help="WAV: a sentence without the name")
    p.set_defaults(func=cmd_voice)

    p = sub.add_parser("type", help="type text into the focused window")
    p.add_argument("text")
    p.add_argument("--delay", type=float, default=3.0, help="seconds to wait before typing")
    p.add_argument("--key-delay", type=float, help="pause between key events in ms (default: configuration)")
    p.set_defaults(func=cmd_type)

    p = sub.add_parser("hotkey", help="show push-to-talk hotkey events")
    p.add_argument("--key", help="key to watch (default: the dictation key), e.g. KEY_RIGHTSHIFT")
    p.set_defaults(func=cmd_hotkey)

    p = sub.add_parser("devices", help="list microphones and readable keyboards")
    p.set_defaults(func=cmd_devices)

    args = parser.parse_args(argv)
    windowless = sys.stderr is None
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None:  # pythonw.exe (Windows shortcut): no console at all
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115 - for the whole run
        elif os.name == "nt" and not stream.isatty() and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # redirected (ssh, file): cp1252 has no « ✓ »
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",  # to put the log beside the action journal and the system's (suspend)
        handlers=[_log_file()] if windowless else None,
    )
    from orapheo import appdirs

    appdirs.migrate()  # the folders of AIVoiceControl, the first time
    if getattr(args, "wake_trace", False):
        from orapheo.wake.trace import keep_text_and_sound

        keep_text_and_sound()
    return args.func(args)


LOG_FILE_BYTES = 1_000_000


def _log_file() -> logging.Handler:
    """Without a console (started from the Start menu), warnings go to a file beside the action
    journal (``orapheo.log``, kept small), to understand what went wrong afterwards."""
    from logging.handlers import RotatingFileHandler

    from orapheo.appdirs import state_dir

    path = state_dir() / "orapheo.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = RotatingFileHandler(
            path, maxBytes=LOG_FILE_BYTES, backupCount=1, encoding="utf-8"
        )
    except OSError:
        handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%d/%m %H:%M:%S")
    )
    return handler


if __name__ == "__main__":
    sys.exit(main())

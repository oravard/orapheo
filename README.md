# Orapheo

**English** · [Français](README.fr.md)

A voice assistant for the computer, in French (and English):

- **dictation** into any application, transcribed on the computer (Whisper);
- **voice commands** interpreted by a language model, which acts on the desktop through tools (MCP): files, applications, windows, mail, system, documents… and answers aloud;
- **hands-free mode**: the assistant wakes up to its name (“Jason” by default).

Linux first (COSMIC desktop, tried on Fedora and Pop!_OS), Windows 11 next.

**Why this project:**

- **free and open-source software** (AGPL-3.0 licence): anyone can check what the assistant does;
- **Linux first, Windows too**, and **French as well supported as English**;
- **you know when and where your data goes**: for transcription, the language model and the voice, you choose the setup that fits your privacy needs;
- **in the long run**, if the user community can fund it: a single account on orapheo.org to set everything up, and a server self-hosted in Europe, with privacy guaranteed, for the stages you do not run on your own computer.

The whole vision: [VISION.md](VISION.md).

**Status: beta (0.1.0).** Dictation, voice commands, hands-free mode and the English version are usable every day; the Windows version is being tried by beta testers. The project was written in French: see [SPEC.md](SPEC.md) for the specifications, [PLAN.md](PLAN.md) for the progress and [spikes/REPORT.md](spikes/REPORT.md) for the technical choices (all in French).

## At a glance

| Gesture | Effect |
|---|---|
| Hold **right Ctrl**, speak, release | Dictation: the text is typed where the cursor is |
| Two short presses on **right Ctrl** | Streaming dictation (the text is typed while you speak); one press stops it |
| Hold **right Shift**, ask, release | Voice command (“open the Downloads folder”, “turn up the volume”, “read me my last mails”) |
| “**Jason**, …” (hands-free, off by default) | Voice command without the keyboard; “Jason, dictation” … “Jason, I'm done” to dictate; “never mind” stops everything; “yes” / “no” answers a confirmation |

The keys can be changed in the settings (“Listening” tab). The system tray icon (`orapheo tray`) gives access to **Settings…**, the **Action journal…**, the **Cheat sheet…** (everything you can say), **Scheduled tasks…**, **Macros…**, **Hands-free** mode, **Answers read aloud**, **New conversation**, **Restart** and **Quit**. Starting Orapheo a second time opens the settings of the one already running, which also have **Quit Orapheo**.

**GNOME** does not show system tray icons without an extension (Ubuntu comes with it, Fedora and Debian do not). Orapheo notices it when it starts and offers to install [AppIndicator and KStatusNotifierItem Support](https://extensions.gnome.org/extension/615/appindicator-support/): GNOME downloads it once you agree. Another way: `sudo dnf install gnome-shell-extension-appindicator` (or `apt`), then log out and log in again; Orapheo then offers to turn it on.

GNOME does not tell either which windows are open, nor which one is in front (“correct this document”, “close that”). Orapheo offers the [Window Calls](https://extensions.gnome.org/extension/4724/window-calls/) extension in the same way. Please note: with it, the other programs of the session can also read the window titles, move the windows and close them.

A GNOME extension only works with the GNOME versions it names. Orapheo checks it before installing one, and tells you after a GNOME update. Without Window Calls, it asks the applications through accessibility: the window in front is known for LibreOffice, Firefox and GNOME's applications, not for VSCodium, and it can neither switch windows nor close them.

**KDE Plasma** (tried with Plasma 6.8 on Fedora) needs no extension: the icon shows, and Orapheo asks KWin, KDE's window manager, for the open windows.

## Installing from the beta archive

This is how to install the assistant on another computer, without the repository or the development tools. The archive holds the sources, the exact versions of the libraries (those of `uv.lock`), the installer for the system and its notice; no key and no settings.

### Building the archive

From the repository:

```bash
uv run python scripts/make_beta.py                          # last commit, Linux and Windows archives
uv run python scripts/make_beta.py --platform linux         # one system only (linux | windows)
uv run python scripts/make_beta.py --commit d829c07         # another commit
uv run python scripts/make_beta.py --worktree               # current files, even uncommitted (for a trial)
uv run python scripts/make_beta.py --out ~/Desktop          # another output folder
```

The archives are written to `~/orapheo-export/`: `Orapheo-<version>-<commit>-linux.tar.gz` and `Orapheo-<version>-<commit>-windows.zip`. The script warns when uncommitted changes are left out. Each one holds a folder `Orapheo-<version>-<commit>/` with the installer, the notice (`LISEZMOI.txt` in French, plus `README.txt` in English for Linux), `VERSION.txt` and the folder `orapheo/` (sources and `constraints.txt`).

### Publishing a version

The version number is written in one place, `__version__` in `src/orapheo/__init__.py`; the settings window shows it at the bottom, with the commit. A version is published on purpose, after the tests, as a GitHub release carrying both archives:

```bash
uv run python scripts/release.py minor --dry-run   # checks and summary, nothing changed
uv run python scripts/release.py minor             # 0.1.0 → 0.2.0 (also: patch, major)
```

The first run writes a draft of the notes, `release-notes/<version>.md`, listing the commits since the previous release: write them for the users, under `## Français` and `## English`, remove the draft line, then run it again. The script checks the branch (`main`, everything committed, not behind GitHub), runs the tests, raises the number, makes the commit « Release X.Y.Z » and the tag `vX.Y.Z`, builds the archives from the tag (with `SHA256SUMS`) and, after confirmation, pushes and creates the release with `gh`. Declined, the commit and the tag are undone. `--system-step` marks a version whose installation needs the system part of the installer (new system package, udev rule).

### Linux

Requirements: a COSMIC desktop (Fedora, Pop!_OS, Ubuntu or Debian), Internet during the installation and the first start. An NVIDIA card makes local transcription fast.

```bash
tar xzf Orapheo-*-linux.tar.gz
cd Orapheo-*/
./install.sh
```

Run as a normal user, the script asks for the password (sudo) to install the system packages (C compiler, PortAudio, wl-clipboard, wtype; `dnf` or `apt`), add the user to the `input` group and install the udev rule of `/dev/uinput`. It then installs [uv](https://docs.astral.sh/uv/) if missing (after confirmation), then the application with `uv tool install` (with the GPU when an NVIDIA card is found, otherwise on the processor), and finally runs `orapheo setup`: launcher in the menu, start with the session, system checks. Its messages are in French on a French system, in English otherwise.

Optional, to prepare an installation: put next to `install.sh` (or next to the archive) a file `openrouter-api-key` and a file `tts-api-key` (Azure voice) holding the keys, and next to `install.sh` a `config.toml` with settings. The script copies them to `~/.config/orapheo/` (existing settings are replaced only after agreement, and kept as `config.toml.bak`). Without them, the keys are entered in the settings window.

### Windows

Requirements: Windows 11, 64-bit (Windows 10 not tried), Internet during the installation and the first start.

1. Extract the whole archive (right click on the `.zip` › “Extract All…”).
2. Double-click `Installer.cmd` in the extracted folder (if Windows shows “Windows protected your PC”: “More info” › “Run anyway”).
3. Answer the questions (Enter = yes). After agreement, the script installs the Visual C++ runtime if missing or too old, uv, then the application (in the user's folder, without administrator rights), with an entry in the Start menu and a start with Windows.

The Windows installer and its notice are in French only. Uninstalling: `Desinstaller.cmd` in the same folder. Settings and keys in `%APPDATA%\orapheo`, log in `%LOCALAPPDATA%\orapheo\orapheo.log`.

On Windows, starting GIMP and its plugin on demand, starting Blender and installing its extension, and accepting Symbolical's proposals by voice are not available yet.

### After the installation

1. Linux: if the script asks for it, log out and log in again (`input` group).
2. Start Orapheo from the applications menu.
3. At the very first start, a guide opens and explains everything aloud: the sound, the computer's voice, the microphone, the transcription, then a first dictation. The models are downloaded meanwhile (about 2 GB, 4 GB with an NVIDIA card on Windows). Closed on the way, it is offered again at the next start; later, icon › “Getting-started guide…”, where any step can be chosen.
4. Icon › “Settings…”: “Voice commands” tab for the OpenRouter key; the microphone can be changed in the “Listening” tab.
5. Check at any time (Linux): `~/.local/bin/orapheo setup --check-only`.

**OpenRouter key** (voice commands only; dictation does not need it): create an account on <https://openrouter.ai>, account menu › “Keys” › “Create Key”, paste the key (`sk-or-…`) in “Settings…” › “Voice commands”. Or, without copying anything: “Connect to OpenRouter…” (same tab, or the guide's “Choice of the voice” step) opens the browser, and the key comes by itself once you agree. Free models cost nothing, but the number of requests per day is limited.

**Without an NVIDIA card**, local transcription is slow: choose the `small` model (“Transcription” tab, which tells whether the graphics card is used and measures each model's speed), or the “Cloud (OpenAI-compatible API)” engine, for example Groq (free key on <https://console.groq.com>; the sound of the dictations is then sent to it).

**Updating**: every 12 hours, the assistant looks at the latest version published on GitHub (GitHub only sees the computer's address and “Orapheo/<version>”). When it finds a newer one, it says so once and adds “Update X.Y.Z available…” to the icon's menu: its window shows what is new and offers “Install”, “Later” or “Skip this version”. Nothing is installed without agreement. On Linux, “Install” downloads the version's archive, checks its checksum (SHA-256), then waits for the assistant to be free (no dictation, command, conversation or voice under way, no scheduled task within 5 minutes, settings window closed): it then quits, the new version is installed with the same options (GPU or not) and the assistant restarts, unavailable for about a minute, then says “Orapheo updated to version X.Y.Z”. If the installation or the start fails, the previous version is put back and started again, and says so (details in `~/.local/state/orapheo/update.log`). “Install” opens the version's page instead (extract its new archive and run its `install.sh` or `Installer.cmd` again; the settings are kept) on Windows, for a version that needs the system part of the installer, or when the assistant was started from a terminal or with `-v`. The bottom of the settings window shows the installed version, the box “Look for new versions” and the button “Look now” (`[update] check = false` in the settings file: no look at all). Run from the repository (`uv run`), the assistant only looks when asked.

**Uninstalling (Linux)**: `orapheo setup --remove`, then `uv tool uninstall orapheo` (settings in `~/.config/orapheo`, models in `~/.cache/huggingface`).

## Installing from the sources

Linux requirements: [uv](https://docs.astral.sh/uv/) and membership of the `input` group (keyboard shortcut and the `/dev/uinput` virtual keyboard, used to type the text; `wtype` is a fallback). From the project folder:

```bash
uv tool install '.[cuda,tts]'  # without an NVIDIA GPU: uv tool install '.[tts]'
orapheo setup                     # applications menu, start with the session, system checks
```

The `tts` extra reads the answers to voice commands aloud with Kyutai's [Pocket TTS](https://github.com/kyutai-labs/pocket-tts) (MIT code, CC BY 4.0 model, CC0 voices), on the processor. It adds PyTorch (processor build, about 1 GB); the model is downloaded at the first start. Without it, the answers are only shown as notifications. Other voices, online and free, can be chosen in the settings (OpenRouter voices with the same key as the model, Azure voices with their own key).

`orapheo setup` checks access to the keyboard, `/dev/uinput`, the microphone and the GPU, and whether the desktop shows the icon, and gives the commands to run if something is missing (for example the udev rule for `/dev/uinput`). Options: `--no-autostart` (no start with the session), `--check-only` (checks only), `--remove` (remove the launcher and the autostart entry).

Updating after a change in the code: `uv tool install --reinstall '.[cuda,tts]'`. Uninstalling: `orapheo setup --remove`, then `uv tool uninstall orapheo`.

Only one instance runs at a time (otherwise each dictation would be typed twice): stop the installed version before running `uv run orapheo tray`.

## Development

```bash
uv sync --extra cuda --extra tts   # without an NVIDIA GPU: uv sync --extra tts
```

Careful: `uv add` syncs the environment again without the extras. Run `uv sync --extra cuda --extra tts` afterwards, otherwise GPU transcription fails (`libcublas.so.12` not found).

```bash
uv run orapheo tray                            # the whole assistant: system tray icon, settings window
uv run orapheo run                             # command-line dictation: hold right Ctrl, speak, release
uv run orapheo ask "search the weather in Lyon"  # command interpreted by the LLM, which calls the tools (MCP)
uv run orapheo ask --service "…"               # handed to the running assistant, as if said
uv run orapheo journal                         # last commands and actions done (-n 50: more; --stats: tokens sent, per model and kind of action; --days 3: last 3 days)
uv run orapheo say "You have 52 GB left."       # read a text aloud, as the answers (--voice …)
uv run orapheo voice                           # the name recorded in the user's voice (or made from WAV files)
uv run orapheo transcribe file.wav             # transcribe a 16 kHz mono WAV (--raw: no post-processing; --translate en)
uv run orapheo transcribe --engine openai f.wav  # through an OpenAI-compatible API (key: ORAPHEO_API_KEY)
uv run orapheo stats                           # latencies of past dictations, by engine and by length
uv run orapheo devices                         # microphones and keyboards found
uv run orapheo hotkey                          # shortcut events (--key KEY_RIGHTSHIFT: another key)
uv run orapheo type "text" --delay 3           # type a text into the active window (\n: line break; --key-delay ms)
uv run orapheo setup --check-only              # check rights, microphone, GPU

uv run pytest                 # unit tests
uv run pytest -m gpu          # tests with the local model (GPU)
uv run pytest -m cloud        # tests with the online APIs
uv run ruff check . && uv run ruff format --check .
```

Other scripts: `scripts/make_beta.py` (beta testers' archives, above), `scripts/release.py` (publishing a version, above), `scripts/i18n.py` (translation catalogs), `scripts/corpus_en.py` and `scripts/record_corpus.py` (test audio corpus), `scripts/check_vscode.py` (VS Code extension). The assistant's VS Code / VSCodium extension is in [extensions/vscode/](extensions/vscode/).

## Settings

All the usual settings are in the settings window (icon › “Settings…”), in seven tabs: **Dictation**, **Transcription**, **Listening** (microphone, keys, hands-free, voice recording), **Voice commands** (models, key, voice), **Permissions**, **Desktop** (what the assistant can read; the applications used for each kind of request, with under each one what the assistant does with it and a link to its own tools; mail with Thunderbird, Gmail or MailCraft), **Controlled applications**.

It writes the file `~/.config/orapheo/config.toml` (Windows: `%APPDATA%\orapheo\config.toml`), keeping its comments. Only the values that differ from the defaults are written: improvements of the defaults thus reach existing installations. The file can also be edited by hand (every key is optional):

```toml
language = "fr"                  # fr | en (otherwise: plain dictation); default: the system's language

[stt]
engine = "local"                 # local | openai
model = "large-v3-turbo"
api_base_url = "https://api.groq.com/openai/v1"
api_model = "whisper-large-v3-turbo"

[audio]
input_device = "Razer"           # name (or part of it) of the microphone; unset = default microphone

[hotkey]
dictation_key = "KEY_RIGHTCTRL"
command_key = "KEY_RIGHTSHIFT"   # "": no command key
min_hold_s = 0.3

[wake]                           # hands-free
enabled = false
name = "Jason"
follow_up_s = 6.0                # after an answer, a follow-up without saying the name again
max_request_s = 45.0             # a longer hands-free request is dropped (not sent)
bare_commands = "off"            # "on": “scroll up” / “scroll down” said alone, without the name
# bare_phrases = { pageup = ["go up"], pagedown = ["go down"] }   # other words for these commands

[injection]
method = "auto"                  # auto | uinput | wtype (Windows: clipboard | sendinput)
key_delay_ms = 0.5               # pause between key events; at 0, characters are lost
# xkb_layout = "fr"              # keyboard layout; unset = detected (KDE, GNOME, COSMIC, localectl)
# xkb_variant = "oss"

[dictation]
punctuation = "dictee"           # dictee (said) | auto
vocabulary = ["Orapheo", "pytest", "Jean"]  # terms and proper names, with their case
replacements = ["gite hub = GitHub"]  # words heard = words typed instead
nonbreaking_spaces = true        # French typography: no-break spaces before ; : ! ? % and inside « »
typographic_apostrophe = true    # ’ instead of '
translate_to = ""                # dictation translated by the model before it is typed ("en"…)

[llm]
api_base_url = "https://openrouter.ai/api/v1"
models = ["nvidia/nemotron-3.5-super-vl:free", "nvidia/nemotron-3-ultra-550b-a55b:free", "nvidia/nemotron-3.5-lightning:free"]  # tried in order
eu_servers = false               # OpenRouter: a model that has servers in Europe runs there
quick_paths = true               # frequent commands done without the model
context_exchanges = 5            # recent exchanges given to the model
answer_timeout_s = 90.0          # a model silent longer (reasoning included) gives way to the next

[tts]
enabled = true
voice = "estelle"                # Pocket TTS, "openrouter/heygen-nadine"…, or an Azure voice ("en-US-AvaMultilingualNeural")
filler_delay_s = 3.0             # a waiting sentence if the answer is late; 0: never

[desktop]
read_windows = true              # the assistant reads the content of windows (accessibility)
hide_background_tabs = true      # titles of the tabs not shown are not sent
window_context = true            # each request goes with the program and title of the window in front
tidy_up = true                   # what a request opens as a means (a search tab…) is closed at its end
show_activity = true             # a frame around the window the assistant works in (Linux)
gmail = ""                       # address of the Gmail account read in the browser (Mail: Gmail); empty: Thunderbird
# never_read = ["keepass", "bitwarden", …]  # programs never read
# apps = { browser = "system" }  # generic requests: the chosen application, or the system's

[mcp]
builtin = ["web", "files", "documents", "apps", "system", "processes", "session", "desktop", "mail"]
# [[mcp.servers]]                # other MCP servers (stdio), or pasted as JSON in the "Controlled applications" tab
# name = "example"
# command = "npx"
# args = ["-y", "@example/mcp-server"]
```

The keys are in files next to the settings (`llm-api-key`, `tts-api-key`, `api-key` for online transcription), written by the settings window, or in the variables `ORAPHEO_LLM_API_KEY`, `ORAPHEO_TTS_API_KEY`, `ORAPHEO_API_KEY`.

## Voice commands

A command (right Shift key, the name, or `orapheo ask "…"`) goes to the language model (OpenRouter by default, free models tried in order), which calls tools exposed by MCP servers and answers briefly (“Done.”); an error or a refusal is explained. Recent exchanges are kept for a few minutes: “and go to the weather site” continues the previous request. A request in several steps is planned, then carried through to the end.

### Tools provided

⚠: risky tool (confirmed or denied depending on the model, see “Permissions”).

| Server | Tools | Effect |
|---|---|---|
| `web` | `web_search`, `open_url` | search opened in the browser (DuckDuckGo; another engine: `ORAPHEO_SEARCH_URL="https://…?q={query}"`), one tab per request, page read once loaded; open an address |
| `files` | `search_files`, `open_path` | files by name, type, date, size or content; open a file or folder, with the application chosen for its type or the one the request names |
| `files` | `create_folder`, `copy_path` | create a folder, copy without overwriting |
| `files` | `write_text_file` ⚠, `move_path` ⚠, `trash_path` ⚠ | write a text file, move or rename, move to the trash (recoverable) |
| `documents` | `read_document`, `save_corrected_copy`, `export_pdf` | read a document (Writer, Word, text, RTF…), save a corrected copy, export it to PDF (LibreOffice) |
| `apps` | `launch_app`, `open_project` | start an application (“browser”, “spreadsheet”…: the application chosen for that use) and tell which window opened; open a project in VS Code or VSCodium |
| `system` | `system_status`, `disk_usage`, `service_status`, `network_status` | state of the computer, disks, services and network |
| `processes` | `list_processes`, `signal_process` ⚠ | running programs; stop one |
| `session` | `session_info`, `lock_screen`, `volume`, `keep_awake`, `power_action` ⚠, `cancel_power_action` | session, screen lock, volume, keep the computer awake, shut down or suspend (and cancel it) |
| `desktop` | `list_windows`, `focus_window`, `read_window` | open windows; bring a window to the front; read its content (buttons, fields, links, texts, numbered; a whole web page) |
| `desktop` | `act` ⚠, `press_keys` ⚠, `type_text` ⚠ | click, fill in, tick an element of the last window read; replace, delete or insert a passage of a document; keys or text in the right window |
| `desktop` | `show_numbers`, `hide_numbers`, `click_number` ⚠ | a number on everything that can be clicked in the window in front; click the one you say (Linux) |
| `desktop` | `get_selection`, `replace_selection` ⚠, `get_clipboard`, `copy_to_clipboard` | selected text (“correct this”, “translate this”) and clipboard |
| `mail` | `find_contact`, `list_emails`, `read_email`, `save_attachment` | contacts (Thunderbird address books), received messages, attachments |
| `mail` | `compose_email`, `reply_email`, `send_email` ⚠, `send_open_email` ⚠ | new message or reply filled in in the mail application; send it |

Mail goes through Thunderbird, or through Gmail in the browser (“Desktop” tab, Mail: “Gmail (in the browser)”, then the account's address and the “Check” button; `[desktop] gmail`; “open the mail” then opens Gmail; the browser keeps the account signed in, the assistant never gets a password; Gmail in French or in English, whatever the assistant's language).

The assistant also has its own tools: change its settings by voice (voice, answers read aloud, punctuation, model, permissions, default application, translated dictation), schedule reminders and tasks, run macros, plan a long request.

Projects are looked for in `~/workspace`, `~/projets`, `~/dev`… or in `ORAPHEO_PROJECT_DIRS` (folders separated by `:`). The default editor is the first installed of VS Code then VSCodium, or `ORAPHEO_EDITOR` (`vscode`, `vscodium` or a command).

### Quick commands, macros and scheduled tasks

- **Quick commands**: frequent, unambiguous requests (the time, the date, locking the screen, the sound, suspend, opening a folder, starting or closing an application) are recognized on the computer and done without the model: immediate answer, no request used up, works offline. When in doubt, the request goes to the model. More can be added: “remember that as a quick command”.
- **Numbers on the screen** (Linux): “show the numbers” puts a number on every button, link or field of the window in front; “click 12”, “open 12” (double click), “hide the numbers”. Nothing is sent to the model. The numbers go away after the click, as soon as the window changes or scrolls, or after a minute. A click that would send, delete or pay is asked first, as always. No effect in COSMIC's own applications, which do not describe their windows; under GNOME, the Window Calls extension is needed.
- **The window the assistant works in** (Linux): during a request, a frame surrounds the window in front, with “Orapheo is reading”, “Orapheo is acting” or “Orapheo is waiting for your approval”. It can be turned off in the settings, “Desktop” tab. Under GNOME, it needs the Window Calls extension.
- **Macros**: “when I say ‘prepare the lab’, create the folder, copy the template and open the assignment”. The macro is turned once into a sequence of steps, shown for approval, then replayed at its phrase. A step can depend on a condition: “open the bugs page, if it shows a new bug send a mail to…, otherwise lock the screen”; when the assistant cannot check the condition, it does neither and tells you. Listed, changed and deleted by voice or in the “Macros…” window.
- **Scheduled tasks**: “remind me in 10 minutes to take out the laundry”, “in 20 minutes, close Firefox”, “tell me at each new mail”, “every day at 8:30, check…”. Kept across restarts (a reminder missed is told at startup), listed and cancelled by voice or in the “Scheduled tasks…” window. A repeated task only calls read-only tools.
- **Work handed over to Claude Code** (to turn on in the “Controlled applications” tab): “ask Claude to fix this bug”. The Claude Code you installed and signed in to works in the background in the project's folder (the one open in the editor, or named), and the assistant announces the end, or its question, aloud; “how is Claude doing?”, “ask it to add a test too”, “stop Claude”. You are asked before each work starts; Claude Code neither commits nor pushes. The files it reads are sent to Anthropic, and the work counts towards your Claude plan. Tried on Linux only.
- **Tidy desktop**: what a request opened only to get there (a search tab, a page read) is closed at its end; what the user wanted to see stays open.

### Controlled applications

Some programs have their own MCP server, which drives them far more reliably than their windows. The “Controlled applications” tab shows the **catalog** of programs tried with the assistant (installed or not: a missing program is greyed out, with what it brings), with a guided installation of their server:

| Application | Server | What it allows |
|---|---|---|
| LibreOffice Writer, Calc and Impress | Nelson MCP extension | read a whole document, correct it with tracked changes, export it; read and fill in a spreadsheet, formulas, sorting, formatting, charts; read and correct a presentation, add slides, speaker notes, transitions |
| GIMP | gimp3-mcp | open the image to edit and change it; GIMP and its plugin started on demand (Linux) |
| VS Code / VSCodium | the assistant's extension ([extensions/vscode/](extensions/vscode/)) | change the code in numbered modifications that are accepted or rejected (“valide” / “abandonne” in French) |
| Symbolical | `symbolical mcp` | change a calculation sheet; the proposal is accepted or rejected by voice (Linux) |
| Blender | Blender Lab's blender-mcp, with its MCP extension (installed from the tab) | look at and change the 3D scene (objects, materials, animation, rendering) through Python code run in Blender, each change undone by Ctrl+Z; open a .blend file (never over unsaved changes); Blender started on demand (Linux) |
| MailCraft | `mailcraft-cli mcp`, shipped with the application | read, search, reply to and send mail, file messages, contacts, calendar and tasks, in its window; chosen as mail application (“Desktop” tab), it replaces the Thunderbird/Gmail mail tools. The assistant opens MailCraft with a control channel (local port 7991, key in its settings); each sending, permanent deletion or change of account/options is asked about in MailCraft's window (the assistant then does not ask too; filing, marking, the trash keep its own confirmation). A window opened without the channel (before the tools were added; on Linux, from the menu before a new session) has to be closed once |
| WordCraft | server shipped with the application | chosen as word processor (“Desktop” tab) |

A second list holds the servers added by the user (pasted JSON block). Each server waits for the user's approval before it is used; its tools are offered to the model only when the request is about the application. A controlled application opens the files of its type and saves only on request.

### Window reading and recommended applications

To see the result of its actions and answer questions about what is shown (“in Firefox, what is…”), the assistant reads windows through **accessibility** (AT-SPI2 on Linux, UI Automation on Windows, what screen readers use): it turns on the session's accessibility (a lasting setting), and programs started afterwards describe their windows. The list of windows and the window in front come from the compositor (COSMIC).

Not every application can be read: Firefox, LibreOffice, Thunderbird, GTK and Qt applications can; Chromium and Electron programs (Chrome, VS Code, Obsidian…) only when the assistant starts them (or with `--force-renderer-accessibility`); COSMIC's own applications not yet; OnlyOffice neither. The text of an editor (GNOME Text Editor, KWrite…) is read line by line; the assistant replaces, deletes or inserts a passage there (the model sends only the passage, and gets back only the lines changed). For generic requests (“open the browser”, “a spreadsheet”…), the assistant therefore starts the **recommended application** when it is installed (Firefox, LibreOffice Writer, Calc, Impress, Thunderbird, GNOME Text Editor or KWrite, GIMP for image editing, GNOME Files), otherwise the system's; the choice is made in the “Desktop” tab, which tells under each choice what the assistant does with it (reads its windows, drives it through its own tools, or only launches it), which recommended application to install (they are free software), and offers to add the tools of an application of the catalog (a link to the “Controlled applications” tab).

Each request goes with the **program and title of the window in front** at the moment it was said: “close this”, “save”, “summarize this page” or “reply to him” are understood without looking for the window. The window's content is never attached by default.

### While the assistant thinks

A voice command understood shows at once a “Thinking…” notification with the transcribed request; the dots of the icon move. If the answer is late (3 s by default), a short waiting sentence is said; the answer follows without cutting it. “Never mind” drops the current request.

### Permissions per model

Each tool declares itself safe or risky (⚠ above; a third-party tool that does not declare itself safe is treated as risky). For each model, each tool is **denied** (`deny`: not even offered to the model), **with confirmation** (`confirm`: a window asks the question, with its reason, and it can be answered by voice; “Allow for the session” avoids asking again) or **allowed** (`allow`). The application checks at each call, with the model that actually made the request. “Permissions” tab, or:

```toml
[permissions]                    # models without a profile (defaults)
safe = "allow"
risky = "deny"
tools = { read_window = "confirm" }  # for every model, after their profiles (tools, categories)

[permissions.models."nvidia/nemotron-3.5-lightning:free"]   # profile provided: risky = "confirm"
risky = "confirm"
categories = { web = "allow" }   # per tool server: web, files, documents, apps, system, processes, session, desktop, mail
tools = { trash_path = "deny" }  # per tool: the most precise wins
```

**What cannot be undone is always asked**: when a click or a key in a window would send, publish, delete or discard changes, the assistant asks first, even for a model allowed everything, unless a step of the approved plan or of your macro announces it. The “Ask before sending or deleting in a window” box (`confirm_irreversible = false`) removes the question; paying and signing are asked in every case, and only a click allows them: a spoken “yes” is not enough. The assistant goes by the name of the button: a button with a misleading name, or Enter in a chat application, escapes it.

A pattern is accepted as a model name (`"nvidia/*"`). Whatever the model, the tools that change files stay in the home folder, do not touch hidden files and folders and overwrite nothing (the old content of a changed file is kept).

### Action journal

Each command is recorded in `~/.local/state/orapheo/actions.jsonl` (on the computer only): date, request, model, answer and, for each tool call, the parameters, the decision (allowed, confirmed, refused by the user, denied to the model), the result and the duration. Requests without a tool call are there too: a model that claims to have acted without doing anything shows. To read with `orapheo journal` or from the icon (“Action journal…”), a window that updates itself.

### Privacy

- **Dictation**: nothing leaves the computer, except with an online transcription engine.
- **Hands-free**: the name is recognized on the computer; what is heard in standby is forgotten at once, nothing is kept or sent.
- **Voice commands**: the text of the request, the title of the window in front and **the results of the tools** (paths found, content of a window read, of a mail…) are sent to the model's provider. The model gets neither the user's name nor the computer's (the home folder is written `~`, titles are masked); titles of tabs not shown are not sent, password fields are never read, nor the programs of `never_read` (password managers); some pages (Pronote) are read only for their buttons. With OpenRouter, “European servers when the model has some” (“Voice commands” tab) has such a model run in Europe (Claude at Google or Amazon, Mistral; about 10 % dearer); the others (NVIDIA's free models) are used as before, and the request still goes through OpenRouter, in the United States. OpenRouter's own European address (`eu.openrouter.ai`) is only for its Business and Enterprise plans.
- **Booby-trapped texts**: a page or a mail can hold orders meant for the assistant. The model is told not to follow them and to report them; no model is infallible at this, hence the confirmations above.
- **Online voices** (OpenRouter, Azure): the text of the answers is sent to the chosen service; the local voice (Pocket TTS) sends nothing.

## Hands-free mode

Off by default (“Listening” tab). In standby, the assistant only waits for its name: recorded once in the user's voice (“Record my voice…”: the name said near the microphone, at the usual place and from afar), it is recognized even in the middle of a sentence and from afar, then confirmed by Whisper. A request is sent when the sentence is finished, judged by the intonation (Smart Turn) and the text, not by silence alone; speaking again within a second completes it. After an answer, a few seconds allow a follow-up without saying the name again.

Commands without the name (“Commands without the name” box, “Listening” tab, off by default): “scroll up” and “scroll down”, said alone with a silence before and after, press Page Up and Page Down in the window in front, without the model. Said within a sentence, they do not count (no false alarm measured in seven hours of standby, with conversations and television in the room). Right after an answer, they take precedence over the follow-up without the name. Their words can be chosen under the box (several per command, separated by commas). When the name is recognized in your voice, the assistant also remembers the sound of the last commands recognized (12 per phrase, on this computer, `~/.local/share/orapheo/bare-commands.npz`): from the third on, a “scroll down” misspelled by the transcription is recognized by its resemblance.

Main keywords (in English): “Jason” alone (waits for the request), “Jason, dictation” / “Jason, I'm done” (streaming dictation), “never mind” (stops everything), “yes” / “no” (confirmation), “Jason, stop listening” (turns standby off; it is reopened only from the menu, or with the command key and “resume listening”), “new conversation”. The key always wins. The cheat sheet (“Jason, help”) lists them all.

## English and translations

With `language = "en"` (chosen by default on a system that is neither in French nor in English), everything is in English: dictated punctuation (“comma”, “period”, “new line”, “question mark”, “open quotes”…), hands-free commands (“never mind”, “stop listening”, “dictation”, “I'm done”, “yes” / “no”), cheat sheet, quick commands, sentences said and windows. The language model still gets its instructions in French, with the instruction to answer in English. Not in English yet: the messages of `orapheo run`, the Windows installer and the notices of the archives (except the Linux `README.txt`).

**Translated dictation** (icon menu, or by voice) has the model translate the dictated text before it is typed.

The texts of the windows, notifications and sentences said are translated through gettext catalogs (`src/orapheo/translations/`, read as they are, without compiling): `en.po` for English, `messages.pot` for a new language (each text carries its English translation as a note, for a translator who does not read French; copy it to `nl.po`, translate it with Poedit, restart the assistant). In the code: `tr("…")` where the text is shown or said, `N_("…")` in tables built at import. `uv run python scripts/i18n.py` updates the catalogs, `--missing` lists what is left to translate. The rules specific to a language (what is recognized by voice) are in `src/orapheo/i18n/<language>.py`.

To try in English without speaking it: `uv run python scripts/corpus_en.py make` has the sentences of `tests/corpus/en/commands.json` said by English voices (Pocket TTS), `check` has them transcribed by Whisper, `play` plays them one by one, telling how (key held, hands-free…) and what should happen.

## Dictation in French

In `dictee` mode (the default), punctuation is said:

| Say | Get |
|---|---|
| virgule · point (or point final) · point-virgule · deux points | `,` `.` `;` `:` |
| point d'interrogation · point d'exclamation · points de suspension | `?` `!` `…` |
| à la ligne (or retour à la ligne, nouvelle ligne) · point à la ligne · nouveau paragraphe | line break · `.` + line break · empty line |
| ouvrez / fermez les guillemets · ouvrez / fermez la parenthèse | `« »` `( )` |
| tiret · trait d'union | `- ` at the start of a list item · `-` between two words |

“Tirez”, “tirer”… (what Whisper often hears instead of “tiret”) also give a dash, but only at the start of a line.

The context tells the command from the ordinary word: “sur ce point virgule” gives `sur ce point,`, while “le point de départ”, “à virgule flottante” or “marquer deux points en fin de match” stay words.

Editing commands:

- “efface le dernier mot”, “efface la phrase”: act on what was just dictated, including during the previous dictation;
- replacements (“Dictation” tab): “git hub = GitHub” types GitHub instead of the words heard;
- “annule”, said alone: undoes the last dictation;
- “ponctuation automatique” / “ponctuation dictée”: switches mode, said alone or within a dictation. Said at the start, the change applies at once (the recording is transcribed again, about 0.4 s more); said at the end, it applies to the next dictation.

Caps Lock is neutralized while typing (then restored), so as not to invert the case of the dictated text.

Each dictation typed adds a line to `~/.local/state/orapheo/latency.csv`: duration of each step (VAD, transcription, typing) and number of characters, never the text. `orapheo stats` summarizes it.

Successive dictations follow on from each other: a capital only at the start of a sentence, and no space before punctuation. The program assumes the cursor has not moved between two dictations; it forgets this context after 5 minutes without dictation.

## License

Orapheo is free software, under the [GNU Affero General Public License v3.0 or later](LICENSE) (AGPL-3.0-or-later). The VS Code extension in `extensions/vscode` is under the MIT licence.

Orapheo {version}: beta version for Linux (COSMIC desktop)
==================================================================

Orapheo is a voice assistant. It was made in French; English works too
(dictation, voice commands, settings window), other languages only for plain dictation.
The language is taken from the system at the first start, English when the system's
language is neither French nor English; it can be changed in the settings window
(« Dictation » tab, « Language »).

  - DICTATION: hold the right Ctrl key, speak, release. The text is typed in the
    window where the cursor is. Say the punctuation: « comma », « period »,
    « new line », « question mark »… (or choose automatic punctuation).
  - COMMANDS: hold the right Shift key, ask (« open the Downloads folder »,
    « turn up the volume », « read me my last mails »…), release. The assistant acts
    and answers aloud.
  - HANDS-FREE (off by default, « Listening » tab): say the assistant's name, then
    your request (« Jason, what time is it? »). « Jason, help » opens the cheat sheet
    of the voice commands; « never mind » stops a request; a confirmation is answered
    by « yes » or « no ».

Tried on Fedora and Pop!_OS with the COSMIC desktop. An NVIDIA card makes the local
transcription fast; without one, prefer an online transcription engine.


Installation
------------
  tar xzf Orapheo-*.tar.gz
  cd Orapheo-*/
  ./install.sh

The script asks for the password (sudo) to:
  - install the system packages: C compiler, PortAudio, wl-clipboard (selection and
    clipboard) and wtype (dnf on Fedora, apt on Pop!_OS, Ubuntu or Debian);
  - add the user to the « input » group;
  - install the udev rule of /dev/uinput.
It then installs uv if missing (after confirmation), then the application with
« uv tool install »: with the GPU when an NVIDIA card is found, otherwise on the
processor. It finally runs « orapheo setup »: launcher in the menu, start with the
session and system checks.
For a new version: extract the new archive and run its install.sh again.
Orapheo was called AIVoiceControl before: install.sh replaces that version and keeps
its settings, keys and journal (the « aivc » command becomes « orapheo »).


After the installation
----------------------
  1. If the script asks for it, log out and log in again (input group).
  2. Start Orapheo from the applications menu. On GNOME, it offers to install the
     AppIndicator extension: without it, GNOME does not show its icon (starting Orapheo
     a second time then opens its settings). It then offers the Window Calls extension:
     without it, it knows little of the open windows and cannot switch between them.
  3. At the very first start, a guide opens and explains everything aloud: the sound, the
     computer's voice, the microphone, the transcription, then a first dictation. The
     models are downloaded meanwhile (about 2 GB in all, Internet is needed).
     To open it again later: icon > « Getting-started guide… ».
  4. Icon in the system tray > « Settings… »:
       - « Listening » tab: choose the microphone, then « Test the microphone »;
       - « Voice commands » tab: enter the OpenRouter key (see below).
  5. Check at any time: ~/.local/bin/orapheo setup --check-only

OpenRouter key (for voice commands): create an account on https://openrouter.ai,
account menu > « Keys » > « Create Key », paste the key (« sk-or-… ») in « Settings… »
> « Voice commands » > « API key ». Free models cost nothing, but the number of
requests per day is limited.

Without an NVIDIA GPU, local transcription is slow: choose the « small » model
(« Transcription » tab), or the « Cloud (OpenAI-compatible API) » engine, for example
Groq (free key on https://console.groq.com; the sound of the dictations is then sent
to it).

Not available in English yet: reading and sending mail with Gmail in the browser (mail
works with Thunderbird). Some messages of the « orapheo » command line and of the action
journal's details are still in French.


What leaves the computer
------------------------
  - Dictation: nothing, unless an online transcription engine is chosen.
  - Voice commands: the text of the request, the title of the window in front and what
    the assistant reads to answer it are sent to the model through OpenRouter; never
    the programs of « Programs never read » (« Desktop » tab).
  - Actions that change or delete something ask for confirmation; everything is noted
    in the « Action journal… » (icon menu).


Reporting a problem
-------------------
Note what you said or did, the time, and what happened. If the problem comes back:
quit the assistant (icon menu > « Quit »), start it again from a terminal with
« ~/.local/bin/orapheo tray », try again and attach what it shows (warnings, never the
dictated text).


Uninstalling
------------
  orapheo setup --remove
  uv tool uninstall orapheo
  (settings: ~/.config/orapheo; models: ~/.cache/huggingface)

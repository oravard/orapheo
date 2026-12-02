# AIVoiceControl

Assistant vocal pour l'ordinateur : dictée dans n'importe quelle application et, à terme, commandes vocales interprétées par un LLM. Linux d'abord, Windows ensuite.

**État : en développement (étape 2, dictée en push-to-talk).** Voir [SPEC.md](SPEC.md) pour les spécifications et [spikes/REPORT.md](spikes/REPORT.md) pour les choix techniques.

## Installation (développement)

Prérequis Linux : [uv](https://docs.astral.sh/uv/) et l'appartenance au groupe `input`. Ce groupe donne accès au raccourci clavier et au clavier virtuel `/dev/uinput`, qui sert à taper le texte. `wtype` est facultatif : il sert de secours.

```bash
uv sync --extra cuda   # sans GPU NVIDIA : uv sync
```

## Commandes de développement

```bash
uv run aivc run                             # dictée : maintenir Ctrl droite, parler, relâcher
uv run aivc devices                         # micros et claviers détectés
uv run aivc transcribe fichier.wav          # transcrire un WAV 16 kHz mono
uv run aivc transcribe --engine openai f.wav  # via une API compatible OpenAI (clé : AIVC_API_KEY)
uv run aivc hotkey                          # afficher les événements du raccourci push-to-talk
uv run aivc type "texte" --delay 3          # taper un texte dans la fenêtre active

uv run pytest                 # tests unitaires
uv run pytest -m gpu          # tests avec le modèle local (GPU)
uv run pytest -m cloud        # tests avec l'API cloud
uv run ruff check . && uv run ruff format --check .
```

## Configuration

Fichier `~/.config/aivoicecontrol/config.toml` (toutes les clés sont facultatives) :

```toml
language = "fr"

[stt]
engine = "local"                 # local | openai
model = "large-v3-turbo"
api_base_url = "https://api.groq.com/openai/v1"
api_model = "whisper-large-v3-turbo"
api_key_file = "~/.config/aivoicecontrol/api-key"

[audio]
input_device = "Razer"           # nom (ou partie du nom) du micro ; absent = micro par défaut

[hotkey]
dictation_key = "KEY_RIGHTCTRL"
min_hold_s = 0.3

[injection]
method = "auto"                  # auto | uinput | wtype
# xkb_layout = "fr"              # disposition du clavier ; absente = détectée (COSMIC, localectl)
# xkb_variant = "oss"

[dictation]
punctuation = "dictee"           # dictee | auto
vocabulary = ["AIVoiceControl", "pytest"]
```

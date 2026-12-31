#!/usr/bin/env bash
# Orapheo installer for Linux (Fedora or Debian/Ubuntu/Pop!_OS, COSMIC desktop).
# Run from the extracted folder:  ./install.sh  (again with a newer archive to update).
# Optional: settings (config.toml next to this script), the OpenRouter key and the Azure voice
# key, taken from files named "openrouter-api-key" and "tts-api-key" placed next to this script
# or next to the archive; without them, the keys are entered in the settings window.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$HERE/orapheo"
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/orapheo"
UDEV_RULE_FILE=/etc/udev/rules.d/70-orapheo-uinput.rules
# The application was named AIVoiceControl until December 2026: an installation of that name is
# replaced (its settings, keys, journal and voice model are kept, moved to the new folders).
OLD_CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/aivoicecontrol"
OLD_UDEV_RULE_FILE=/etc/udev/rules.d/70-aivoicecontrol-uinput.rules
UDEV_RULE='KERNEL=="uinput", SUBSYSTEM=="misc", MODE="0660", GROUP="input", OPTIONS+="static_node=uinput"'
RELOGIN=0
# Messages in French on a French system, in English otherwise
case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in fr*) FR=1 ;; *) FR=0 ;; esac
t() { if ((FR)); then printf '%s' "$1"; else printf '%s' "$2"; fi; }  # t "français" "English"

step() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '\033[1;33m    ! %s\033[0m\n' "$*"; }
ask() {  # ask "question" -> 0 if yes (default yes)
    local r
    read -r -p "    $1 $(t '[O/n]' '[Y/n]') " r || true
    [[ -z "$r" || "$r" =~ ^[OoYy] ]]
}

[[ $EUID -ne 0 ]] || { t "Lancer ce script en utilisateur normal (pas avec sudo) : il demandera sudo quand il faut." "Run this script as a normal user (not with sudo): it will ask for sudo when needed."; echo; exit 1; }
[[ -d "$SRC" ]] || { t "Dossier $SRC introuvable : extraire l'archive complète, puis lancer ./install.sh depuis son dossier." "Folder $SRC not found: extract the whole archive, then run ./install.sh from its folder."; echo; exit 1; }

# --- 1. System packages ----------------------------------------------------------------------
step "$(t "Paquets système (compilateur pour evdev, PortAudio pour le micro, wl-clipboard pour la sélection, wtype en secours)" "System packages (compiler for evdev, PortAudio for the microphone, wl-clipboard for the selection, wtype as a fallback)")"
if command -v dnf >/dev/null; then
    PKGS=(gcc kernel-headers portaudio wl-clipboard wtype)
    MISSING=()
    for p in "${PKGS[@]}"; do rpm -q "$p" >/dev/null 2>&1 || MISSING+=("$p"); done
    if ((${#MISSING[@]})); then
        info "$(t "À installer" "To install") : ${MISSING[*]}"
        sudo dnf install -y "${MISSING[@]}"
    else
        info "$(t "déjà installés" "already installed")"
    fi
elif command -v apt-get >/dev/null; then
    PKGS=(build-essential libportaudio2 libxcb-cursor0 wl-clipboard wtype curl)
    MISSING=()
    for p in "${PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || MISSING+=("$p"); done
    if ((${#MISSING[@]})); then
        info "$(t "À installer" "To install") : ${MISSING[*]}"
        sudo apt-get update
        # wtype may be missing from older releases: optional, retried without it
        if ! sudo apt-get install -y "${MISSING[@]}"; then
            NO_WTYPE=()
            for p in "${MISSING[@]}"; do [[ "$p" == wtype ]] || NO_WTYPE+=("$p"); done
            ((${#NO_WTYPE[@]})) && sudo apt-get install -y "${NO_WTYPE[@]}"
            warn "$(t "wtype non installé (facultatif)" "wtype not installed (optional)")"
        fi
    else
        info "$(t "déjà installés" "already installed")"
    fi
else
    warn "$(t "Gestionnaire de paquets inconnu : installer à la main un compilateur C (gcc), les en-têtes du noyau, PortAudio et wl-clipboard." "Unknown package manager: install by hand a C compiler (gcc), the kernel headers, PortAudio and wl-clipboard.")"
fi

# --- 2. uv -----------------------------------------------------------------------------------
step "$(t "uv (gestionnaire Python)" "uv (Python manager)")"
export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null; then
    info "$(t "uv n'est pas installé. Installation officielle" "uv is not installed. Official installation"): https://docs.astral.sh/uv/"
    if ask "$(t "Installer uv maintenant (dans ~/.local/bin) ?" "Install uv now (in ~/.local/bin)?")"; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
        export PATH="$HOME/.local/bin:$PATH"
    else
        t "uv est nécessaire. Abandon." "uv is needed. Giving up."; echo; exit 1
    fi
fi
info "$(uv --version)"

# --- 3. Keyboard access: input group and /dev/uinput -----------------------------------------
step "$(t "Accès au clavier (groupe input) et au clavier virtuel /dev/uinput" "Keyboard access (input group) and the virtual keyboard /dev/uinput")"
if id -nG "$USER" | tr ' ' '\n' | grep -qx input; then
    info "$(t "déjà membre du groupe input" "already a member of the input group")"
else
    info "$(t "Ajout de $USER au groupe input (lecture du raccourci, saisie du texte)" "Adding $USER to the input group (reading the shortcut, typing the text)")"
    sudo usermod -aG input "$USER"
    RELOGIN=1
fi
if [[ -f "$OLD_UDEV_RULE_FILE" && ! -e "$UDEV_RULE_FILE" ]]; then
    info "$(t "Règle udev renommée (ancien nom AIVoiceControl)" "udev rule renamed (old name AIVoiceControl)"): $UDEV_RULE_FILE"
    sudo mv "$OLD_UDEV_RULE_FILE" "$UDEV_RULE_FILE"
fi
if grep -qs uinput /etc/udev/rules.d/*.rules /usr/lib/udev/rules.d/*.rules /lib/udev/rules.d/*.rules; then
    info "$(t "une règle udev donne déjà accès à /dev/uinput" "a udev rule already gives access to /dev/uinput")"
else
    info "$(t "Installation de la règle udev" "Installing the udev rule") $UDEV_RULE_FILE"
    echo "$UDEV_RULE" | sudo tee "$UDEV_RULE_FILE" >/dev/null
    sudo udevadm control --reload
    sudo modprobe uinput 2>/dev/null || true
    sudo udevadm trigger --name-match=uinput
fi

# --- 4. The application ----------------------------------------------------------------------
step "$(t "Installation d'Orapheo" "Installing Orapheo")"
# The loaded NVIDIA driver, not nvidia-smi: RPM Fusion ships it in a separate package
# (xorg-x11-drv-nvidia-cuda), often not installed.
if [[ -e /proc/driver/nvidia/version ]] || { command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1; }; then
    EXTRAS="cuda,tts"
    GPU_NAME="$(lspci 2>/dev/null | grep -i -m1 'vga.*nvidia\|3d.*nvidia' | sed 's/.*: //')"
    info "$(t "GPU NVIDIA détecté (pilote chargé)" "NVIDIA GPU found (driver loaded)"): ${GPU_NAME:-NVIDIA}"
else
    EXTRAS="tts"
    warn "$(t "Pas de GPU NVIDIA utilisable : la transcription locale tournera sur le processeur (lente)." "No usable NVIDIA GPU: local transcription will run on the processor (slow).")"
    warn "$(t "Conseil : choisir le moteur cloud (Groq) dans la fenêtre de configuration." "Advice: choose the cloud engine (Groq) in the settings window.")"
fi
OLD_TOOL_DIR="$(uv tool dir)/aivoicecontrol"
if [[ -d "$OLD_TOOL_DIR" ]]; then
    info "$(t "Ancienne version trouvée (AIVoiceControl) : remplacée par Orapheo, réglages conservés" "Old version found (AIVoiceControl): replaced by Orapheo, settings kept")"
    pkill -f -- "$OLD_TOOL_DIR/" 2>/dev/null || true  # running: stopped (its python is in that folder)
    uv tool uninstall aivoicecontrol || true
fi
if [[ -d "$OLD_CONF_DIR" && ! -e "$CONF_DIR" ]]; then
    mv "$OLD_CONF_DIR" "$CONF_DIR"
    info "$(t "réglages déplacés dans" "settings moved to") $CONF_DIR"
fi
# Python managed by uv: it carries the headers needed to build evdev. The versions of the
# lock file (constraints.txt, written by scripts/make_beta.py): « uv tool install » ignores uv.lock.
# Installed from its folder: a path with spaces would not do as a requirement.
(cd "$SRC" && uv tool install --force --managed-python --python 3.12 --constraints constraints.txt ".[$EXTRAS]")
ORAPHEO="$(uv tool dir --bin)/orapheo"
[[ -x "$ORAPHEO" ]] || { t "orapheo introuvable après l'installation" "orapheo not found after the installation"; echo " ($ORAPHEO)."; exit 1; }

# --- 5. Settings and keys --------------------------------------------------------------------
step "$(t "Réglages" "Settings")"
mkdir -p "$CONF_DIR"
find_key() {  # find_key name -> path of the key file next to the script or the archive
    local f
    for f in "$HERE/$1" "$HERE/../$1"; do
        [[ -f "$f" ]] && { echo "$f"; return; }
    done
    return 0  # none: an empty answer (a failure would stop the script, set -e)
}
LLM_KEY="$(find_key openrouter-api-key)"
TTS_KEY="$(find_key tts-api-key)"
COPY_CONF=1
if [[ -f "$CONF_DIR/config.toml" && -f "$HERE/config.toml" ]]; then  # only when the archive brings some
    info "$(t "Des réglages existent déjà sur ce PC (prénom, micro, voix…)." "Settings already exist on this PC (name, microphone, voice…).")"
    if ask "$(t "Les remplacer par ceux de l'archive (les actuels sont gardés en config.toml.bak) ?" "Replace them with the archive's (the current ones are kept as config.toml.bak)?")"; then
        cp "$CONF_DIR/config.toml" "$CONF_DIR/config.toml.bak"
        info "$(t "réglages existants sauvegardés dans" "existing settings saved in") $CONF_DIR/config.toml.bak"
    else
        COPY_CONF=0
        info "$(t "réglages actuels conservés" "current settings kept")"
    fi
fi
if ((COPY_CONF)) && [[ -f "$HERE/config.toml" ]]; then
    # a key file line is kept only when that key is provided (section [llm] or [tts])
    awk -v llm="${LLM_KEY:+1}" -v tts="${TTS_KEY:+1}" '
        /^\[/ { section = $0 }
        /^api_key_file/ && ((section == "[llm]" && !llm) || (section == "[tts]" && !tts)) { next }
        { print }' "$HERE/config.toml" > "$CONF_DIR/config.toml"
    info "$(t "réglages copiés dans $CONF_DIR/config.toml (micro : celui par défaut)" "settings copied to $CONF_DIR/config.toml (microphone: the default one)")"
fi
if [[ -n "$LLM_KEY" ]]; then
    install -m 600 "$LLM_KEY" "$CONF_DIR/llm-api-key"
    info "$(t "clé OpenRouter installée dans" "OpenRouter key installed in") $CONF_DIR/llm-api-key"
else
    warn "$(t "Pas de fichier openrouter-api-key trouvé : saisir la clé dans la fenêtre de configuration." "No openrouter-api-key file found: enter the key in the settings window.")"
fi
if [[ -n "$TTS_KEY" ]]; then
    install -m 600 "$TTS_KEY" "$CONF_DIR/tts-api-key"
    info "$(t "clé de la voix Azure installée dans" "Azure voice key installed in") $CONF_DIR/tts-api-key"
else
    warn "$(t "Pas de fichier tts-api-key trouvé : la voix locale lira les réponses (clé Azure à saisir dans la configuration)." "No tts-api-key file found: the local voice will read the answers (Azure key to enter in the settings).")"
fi

# --- 6. Launcher, autostart and checks -------------------------------------------------------
step "$(t "Lanceur, démarrage avec la session, vérification" "Launcher, start with the session, checks")"
"$ORAPHEO" setup || true

step "$(t "Terminé" "Done")"
if ((RELOGIN)); then
    warn "$(t "Fermer la session puis la rouvrir (groupe input), puis lancer Orapheo depuis le menu." "Log out then log in again (input group), then start Orapheo from the menu.")"
else
    info "$(t "Lancer Orapheo depuis le menu des applications (ou : $ORAPHEO tray)." "Start Orapheo from the applications menu (or: $ORAPHEO tray).")"
fi
info "$(t "Au premier lancement, un guide parlé s'ouvre ; les modèles se téléchargent pendant ce temps (environ 2 Go)." "At the first start, a spoken guide opens; the models are downloaded meanwhile (about 2 GB).")"
info "$(t "Le rouvrir plus tard : icône de la barre système > Guide de démarrage…" "To open it again later: system tray icon > Getting-started guide…")"

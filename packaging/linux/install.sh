#!/usr/bin/env bash
# AIVoiceControl installer for Linux (Fedora or Debian/Ubuntu/Pop!_OS, COSMIC desktop).
# Run from the extracted folder:  ./install.sh  (again with a newer archive to update).
# Optional: settings (config.toml next to this script), the OpenRouter key and the Azure voice
# key, taken from files named "openrouter-api-key" and "tts-api-key" placed next to this script
# or next to the archive; without them, the keys are entered in the settings window.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$HERE/aivoicecontrol"
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/aivoicecontrol"
UDEV_RULE_FILE=/etc/udev/rules.d/70-aivoicecontrol-uinput.rules
UDEV_RULE='KERNEL=="uinput", SUBSYSTEM=="misc", MODE="0660", GROUP="input", OPTIONS+="static_node=uinput"'
RELOGIN=0

step() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '\033[1;33m    ! %s\033[0m\n' "$*"; }
ask() {  # ask "question" -> 0 if yes (default yes)
    local r
    read -r -p "    $1 [O/n] " r || true
    [[ -z "$r" || "$r" =~ ^[OoYy] ]]
}

[[ $EUID -ne 0 ]] || { echo "Lancer ce script en utilisateur normal (pas avec sudo) : il demandera sudo quand il faut."; exit 1; }
[[ -d "$SRC" ]] || { echo "Dossier $SRC introuvable : extraire l'archive complète, puis lancer ./install.sh depuis son dossier."; exit 1; }

# --- 1. System packages ----------------------------------------------------------------------
step "Paquets système (compilateur pour evdev, PortAudio pour le micro, wl-clipboard pour la sélection, wtype en secours)"
if command -v dnf >/dev/null; then
    PKGS=(gcc kernel-headers portaudio wl-clipboard wtype)
    MISSING=()
    for p in "${PKGS[@]}"; do rpm -q "$p" >/dev/null 2>&1 || MISSING+=("$p"); done
    if ((${#MISSING[@]})); then
        info "À installer : ${MISSING[*]}"
        sudo dnf install -y "${MISSING[@]}"
    else
        info "déjà installés"
    fi
elif command -v apt-get >/dev/null; then
    PKGS=(build-essential libportaudio2 libxcb-cursor0 wl-clipboard wtype curl)
    MISSING=()
    for p in "${PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || MISSING+=("$p"); done
    if ((${#MISSING[@]})); then
        info "À installer : ${MISSING[*]}"
        sudo apt-get update
        # wtype may be missing from older releases: optional, retried without it
        if ! sudo apt-get install -y "${MISSING[@]}"; then
            NO_WTYPE=()
            for p in "${MISSING[@]}"; do [[ "$p" == wtype ]] || NO_WTYPE+=("$p"); done
            ((${#NO_WTYPE[@]})) && sudo apt-get install -y "${NO_WTYPE[@]}"
            warn "wtype non installé (facultatif)"
        fi
    else
        info "déjà installés"
    fi
else
    warn "Gestionnaire de paquets inconnu : installer à la main un compilateur C (gcc), les en-têtes du noyau, PortAudio et wl-clipboard."
fi

# --- 2. uv -----------------------------------------------------------------------------------
step "uv (gestionnaire Python)"
export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null; then
    info "uv n'est pas installé. Installation officielle : https://docs.astral.sh/uv/"
    if ask "Installer uv maintenant (dans ~/.local/bin) ?"; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
        export PATH="$HOME/.local/bin:$PATH"
    else
        echo "uv est nécessaire. Abandon."; exit 1
    fi
fi
info "$(uv --version)"

# --- 3. Keyboard access: input group and /dev/uinput -----------------------------------------
step "Accès au clavier (groupe input) et au clavier virtuel /dev/uinput"
if id -nG "$USER" | tr ' ' '\n' | grep -qx input; then
    info "déjà membre du groupe input"
else
    info "Ajout de $USER au groupe input (lecture du raccourci, saisie du texte)"
    sudo usermod -aG input "$USER"
    RELOGIN=1
fi
if grep -qs uinput /etc/udev/rules.d/*.rules /usr/lib/udev/rules.d/*.rules /lib/udev/rules.d/*.rules; then
    info "une règle udev donne déjà accès à /dev/uinput"
else
    info "Installation de la règle udev $UDEV_RULE_FILE"
    echo "$UDEV_RULE" | sudo tee "$UDEV_RULE_FILE" >/dev/null
    sudo udevadm control --reload
    sudo modprobe uinput 2>/dev/null || true
    sudo udevadm trigger --name-match=uinput
fi

# --- 4. The application ----------------------------------------------------------------------
step "Installation d'AIVoiceControl"
# The loaded NVIDIA driver, not nvidia-smi: RPM Fusion ships it in a separate package
# (xorg-x11-drv-nvidia-cuda), often not installed.
if [[ -e /proc/driver/nvidia/version ]] || { command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1; }; then
    EXTRAS="cuda,tts"
    GPU_NAME="$(lspci 2>/dev/null | grep -i -m1 'vga.*nvidia\|3d.*nvidia' | sed 's/.*: //')"
    info "GPU NVIDIA détecté (pilote chargé) : ${GPU_NAME:-carte NVIDIA}"
else
    EXTRAS="tts"
    warn "Pas de GPU NVIDIA utilisable : la transcription locale tournera sur le processeur (lente)."
    warn "Conseil : choisir le moteur cloud (Groq) dans la fenêtre de configuration."
fi
# Python managed by uv: it carries the headers needed to build evdev. The versions of the
# lock file (constraints.txt, written by scripts/make_beta.py): « uv tool install » ignores uv.lock.
# Installed from its folder: a path with spaces would not do as a requirement.
(cd "$SRC" && uv tool install --force --managed-python --python 3.12 --constraints constraints.txt ".[$EXTRAS]")
AIVC="$(uv tool dir --bin)/aivc"
[[ -x "$AIVC" ]] || { echo "aivc introuvable après l'installation ($AIVC)."; exit 1; }

# --- 5. Settings and keys --------------------------------------------------------------------
step "Réglages"
mkdir -p "$CONF_DIR"
find_key() {  # find_key name -> path of the key file next to the script or the archive
    local f
    for f in "$HERE/$1" "$HERE/../$1"; do
        [[ -f "$f" ]] && { echo "$f"; return; }
    done
}
LLM_KEY="$(find_key openrouter-api-key)"
TTS_KEY="$(find_key tts-api-key)"
COPY_CONF=1
if [[ -f "$CONF_DIR/config.toml" ]]; then
    info "Des réglages existent déjà sur ce PC (prénom, micro, voix…)."
    if ask "Les remplacer par ceux de l'archive (les actuels sont gardés en config.toml.bak) ?"; then
        cp "$CONF_DIR/config.toml" "$CONF_DIR/config.toml.bak"
        info "réglages existants sauvegardés dans $CONF_DIR/config.toml.bak"
    else
        COPY_CONF=0
        info "réglages actuels conservés"
    fi
fi
if ((COPY_CONF)) && [[ -f "$HERE/config.toml" ]]; then
    # a key file line is kept only when that key is provided (section [llm] or [tts])
    awk -v llm="${LLM_KEY:+1}" -v tts="${TTS_KEY:+1}" '
        /^\[/ { section = $0 }
        /^api_key_file/ && ((section == "[llm]" && !llm) || (section == "[tts]" && !tts)) { next }
        { print }' "$HERE/config.toml" > "$CONF_DIR/config.toml"
    info "réglages copiés dans $CONF_DIR/config.toml (micro : celui par défaut)"
fi
if [[ -n "$LLM_KEY" ]]; then
    install -m 600 "$LLM_KEY" "$CONF_DIR/llm-api-key"
    info "clé OpenRouter installée dans $CONF_DIR/llm-api-key"
else
    warn "Pas de fichier openrouter-api-key trouvé : saisir la clé dans la fenêtre de configuration."
fi
if [[ -n "$TTS_KEY" ]]; then
    install -m 600 "$TTS_KEY" "$CONF_DIR/tts-api-key"
    info "clé de la voix Azure installée dans $CONF_DIR/tts-api-key"
else
    warn "Pas de fichier tts-api-key trouvé : la voix locale lira les réponses (clé Azure à saisir dans la configuration)."
fi

# --- 6. Launcher, autostart and checks -------------------------------------------------------
step "Lanceur, démarrage avec la session, vérification"
"$AIVC" setup || true

step "Terminé"
if ((RELOGIN)); then
    warn "Fermer la session puis la rouvrir (groupe input), puis lancer AIVoiceControl depuis le menu."
else
    info "Lancer AIVoiceControl depuis le menu des applications (ou : $AIVC tray)."
fi
info "Au premier lancement, les modèles se téléchargent (environ 2 Go) : la première dictée est lente."
info "Choisir le micro dans la fenêtre de configuration (icône de la barre système)."

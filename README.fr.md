# Orapheo

[English](README.md) · **Français**

Assistant vocal pour l'ordinateur, en français (et en anglais) :

- **dictée** dans n'importe quelle application, transcrite sur l'ordinateur (Whisper) ;
- **commandes vocales** interprétées par un modèle de langage, qui agit sur le bureau par des outils (MCP) : fichiers, applications, fenêtres, mails, système, documents… et répond à voix haute ;
- **mode mains libres** : l'assistant se réveille à son prénom (« Jason » par défaut).

Linux d'abord (bureau COSMIC, essayé sur Fedora et Pop!_OS), Windows 11 ensuite.

**Pourquoi ce projet :**

- **logiciel libre et open source** (licence AGPL-3.0) : chacun peut vérifier ce que fait l'assistant ;
- **Linux d'abord, Windows aussi**, et **le français au même niveau que l'anglais** ;
- **on sait quand et où partent les données** : pour la transcription, le modèle de langage et la voix, l'utilisateur choisit le fonctionnement qui convient à ses exigences de confidentialité ;
- **à long terme**, si la communauté des utilisateurs permet de le financer : un seul compte sur orapheo.org pour tout régler, et un serveur auto-hébergé en Europe, avec la confidentialité garantie, pour les étages qu'on ne fait pas tourner sur sa machine.

La vision complète : [VISION.fr.md](VISION.fr.md).

**État : version bêta (0.1.0).** La dictée, les commandes vocales, le mode mains libres et la version anglaise sont utilisables au quotidien ; la version Windows est en cours d'essai chez des bêta-testeurs. Voir [SPEC.md](SPEC.md) pour les spécifications, [PLAN.md](PLAN.md) pour l'avancement et [spikes/REPORT.md](spikes/REPORT.md) pour les choix techniques.

## En bref

| Geste | Effet |
|---|---|
| Tenir **Ctrl droite**, parler, relâcher | Dictée : le texte est tapé là où se trouve le curseur |
| Deux appuis brefs sur **Ctrl droite** | Dictée en flux (le texte est tapé pendant qu'on parle) ; un appui l'arrête |
| Tenir **Maj droite**, demander, relâcher | Commande vocale (« ouvre le dossier Téléchargements », « monte le son », « lis-moi mes derniers mails ») |
| « **Jason**, … » (mains libres, désactivé par défaut) | Commande vocale sans clavier ; « Jason, dictée » … « Jason, c'est fini » pour dicter ; « laisse tomber » arrête tout ; « oui » / « non » répond à une confirmation |

Les touches se changent dans la configuration (onglet « Écoute »). L'icône de la barre système (`orapheo tray`) donne accès à la **Configuration…**, au **Journal des actions…**, à l'**Aide-mémoire…** (tout ce que l'on peut dire), aux **Tâches programmées…**, aux **Macros…**, au mode **Mains libres**, aux **Réponses à voix haute**, à **Nouvelle conversation**, **Relancer** et **Quitter**. Lancer Orapheo une seconde fois ouvre la configuration de celui qui tourne, où se trouve aussi **Quitter Orapheo**.

**GNOME** n'affiche pas les icônes de la barre système sans extension (Ubuntu la fournit, Fedora et Debian non). Orapheo le voit au lancement et propose d'installer [AppIndicator and KStatusNotifierItem Support](https://extensions.gnome.org/extension/615/appindicator-support/) : GNOME la télécharge après votre accord. Autre moyen : `sudo dnf install gnome-shell-extension-appindicator` (ou `apt`), puis fermer et rouvrir la session ; Orapheo propose alors de l'activer.

GNOME ne dit pas non plus quelles fenêtres sont ouvertes, ni laquelle est au premier plan (« corrige ce document », « ferme ça »). Orapheo propose de la même façon l'extension [Window Calls](https://extensions.gnome.org/extension/4724/window-calls/). À savoir : avec elle, les autres programmes de la session peuvent aussi lire les titres des fenêtres, les déplacer et les fermer.

Une extension GNOME ne fonctionne qu'avec les versions de GNOME qu'elle annonce. Orapheo le vérifie avant de l'installer et le dit après une mise à jour de GNOME. Sans Window Calls, il se renseigne auprès des applications par l'accessibilité : la fenêtre au premier plan est connue pour LibreOffice, Firefox et les applications de GNOME, pas pour VSCodium, et il ne peut ni changer de fenêtre ni en fermer.

**KDE Plasma** (essayé avec Plasma 6.8 sur Fedora) n'a besoin d'aucune extension : l'icône s'affiche, et Orapheo demande les fenêtres ouvertes à KWin, le gestionnaire de fenêtres de KDE.

## Installation depuis l'archive bêta

C'est la façon d'installer l'assistant sur un autre ordinateur, sans le dépôt ni les outils de développement. L'archive contient les sources, les versions exactes des bibliothèques (celles de `uv.lock`), l'installateur du système et sa notice ; aucune clé ni aucun réglage.

### Fabriquer l'archive

Depuis le dépôt :

```bash
uv run python scripts/make_beta.py                          # dernier commit, archives Linux et Windows
uv run python scripts/make_beta.py --platform linux         # un seul système (linux | windows)
uv run python scripts/make_beta.py --commit d829c07         # un autre commit
uv run python scripts/make_beta.py --worktree               # fichiers actuels, même non commités (pour un essai)
uv run python scripts/make_beta.py --out ~/Bureau           # autre dossier de sortie
```

Les archives sont écrites dans `~/orapheo-export/` : `Orapheo-<version>-<commit>-linux.tar.gz` et `Orapheo-<version>-<commit>-windows.zip`. Le script prévient si des modifications non commitées n'y figurent pas. Chacune contient un dossier `Orapheo-<version>-<commit>/` avec l'installateur, la notice (`LISEZMOI.txt`, plus `README.txt` en anglais pour Linux), `VERSION.txt` et le dossier `orapheo/` (sources et `constraints.txt`).

### Publier une version

Le numéro de version est écrit à un seul endroit, `__version__` dans `src/orapheo/__init__.py` ; la fenêtre de réglages l'affiche en bas, avec le commit. Une version est publiée volontairement, après les essais, sous forme de release GitHub portant les deux archives :

```bash
uv run python scripts/release.py minor --dry-run   # vérifications et résumé, rien de modifié
uv run python scripts/release.py minor             # 0.1.0 → 0.2.0 (aussi : patch, major)
```

Le premier lancement écrit un brouillon des notes, `release-notes/<version>.md`, avec les commits depuis la release précédente : les rédiger pour les utilisateurs, sous `## Français` et `## English`, supprimer la ligne de brouillon, puis relancer. Le script vérifie la branche (`main`, tout commité, pas en retard sur GitHub), lance les tests, augmente le numéro, fait le commit « Release X.Y.Z » et le tag `vX.Y.Z`, construit les archives depuis le tag (avec `SHA256SUMS`) puis, après confirmation, pousse et crée la release avec `gh`. En cas de refus, le commit et le tag sont défaits. `--system-step` marque une version dont l'installation demande la partie système de l'installateur (nouveau paquet système, règle udev).

### Linux

Prérequis : un bureau COSMIC (Fedora, Pop!_OS, Ubuntu ou Debian), Internet pendant l'installation et le premier lancement. Une carte NVIDIA rend la transcription locale rapide.

```bash
tar xzf Orapheo-*-linux.tar.gz
cd Orapheo-*/
./install.sh
```

Le script, lancé en utilisateur normal, demande le mot de passe (sudo) pour installer les paquets système (compilateur C, PortAudio, wl-clipboard, wtype ; `dnf` ou `apt`), ajouter l'utilisateur au groupe `input` et installer la règle udev de `/dev/uinput`. Il installe ensuite [uv](https://docs.astral.sh/uv/) s'il manque (après confirmation), puis l'application avec `uv tool install` (avec le GPU si une carte NVIDIA est détectée, sinon sur le processeur), et lance enfin `orapheo setup` : lanceur dans le menu, démarrage avec la session, vérification du système.

Facultatif, pour préparer une installation : placer à côté de `install.sh` (ou de l'archive) un fichier `openrouter-api-key` et un fichier `tts-api-key` (voix Azure) contenant les clés, et à côté de `install.sh` un `config.toml` de réglages. Le script les copie dans `~/.config/orapheo/` (des réglages déjà présents ne sont remplacés qu'après accord, et gardés en `config.toml.bak`). Sans eux, les clés se saisissent dans la fenêtre de configuration.

### Windows

Prérequis : Windows 11 64 bits (Windows 10 non essayé), Internet pendant l'installation et le premier lancement.

1. Extraire toute l'archive (clic droit sur le `.zip` › « Extraire tout… »).
2. Double-cliquer sur `Installer.cmd` dans le dossier extrait (si Windows affiche « Windows a protégé votre ordinateur » : « Informations complémentaires » › « Exécuter quand même »).
3. Répondre aux questions (Entrée = oui). Le script installe, après accord, le runtime Visual C++ s'il est absent ou trop ancien, uv puis l'application (dans le dossier de l'utilisateur, sans droits d'administrateur), avec une entrée dans le menu Démarrer et le démarrage avec Windows.

Désinstallation : `Desinstaller.cmd` dans le même dossier. Réglages et clés dans `%APPDATA%\orapheo`, journal dans `%LOCALAPPDATA%\orapheo\orapheo.log`.

Sous Windows, le démarrage de GIMP et de son greffon à la demande, celui de Blender et l'installation de son extension, et l'acceptation des propositions de Symbolical à la voix ne sont pas encore disponibles.

### Après l'installation

1. Linux : si le script le demande, fermer la session puis la rouvrir (groupe `input`).
2. Lancer Orapheo depuis le menu des applications.
3. Au tout premier lancement, un guide s'ouvre et explique tout à voix haute : le son, la voix de l'ordinateur, le micro, la transcription, puis une première dictée. Les modèles se téléchargent pendant ce temps (environ 2 Go, 4 Go avec une carte NVIDIA sous Windows). Fermé en cours de route, il est proposé de nouveau au lancement suivant ; plus tard, icône › « Guide de démarrage… », où l'on peut choisir une étape.
4. Icône › « Configuration… » : onglet « Commandes vocales » pour la clé OpenRouter ; le micro se change dans l'onglet « Écoute ».
5. Vérifier à tout moment (Linux) : `~/.local/bin/orapheo setup --check-only`.

**Clé OpenRouter** (commandes vocales seulement ; la dictée n'en a pas besoin) : créer un compte sur <https://openrouter.ai>, menu du compte › « Keys » › « Create Key », coller la clé (`sk-or-…`) dans « Configuration… » › « Commandes vocales » › « Clé API ». Ou, sans rien copier : « Se connecter à OpenRouter… » (même onglet, ou étape « Choix de la voix » du guide) ouvre le navigateur, et la clé arrive toute seule une fois l'accord donné. Les modèles gratuits ne coûtent rien, mais le nombre de demandes par jour est limité.

**Sans carte NVIDIA**, la transcription locale est lente : choisir le modèle `small` (onglet « Transcription », qui indique si la carte graphique est utilisée et mesure la vitesse de chaque modèle), ou le moteur « Cloud (API compatible OpenAI) », par exemple Groq (clé gratuite sur <https://console.groq.com> ; le son des dictées lui est alors envoyé).

**Mise à jour** : toutes les 12 heures, l'assistant regarde la dernière version publiée sur GitHub (GitHub voit seulement l'adresse de l'ordinateur et « Orapheo/<version> »). Quand il en trouve une plus récente, il le signale une fois et ajoute au menu de l'icône « Mise à jour X.Y.Z disponible… » : sa fenêtre montre les nouveautés et propose « Installer », « Plus tard » ou « Ignorer cette version ». Rien n'est installé sans accord. Sous Linux, « Installer » télécharge l'archive de la version, vérifie son empreinte (SHA-256), puis attend que l'assistant soit libre (ni dictée, ni commande, ni conversation, ni voix en cours, aucune tâche programmée dans les 5 minutes, fenêtre de réglages fermée) : il se ferme alors, la nouvelle version s'installe avec les mêmes options (GPU ou non) et l'assistant redémarre, indisponible une minute environ, puis annonce « Orapheo mis à jour en version X.Y.Z ». Si l'installation ou le démarrage échoue, la version précédente est remise et relancée, et le dit (détails dans `~/.local/state/orapheo/update.log`). « Installer » ouvre plutôt la page de la version (extraire sa nouvelle archive et relancer son `install.sh` ou `Installer.cmd` ; les réglages sont conservés) sous Windows, pour une version qui demande la partie système de l'installateur, ou quand l'assistant a été lancé depuis un terminal ou avec `-v`. Le bas de la fenêtre de réglages montre la version installée, la case « Chercher les nouvelles versions » et le bouton « Rechercher » (`[update] check = false` dans le fichier de réglages : aucune recherche). Lancé depuis le dépôt (`uv run`), l'assistant ne cherche que sur demande.

**Désinstallation (Linux)** : `orapheo setup --remove`, puis `uv tool uninstall orapheo` (réglages dans `~/.config/orapheo`, modèles dans `~/.cache/huggingface`).

## Installation depuis les sources

Prérequis Linux : [uv](https://docs.astral.sh/uv/) et l'appartenance au groupe `input` (raccourci clavier et clavier virtuel `/dev/uinput`, qui sert à taper le texte ; `wtype` sert de secours). Depuis le dossier du projet :

```bash
uv tool install '.[cuda,tts]'  # sans GPU NVIDIA : uv tool install '.[tts]'
orapheo setup                     # menu des applications, démarrage avec la session, vérification du système
```

L'option `tts` lit à voix haute les réponses aux commandes vocales avec [Pocket TTS](https://github.com/kyutai-labs/pocket-tts) de Kyutai (code MIT, modèle CC BY 4.0, voix « estelle » CC0), sur le processeur. Elle ajoute PyTorch (version processeur, environ 1 Go) ; le modèle se télécharge au premier lancement. Sans elle, les réponses restent affichées en notification. D'autres voix, en ligne et gratuites, se choisissent dans la configuration (voix d'OpenRouter avec la même clé que le modèle, voix Azure avec leur propre clé).

`orapheo setup` vérifie l'accès au clavier, à `/dev/uinput`, au micro et au GPU, ainsi que l'affichage de l'icône par le bureau, et indique les commandes à lancer s'il manque quelque chose (par exemple la règle udev pour `/dev/uinput`). Options : `--no-autostart` (pas de démarrage avec la session), `--check-only` (vérification seule), `--remove` (retirer le lanceur et le démarrage automatique).

Mise à jour après une modification du code : `uv tool install --reinstall '.[cuda,tts]'`. Désinstallation : `orapheo setup --remove`, puis `uv tool uninstall orapheo`.

Une seule instance tourne à la fois (sinon chaque dictée serait tapée deux fois) : arrêter la version installée avant de lancer `uv run orapheo tray`.

## Développement

```bash
uv sync --extra cuda --extra tts   # sans GPU NVIDIA : uv sync --extra tts
```

Attention : `uv add` resynchronise l'environnement sans les options. Relancer ensuite `uv sync --extra cuda --extra tts`, sinon la transcription sur GPU échoue (`libcublas.so.12` introuvable).

```bash
uv run orapheo tray                            # l'assistant complet : icône dans la barre système, fenêtre de configuration
uv run orapheo run                             # dictée en ligne de commande : maintenir Ctrl droite, parler, relâcher
uv run orapheo ask "cherche la météo à Lyon"    # commande interprétée par le LLM, qui appelle les outils (MCP)
uv run orapheo ask --service "…"               # confiée à l'assistant qui tourne, comme si elle était dite
uv run orapheo journal                         # dernières commandes et actions effectuées (-n 50 : davantage ; --stats : jetons envoyés, par modèle et par famille d'action ; --days 3 : les 3 derniers jours)
uv run orapheo say "Il te reste 52 Go libres."  # lire un texte à voix haute, comme les réponses (--voice …)
uv run orapheo voice                           # le prénom enregistré dans la voix de l'utilisateur (ou le fabriquer depuis des WAV)
uv run orapheo transcribe fichier.wav          # transcrire un WAV 16 kHz mono (--raw : sans post-traitement ; --translate en)
uv run orapheo transcribe --engine openai f.wav  # via une API compatible OpenAI (clé : ORAPHEO_API_KEY)
uv run orapheo stats                           # latences des dictées passées, par moteur et par longueur
uv run orapheo devices                         # micros et claviers détectés
uv run orapheo hotkey                          # événements du raccourci (--key KEY_RIGHTSHIFT : une autre touche)
uv run orapheo type "texte" --delay 3          # taper un texte dans la fenêtre active (\n : saut de ligne ; --key-delay ms)
uv run orapheo setup --check-only              # vérifier droits, micro, GPU

uv run pytest                 # tests unitaires
uv run pytest -m gpu          # tests avec le modèle local (GPU)
uv run pytest -m cloud        # tests avec les API en ligne
uv run ruff check . && uv run ruff format --check .
```

Autres scripts : `scripts/make_beta.py` (archives des bêta-testeurs, ci-dessus), `scripts/release.py` (publier une version, ci-dessus), `scripts/i18n.py` (catalogues de traduction), `scripts/corpus_en.py` et `scripts/record_corpus.py` (corpus audio d'essai), `scripts/check_vscode.py` (extension VS Code). L'extension VS Code / VSCodium de l'assistant est dans [extensions/vscode/](extensions/vscode/).

## Configuration

Tous les réglages courants se font dans la fenêtre de configuration (icône › « Configuration… »), en sept onglets : **Dictée**, **Transcription**, **Écoute** (micro, touches, mains libres, enregistrement de la voix), **Commandes vocales** (modèles, clé, voix), **Autorisations**, **Bureau** (ce que l'assistant peut lire ; applications utilisées par usage, avec sous chacune ce que l'assistant en fait et un lien vers ses propres outils ; mail avec Thunderbird, Gmail ou MailCraft), **Applications pilotées**.

Elle enregistre le fichier `~/.config/orapheo/config.toml` (Windows : `%APPDATA%\orapheo\config.toml`) en conservant ses commentaires. Seules les valeurs différentes des valeurs par défaut sont enregistrées : les améliorations des valeurs par défaut s'appliquent ainsi aux installations existantes. On peut aussi l'éditer à la main (toutes les clés sont facultatives) :

```toml
language = "fr"                  # fr | en (sinon : dictée simple) ; par défaut, la langue du système

[stt]
engine = "local"                 # local | openai
model = "large-v3-turbo"
api_base_url = "https://api.groq.com/openai/v1"
api_model = "whisper-large-v3-turbo"

[audio]
input_device = "Razer"           # nom (ou partie du nom) du micro ; absent = micro par défaut

[hotkey]
dictation_key = "KEY_RIGHTCTRL"
command_key = "KEY_RIGHTSHIFT"   # "" : pas de touche des commandes
min_hold_s = 0.3

[wake]                           # mains libres
enabled = false
name = "Jason"
follow_up_s = 6.0                # après une réponse, une suite sans redire le prénom
max_request_s = 45.0             # une demande mains libres plus longue est abandonnée (non envoyée)
bare_commands = "off"            # "on" : « plus haut » / « plus bas » dits seuls, sans le prénom
# bare_phrases = { pageup = ["monte"], pagedown = ["descends"] }   # d'autres mots pour ces commandes

[injection]
method = "auto"                  # auto | uinput | wtype (Windows : clipboard | sendinput)
key_delay_ms = 0.5               # pause entre événements clavier ; à 0, des caractères se perdent
# xkb_layout = "fr"              # disposition du clavier ; absente = détectée (KDE, GNOME, COSMIC, localectl)
# xkb_variant = "oss"

[dictation]
punctuation = "dictee"           # dictee | auto
vocabulary = ["Orapheo", "pytest", "Jean"]  # termes et noms propres, avec leur casse
replacements = ["gite hub = GitHub"]  # mots entendus = mots tapés à la place
nonbreaking_spaces = true        # espaces insécables avant ; : ! ? % et dans « »
typographic_apostrophe = true    # ’ au lieu de '
translate_to = ""                # dictée traduite par le modèle avant d'être tapée (« en »…)

[llm]
api_base_url = "https://openrouter.ai/api/v1"
models = ["nvidia/nemotron-3.5-super-vl:free", "nvidia/nemotron-3-ultra-550b-a55b:free", "nvidia/nemotron-3.5-lightning:free"]  # essayés dans l'ordre
eu_servers = false               # OpenRouter : un modèle qui a des serveurs en Europe y tourne
quick_paths = true               # commandes fréquentes faites sans le modèle
context_exchanges = 5            # échanges récents donnés au modèle
answer_timeout_s = 90.0          # au-delà (réflexion comprise), le modèle suivant prend la main

[tts]
enabled = true
voice = "estelle"                # Pocket TTS, « openrouter/heygen-nadine »…, ou voix Azure (« fr-FR-DeniseNeural »)
filler_delay_s = 3.0             # phrase d'attente si la réponse tarde ; 0 : jamais

[desktop]
read_windows = true              # l'assistant lit le contenu des fenêtres (accessibilité)
hide_background_tabs = true      # titres des onglets non affichés non transmis
window_context = true            # chaque demande accompagnée du programme et du titre de la fenêtre au premier plan
tidy_up = true                   # ce qu'une demande ouvre comme moyen (onglet de recherche…) refermé à la fin
show_activity = true             # cadre autour de la fenêtre où l'assistant travaille (Linux)
gmail = ""                       # adresse du compte Gmail lu dans le navigateur (Messagerie : Gmail) ; vide : Thunderbird
# never_read = ["keepass", "bitwarden", …]  # programmes jamais lus
# apps = { browser = "system" }  # demandes génériques : application choisie, ou celle du système

[mcp]
builtin = ["web", "files", "documents", "apps", "system", "processes", "session", "desktop", "mail"]
# [[mcp.servers]]                # autres serveurs MCP (stdio), ou collés en JSON dans l'onglet « Applications pilotées »
# name = "exemple"
# command = "npx"
# args = ["-y", "@exemple/serveur-mcp"]
```

Les clés sont dans des fichiers à côté de la configuration (`llm-api-key`, `tts-api-key`, `api-key` pour la transcription en ligne), écrits par la fenêtre de configuration, ou dans les variables `ORAPHEO_LLM_API_KEY`, `ORAPHEO_TTS_API_KEY`, `ORAPHEO_API_KEY`.

## Commandes vocales

Une commande (touche Maj droite, prénom, ou `orapheo ask "…"`) part au modèle de langage (OpenRouter par défaut, modèles gratuits essayés dans l'ordre), qui appelle des outils exposés par des serveurs MCP et répond brièvement (« C'est fait. ») ; une erreur ou un refus est expliqué. Les échanges récents sont gardés quelques minutes : « et va sur le site de la météo » prolonge la demande précédente. Une demande en plusieurs étapes est planifiée puis menée jusqu'au bout.

### Outils fournis

⚠ : outil à risque (confirmé ou interdit selon le modèle, voir « Autorisations »).

| Serveur | Outils | Effet |
|---|---|---|
| `web` | `web_search`, `open_url` | recherche ouverte dans le navigateur (DuckDuckGo ; autre moteur : `ORAPHEO_SEARCH_URL="https://…?q={query}"`), un onglet par demande, page lue une fois chargée ; ouvrir une adresse |
| `files` | `search_files`, `open_path` | fichiers par nom, type, date, taille ou contenu ; ouvrir un fichier ou un dossier, avec l'application choisie pour son type ou celle que nomme la demande |
| `files` | `create_folder`, `copy_path` | créer un dossier, copier sans écraser |
| `files` | `write_text_file` ⚠, `move_path` ⚠, `trash_path` ⚠ | écrire un fichier texte, déplacer ou renommer, mettre à la corbeille (récupérable) |
| `documents` | `read_document`, `save_corrected_copy`, `export_pdf` | lire un document (Writer, Word, PDF…), en enregistrer une copie corrigée, l'exporter en PDF (LibreOffice) |
| `apps` | `launch_app`, `open_project` | lancer une application (« navigateur », « tableur »… : l'application choisie pour cet usage) et dire quelle fenêtre s'est ouverte ; ouvrir un projet dans VS Code ou VSCodium |
| `system` | `system_status`, `disk_usage`, `service_status`, `network_status` | état de l'ordinateur, des disques, des services et du réseau |
| `processes` | `list_processes`, `signal_process` ⚠ | programmes qui tournent ; en arrêter un |
| `session` | `session_info`, `lock_screen`, `volume`, `keep_awake`, `power_action` ⚠, `cancel_power_action` | session, verrouillage, volume, empêcher la mise en veille, éteindre ou mettre en veille (et l'annuler) |
| `desktop` | `list_windows`, `focus_window`, `read_window` | fenêtres ouvertes ; mettre une fenêtre au premier plan ; lire son contenu (boutons, champs, liens, textes, numérotés ; une page web entière) |
| `desktop` | `act` ⚠, `press_keys` ⚠, `type_text` ⚠ | cliquer, saisir, cocher un élément de la dernière fenêtre lue ; remplacer, supprimer ou insérer un passage d'un document ; touches ou texte dans la bonne fenêtre |
| `desktop` | `show_numbers`, `hide_numbers`, `click_number` ⚠ | un numéro sur tout ce qui se clique dans la fenêtre au premier plan ; cliquer celui que vous dites (Linux) |
| `desktop` | `get_selection`, `replace_selection` ⚠, `get_clipboard`, `copy_to_clipboard` | texte sélectionné (« corrige ça », « traduis ça ») et presse-papiers |
| `mail` | `find_contact`, `list_emails`, `read_email`, `save_attachment` | contacts (carnets de Thunderbird), messages reçus, pièces jointes |
| `mail` | `compose_email`, `reply_email`, `send_email` ⚠, `send_open_email` ⚠ | nouveau message ou réponse remplis dans la messagerie ; l'envoyer |

Le mail passe par Thunderbird, ou par Gmail dans le navigateur (onglet « Bureau », Messagerie : « Gmail (dans le navigateur) », puis l'adresse du compte et le bouton « Vérifier » ; `[desktop] gmail` ; « ouvre la messagerie » ouvre alors Gmail ; le navigateur garde le compte connecté, l'assistant ne reçoit jamais de mot de passe ; Gmail en français ou en anglais, quelle que soit la langue de l'assistant).

L'assistant a aussi ses propres outils : changer ses réglages à la voix (voix, réponses à voix haute, ponctuation, modèle, autorisations, application par défaut, dictée traduite), programmer des rappels et des tâches, lancer des macros, planifier une demande longue.

Les projets sont cherchés dans `~/workspace`, `~/projets`, `~/dev`… ou dans `ORAPHEO_PROJECT_DIRS` (dossiers séparés par `:`). L'éditeur par défaut est le premier installé de VS Code puis VSCodium, ou `ORAPHEO_EDITOR` (`vscode`, `vscodium` ou une commande).

### Commandes rapides, macros et tâches programmées

- **Commandes rapides** : les demandes fréquentes et sans ambiguïté (l'heure, la date, verrouiller l'écran, le son, la mise en veille, ouvrir un dossier, lancer ou fermer une application) sont reconnues sur l'ordinateur et faites sans le modèle : réponse immédiate, aucune requête consommée, fonctionnement hors ligne. Dans le doute, la demande va au modèle. On peut en ajouter : « retiens ça comme commande rapide ».
- **Numéros à l'écran** (Linux) : « montre les numéros » pose un numéro sur chaque bouton, lien ou champ de la fenêtre au premier plan ; « clique 12 », « ouvre le 12 » (double-clic), « cache les numéros ». Rien n'est envoyé au modèle. Les numéros disparaissent après le clic, dès que la fenêtre change ou défile, ou au bout d'une minute. Un clic qui enverrait, supprimerait ou paierait est demandé, comme toujours. Sans effet dans les applications COSMIC, qui ne décrivent pas leurs fenêtres ; sous GNOME, il faut l'extension Window Calls.
- **Fenêtre où l'assistant travaille** (Linux) : pendant une demande, un cadre entoure la fenêtre au premier plan, avec « Orapheo lit », « Orapheo agit » ou « Orapheo attend votre accord ». Case à décocher dans les réglages, onglet « Bureau ». Sous GNOME, il faut l'extension Window Calls.
- **Macros** : « quand je dis "prépare le TP", tu crées le dossier, tu copies le modèle et tu ouvres le sujet ». La macro est traduite une fois en une suite d'étapes, montrée pour validation, puis rejouée à sa phrase. Une étape peut dépendre d'une condition : « ouvre la page des bugs, si elle affiche un nouveau bug envoie un mail à…, sinon verrouille l'écran » ; si l'assistant ne peut pas vérifier la condition, il ne fait ni l'un ni l'autre et vous le dit. Listées, modifiées et supprimées à la voix ou dans la fenêtre « Macros… ».
- **Tâches programmées** : « rappelle-moi dans 10 minutes de sortir le linge », « dans 20 minutes, ferme Firefox », « préviens-moi à chaque nouveau mail », « tous les jours à 8 h 30, vérifie… ». Gardées après un redémarrage (un rappel manqué est dit au démarrage), listées et annulées à la voix ou dans la fenêtre « Tâches programmées… ». Une tâche répétée n'appelle que des outils en lecture seule.
- **Travaux confiés à Claude Code** (à activer dans l'onglet « Applications pilotées ») : « demande à Claude de corriger ce bogue ». Le Claude Code que vous avez installé et connecté travaille en arrière-plan dans le dossier du projet (celui ouvert dans l'éditeur, ou nommé), et l'assistant annonce la fin, ou sa question, à voix haute ; « où en est Claude ? », « demande-lui aussi d'ajouter un test », « arrête Claude ». Chaque travail est demandé avant d'être lancé ; Claude Code ne fait ni commit ni push. Les fichiers qu'il lit sont envoyés à Anthropic, et le travail compte dans votre forfait Claude. Essayé sous Linux seulement.
- **Bureau rangé** : ce qu'une demande a ouvert seulement pour y arriver (l'onglet d'une recherche, une page lue) est refermé à la fin ; ce que l'utilisateur voulait voir reste ouvert.

### Applications pilotées

Certains logiciels ont leur propre serveur MCP, qui les pilote bien plus sûrement que leurs fenêtres. L'onglet « Applications pilotées » présente le **catalogue** des logiciels essayés avec l'assistant (installés ou non : un logiciel absent est grisé, avec ce qu'il apporte), avec une installation guidée de leur serveur :

| Application | Serveur | Ce qu'il permet |
|---|---|---|
| LibreOffice Writer, Calc et Impress | extension Nelson MCP | lire tout un document, le corriger en suivi des modifications, l'exporter ; lire et remplir un classeur, formules, tri, mise en forme, graphiques ; lire et corriger une présentation, ajouter des diapositives, notes de l'orateur, transitions |
| GIMP | gimp3-mcp | ouvrir l'image à retoucher et la modifier ; GIMP et son greffon démarrés à la demande (Linux) |
| VS Code / VSCodium | extension de l'assistant ([extensions/vscode/](extensions/vscode/)) | modifier le code en modifications numérotées que l'on accepte ou rejette (« valide » / « abandonne ») |
| Symbolical | `symbolical mcp` | modifier une feuille de calcul ; la proposition s'accepte ou se rejette à la voix (Linux) |
| Blender | blender-mcp de Blender Lab, avec son extension MCP (installée depuis l'onglet) | regarder et modifier la scène 3D (objets, matériaux, animation, rendu) par du code Python exécuté dans Blender, chaque modification annulable par Ctrl+Z ; ouvrir un fichier .blend (jamais par-dessus des modifications non enregistrées) ; Blender démarré à la demande (Linux) |
| MailCraft | `mailcraft-cli mcp`, livré avec l'application | lire, chercher, répondre et envoyer des mails, ranger, contacts, agenda et tâches, dans sa fenêtre ; choisi comme messagerie (onglet « Bureau »), il remplace les outils de mail de Thunderbird/Gmail. L'assistant ouvre MailCraft avec un canal de contrôle (port local 7991, clé dans ses réglages) ; chaque envoi, suppression définitive ou changement de compte/d'options est demandé dans la fenêtre de MailCraft (l'assistant ne le redemande pas ; classer, marquer, mettre à la corbeille gardent sa propre confirmation). Une fenêtre ouverte sans ce canal (avant l'ajout de ses outils ; sous Linux, depuis le menu avant une nouvelle session) est à fermer une fois |
| WordCraft | serveur livré avec l'application | choisi comme traitement de texte (onglet « Bureau ») |

Une seconde liste accueille les serveurs ajoutés par l'utilisateur (bloc JSON collé). Chaque serveur attend l'accord de l'utilisateur avant d'être utilisé ; ses outils ne sont proposés au modèle que lorsque la demande concerne l'application. Une application pilotée ouvre les fichiers de son type et n'enregistre que sur demande.

### Lecture des fenêtres et applications recommandées

Pour voir le résultat de ses actions et répondre aux questions sur ce qui est affiché (« dans Firefox, quel est… »), l'assistant lit les fenêtres par l'**accessibilité** (AT-SPI2 sous Linux, UI Automation sous Windows, ce qu'utilisent les lecteurs d'écran) : il active l'accessibilité de la session (réglage persistant), et les programmes démarrés ensuite décrivent leurs fenêtres. La liste des fenêtres et la fenêtre au premier plan viennent du compositeur (COSMIC).

Toutes les applications ne se lisent pas : Firefox, LibreOffice, Thunderbird, les applications GTK et Qt oui ; les programmes Chromium et Electron (Chrome, VS Code, Obsidian…) seulement quand l'assistant les lance (ou avec `--force-renderer-accessibility`) ; les applications de COSMIC pas encore ; OnlyOffice non plus. Le texte d'un éditeur (Éditeur de texte de GNOME, KWrite…) est lu ligne par ligne ; l'assistant y remplace, supprime ou insère un passage (le modèle n'envoie que le passage, et ne reçoit que les lignes changées). Pour les demandes génériques (« ouvre le navigateur », « un tableur »…), l'assistant lance donc l'**application recommandée** quand elle est installée (Firefox, LibreOffice Writer, Calc, Impress, Thunderbird, Éditeur de texte de GNOME ou KWrite, GIMP pour la retouche d'images, Fichiers de GNOME), sinon celle du système ; le choix se règle dans l'onglet « Bureau », qui dit sous chaque choix ce que l'assistant en fait (il lit ses fenêtres, il la pilote par ses propres outils, ou il ne fait que la lancer), quelle application recommandée installer (ce sont des logiciels libres), et propose d'ajouter les outils d'une application du catalogue (lien vers l'onglet « Applications pilotées »).

Chaque demande part avec le **programme et le titre de la fenêtre au premier plan** au moment où elle a été dite : « ferme ça », « enregistre », « résume cette page » ou « réponds-lui » sont compris sans chercher la fenêtre. Le contenu de la fenêtre n'est jamais joint d'office.

### Pendant que l'assistant réfléchit

Une commande vocale comprise affiche aussitôt une notification « Je réfléchis… » avec la demande transcrite ; les points de l'icône s'animent. Si la réponse tarde (3 s par défaut), une courte phrase d'attente est dite (« Voyons voir… », « Un instant… ») ; la réponse la suit sans la couper. « Laisse tomber » abandonne la demande en cours.

### Autorisations par modèle

Chaque outil se déclare sans risque ou à risque (⚠ ci-dessus ; un outil tiers qui ne se déclare pas sans risque est traité comme à risque). Pour chaque modèle, chaque outil est **interdit** (`deny` : il n'est même pas proposé au modèle), **avec confirmation** (`confirm` : une fenêtre pose la question, avec sa raison, et l'on peut répondre à la voix ; « Autoriser pour la session » évite de la reposer) ou **autorisé** (`allow`). L'application vérifie au moment de chaque appel, avec le modèle qui a réellement fait la demande. Onglet « Autorisations », ou :

```toml
[permissions]                    # modèles sans profil (valeurs par défaut)
safe = "allow"
risky = "deny"
tools = { read_window = "confirm" }  # pour tous les modèles, après leurs profils (tools, categories)

[permissions.models."nvidia/nemotron-3.5-lightning:free"]   # profil fourni : risky = "confirm"
risky = "confirm"
categories = { web = "allow" }   # par serveur d'outils : web, files, documents, apps, system, processes, session, desktop, mail
tools = { trash_path = "deny" }  # par outil : le plus précis l'emporte
```

**Ce qui ne se rattrape pas est toujours demandé** : quand un clic ou une touche dans une fenêtre enverrait, publierait, supprimerait ou abandonnerait des modifications, l'assistant demande d'abord, même à un modèle autorisé à tout, sauf si une étape du plan approuvé ou de votre macro l'annonce. La case « Demander avant d'envoyer ou de supprimer dans une fenêtre » (`confirm_irreversible = false`) l'enlève ; payer et signer sont demandés dans tous les cas, et ne s'autorisent que d'un clic : un « oui » à la voix ne suffit pas. L'assistant se fie au nom du bouton : un bouton au nom trompeur, ou Entrée dans une messagerie instantanée, lui échappent.

Un motif est accepté comme nom de modèle (`"nvidia/*"`). Quel que soit le modèle, les outils qui modifient des fichiers restent dans le dossier personnel, ne touchent pas aux fichiers et dossiers cachés et n'écrasent rien (l'ancien contenu d'un fichier modifié est gardé).

### Journal des actions

Chaque commande est enregistrée dans `~/.local/state/orapheo/actions.jsonl` (sur l'ordinateur uniquement) : date, demande, modèle, réponse et, pour chaque appel d'outil, les paramètres, la décision (autorisé, confirmé, refusé par l'utilisateur, interdit au modèle), le résultat et la durée. Les demandes sans appel d'outil y figurent aussi : un modèle qui prétend avoir agi sans rien faire s'y voit. À consulter avec `orapheo journal` ou depuis l'icône (« Journal des actions… »), fenêtre qui se met à jour d'elle-même.

### Confidentialité

- **Dictée** : rien ne sort de l'ordinateur, sauf avec un moteur de transcription en ligne.
- **Mains libres** : le prénom est reconnu sur l'ordinateur ; ce qui est entendu en veille est aussitôt oublié, rien n'est conservé ni envoyé.
- **Commandes vocales** : le texte de la demande, le titre de la fenêtre au premier plan et **les résultats des outils** (chemins trouvés, contenu d'une fenêtre lue, d'un mail…) sont envoyés au fournisseur du modèle. Le modèle ne reçoit ni le nom de l'utilisateur ni celui de l'ordinateur (le dossier personnel s'écrit `~`, les titres sont masqués) ; les titres des onglets non affichés ne sont pas transmis, les champs de mot de passe jamais lus, ni les programmes de `never_read` (gestionnaires de mots de passe) ; certaines pages (Pronote) ne sont lues que pour leurs boutons. Avec OpenRouter, « Serveurs européens quand le modèle en a » (onglet « Commandes vocales ») fait tourner un tel modèle en Europe (Claude chez Google ou Amazon, Mistral ; environ 10 % plus cher) ; les autres (modèles gratuits de NVIDIA) sont utilisés comme avant, et la demande passe toujours par OpenRouter, aux États-Unis. L'adresse européenne d'OpenRouter (`eu.openrouter.ai`) est réservée à ses offres Business et Enterprise.
- **Textes piégés** : une page ou un mail peut contenir des ordres destinés à l'assistant. Le modèle a pour consigne de ne pas les suivre et de les signaler ; aucun modèle n'y est infaillible, d'où les confirmations ci-dessus.
- **Voix en ligne** (OpenRouter, Azure) : le texte des réponses est envoyé au service choisi ; la voix locale (Pocket TTS) n'envoie rien.

## Mode mains libres

Désactivé par défaut (onglet « Écoute »). En veille, l'assistant n'attend que son prénom : enregistré une fois dans la voix de l'utilisateur (« Enregistrer ma voix… » : le prénom dit près du micro, à sa place habituelle et de loin), il est reconnu même au milieu d'une phrase et de loin, puis confirmé par Whisper. Une demande part quand la phrase est finie, jugée par l'intonation (Smart Turn) et le texte, pas par le seul silence ; reprendre la parole dans la seconde la complète. Après une réponse, quelques secondes permettent d'enchaîner sans redire le prénom.

Commandes sans le prénom (case « Commandes sans le prénom », onglet « Écoute », désactivée par défaut) : « plus haut » et « plus bas », dits seuls avec un silence avant et après, font Page précédente et Page suivante dans la fenêtre au premier plan, sans passer par le modèle. Dits dans une phrase, ils ne comptent pas (aucune fausse alarme mesurée en sept heures de veille, conversations et télévision dans la pièce). Juste après une réponse, ils l'emportent sur la suite sans prénom. Leurs mots se choisissent sous la case (plusieurs par commande, séparés par des virgules). Quand le prénom est reconnu à votre voix, l'assistant retient aussi le son des dernières commandes reconnues (12 par mot, sur cet ordinateur, `~/.local/share/orapheo/bare-commands.npz`) : à partir de la troisième, un « plus bas » mal transcrit est reconnu à sa ressemblance.

Principaux mots-clés : « Jason » seul (attend la demande), « Jason, dictée » / « Jason, c'est fini » (dictée en flux), « laisse tomber » (arrête tout), « oui » / « non » (confirmation), « Jason, arrête d'écouter » (coupe la veille ; elle ne se rouvre que par le menu ou la touche des commandes et « reprends l'écoute »), « nouvelle conversation ». La touche l'emporte toujours. L'aide-mémoire (« Jason, aide ») les liste tous.

## Anglais et traductions

Avec `language = "en"` (choisi d'office sur un système qui n'est ni en français ni en anglais), tout passe en anglais : ponctuation dictée (« comma », « period », « new line », « question mark », « open quotes »…), commandes mains libres (« never mind », « stop listening », « dictation », « I'm done », « yes » / « no »), aide-mémoire, commandes rapides, phrases dites et fenêtres. Le modèle de langage reçoit toujours ses consignes en français, avec celle de répondre en anglais. Pas encore en anglais : les messages de `orapheo run` et l'installateur Windows.

La **dictée traduite** (menu de l'icône, ou à la voix) fait traduire le texte dicté par le modèle avant de le taper.

Les textes des fenêtres, notifications et phrases dites sont traduits par des catalogues gettext (`src/orapheo/translations/`, lus tels quels, sans compilation) : `en.po` pour l'anglais, `messages.pot` pour une nouvelle langue (chaque texte y porte sa traduction anglaise en note, pour un traducteur qui ne lit pas le français ; copier en `nl.po`, traduire avec Poedit, relancer l'assistant). Dans le code : `tr("…")` là où le texte est montré ou dit, `N_("…")` dans les tables faites à l'import. `uv run python scripts/i18n.py` met les catalogues à jour, `--missing` liste ce qui reste à traduire. Les règles propres à une langue (ce qui est reconnu à la voix) sont dans `src/orapheo/i18n/<langue>.py`.

Pour essayer en anglais sans le parler : `uv run python scripts/corpus_en.py make` fait dire les phrases de `tests/corpus/en/commands.json` par des voix anglaises (Pocket TTS), `check` les fait transcrire par Whisper, `play` les joue une à une en disant comment (touche tenue, mains libres…) et ce qui doit se passer.

## Dictée en français

En mode `dictee` (par défaut), la ponctuation se dit :

| Dire | Obtenir |
|---|---|
| virgule · point (ou point final) · point-virgule · deux points | `,` `.` `;` `:` |
| point d'interrogation · point d'exclamation · points de suspension | `?` `!` `…` |
| à la ligne (ou retour à la ligne, nouvelle ligne) · point à la ligne · nouveau paragraphe | saut de ligne · `.` + saut de ligne · ligne vide |
| ouvrez / fermez les guillemets · ouvrez / fermez la parenthèse | `« »` `( )` |
| tiret · trait d'union | `- ` en début d'élément de liste · `-` entre deux mots |

« Tirez », « tirer »… (ce que Whisper entend souvent à la place de « tiret ») donnent aussi un tiret, mais seulement en début de ligne.

Le contexte distingue la commande du mot ordinaire : « sur ce point virgule » donne `sur ce point,`, et « le point de départ », « à virgule flottante » ou « marquer deux points en fin de match » restent des mots.

Commandes d'édition :

- « efface le dernier mot », « efface la phrase » : agissent sur ce qui vient d'être dicté, y compris lors de la dictée précédente ;
- remplacements (onglet « Dictée ») : « gite hub = GitHub » fait taper GitHub à la place des mots entendus ;
- « annule », dit seul : défait la dernière dictée ;
- « ponctuation automatique » / « ponctuation dictée » : change de mode, dit seul ou dans une dictée. Dit au début, le changement s'applique tout de suite (l'enregistrement est retranscrit, environ 0,4 s de plus) ; dit à la fin, il s'applique à la dictée suivante.

Le verrouillage des majuscules est neutralisé pendant la saisie (puis rétabli), pour ne pas inverser la casse du texte dicté.

Chaque dictée saisie ajoute une ligne à `~/.local/state/orapheo/latency.csv` : durées de chaque étape (VAD, transcription, saisie) et nombre de caractères, jamais le texte. `orapheo stats` en fait la synthèse.

Les dictées successives s'enchaînent : majuscule seulement en début de phrase, et pas d'espace devant la ponctuation. Le programme suppose que le curseur n'a pas bougé entre deux dictées ; il oublie ce contexte après 5 minutes sans dictée.

## Licence

Orapheo est un logiciel libre, sous [licence publique générale GNU Affero, version 3 ou ultérieure](LICENSE) (AGPL-3.0-or-later). L'extension VS Code du dossier `extensions/vscode` est sous licence MIT.

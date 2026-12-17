# AIVoiceControl

Assistant vocal pour l'ordinateur : dictée dans n'importe quelle application et, à terme, commandes vocales interprétées par un LLM. Linux d'abord, Windows ensuite.

**État : en développement (étape 2, dictée en push-to-talk).** Voir [SPEC.md](SPEC.md) pour les spécifications et [spikes/REPORT.md](spikes/REPORT.md) pour les choix techniques.

## Installation

Prérequis Linux : [uv](https://docs.astral.sh/uv/) et l'appartenance au groupe `input` (raccourci clavier et clavier virtuel `/dev/uinput`, qui sert à taper le texte). Depuis le dossier du projet :

```bash
uv tool install '.[cuda,tts]'  # sans GPU NVIDIA : uv tool install '.[tts]'
aivc setup                     # menu des applications, démarrage avec la session, vérification du système
```

L'option `tts` lit à voix haute les réponses aux commandes vocales : [Pocket TTS](https://github.com/kyutai-labs/pocket-tts) de Kyutai (code MIT, modèle CC BY 4.0, voix « estelle » CC0), sur le processeur. Elle ajoute PyTorch (version processeur, environ 1 Go) ; le modèle se télécharge au premier lancement. Sans elle, les réponses restent affichées en notification.

`aivc setup` vérifie l'accès au clavier, à `/dev/uinput`, au micro et au GPU, et indique les commandes à lancer s'il manque quelque chose (par exemple la règle udev pour `/dev/uinput`). Options : `--no-autostart` (pas de démarrage avec la session), `--check-only` (vérification seule), `--remove` (retirer le lanceur et le démarrage automatique).

Mise à jour après une modification du code : `uv tool install --reinstall '.[cuda,tts]'`. Désinstallation : `aivc setup --remove`, puis `uv tool uninstall aivoicecontrol`.

Une seule instance tourne à la fois (sinon chaque dictée serait tapée deux fois) : arrêter la version installée avant de lancer `uv run aivc tray`.

## Installation (développement)

Prérequis Linux : [uv](https://docs.astral.sh/uv/) et l'appartenance au groupe `input`. Ce groupe donne accès au raccourci clavier et au clavier virtuel `/dev/uinput`, qui sert à taper le texte. `wtype` est facultatif : il sert de secours.

```bash
uv sync --extra cuda --extra tts   # sans GPU NVIDIA : uv sync --extra tts
```

Attention : `uv add` resynchronise l'environnement sans les options. Relancer ensuite `uv sync --extra cuda --extra tts`, sinon la transcription sur GPU échoue (`libcublas.so.12` introuvable).

## Commandes de développement

```bash
uv run aivc tray                            # dictée avec icône dans la barre système et fenêtre de configuration
uv run aivc run                             # dictée en ligne de commande : maintenir Ctrl droite, parler, relâcher
uv run aivc devices                         # micros et claviers détectés
uv run aivc transcribe fichier.wav          # transcrire un WAV 16 kHz mono (avec post-traitement ; --raw : sans)
uv run aivc transcribe --engine openai f.wav  # via une API compatible OpenAI (clé : AIVC_API_KEY)
uv run aivc hotkey                          # afficher les événements du raccourci push-to-talk
uv run aivc type "texte" --delay 3          # taper un texte dans la fenêtre active (\n : saut de ligne ; --key-delay ms)
uv run aivc stats                           # latences des dictées passées, par moteur et par longueur
uv run aivc ask "cherche la météo à Lyon"    # commande interprétée par le LLM, qui appelle les outils (MCP)
uv run aivc journal                         # dernières commandes et actions effectuées (-n 50 : davantage)
uv run aivc say "Il te reste 52 Go libres."  # lire un texte à voix haute, comme les réponses (--voice javert)
uv run aivc setup --check-only              # vérifier droits, micro, GPU

uv run pytest                 # tests unitaires
uv run pytest -m gpu          # tests avec le modèle local (GPU)
uv run pytest -m cloud        # tests avec l'API cloud
uv run ruff check . && uv run ruff format --check .
```

## Configuration

Seules les valeurs différentes des valeurs par défaut sont enregistrées : les améliorations des valeurs par défaut s'appliquent ainsi aux installations existantes.

Tous les réglages courants se font dans la fenêtre de configuration (`aivc tray`, menu « Configuration… »). Elle enregistre le fichier `~/.config/aivoicecontrol/config.toml` en conservant ses commentaires ; on peut aussi l'éditer à la main (toutes les clés sont facultatives) :

```toml
language = "fr"                  # fr | en (sinon : dictée simple) ; par défaut, la langue du système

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
method = "auto"                  # auto | uinput | wtype (Windows : clipboard | sendinput)
key_delay_ms = 0.5               # pause entre événements clavier ; à 0, des caractères se perdent
# xkb_layout = "fr"              # disposition du clavier ; absente = détectée (COSMIC, localectl)
# xkb_variant = "oss"

[llm]                            # commandes vocales (étape 3, en cours)
api_base_url = "https://openrouter.ai/api/v1"
models = ["nvidia/nemotron-3.5-super-vl:free", "nvidia/nemotron-3-ultra-550b-a55b:free", "nvidia/nemotron-3.5-lightning:free"]  # essayés dans l'ordre
api_key_file = "~/.config/aivoicecontrol/openrouter-api-key"  # ou variable AIVC_LLM_API_KEY

[mcp]
builtin = ["web", "files", "apps", "system", "desktop", "mail"]  # serveurs d'outils fournis

[desktop]
read_windows = true              # l'assistant lit le contenu des fenêtres (accessibilité)
hide_background_tabs = true      # titres des onglets non affichés non transmis
never_read = ["keepassxc", "bitwarden"]  # programmes jamais lus
window_context = true            # chaque demande accompagnée du programme et du titre de la fenêtre au premier plan
# apps = { browser = "system" }  # demandes génériques : application choisie, ou celle du système
# [[mcp.servers]]                # autres serveurs MCP (stdio)
# name = "exemple"
# command = "npx"
# args = ["-y", "@exemple/serveur-mcp"]

[dictation]
punctuation = "dictee"           # dictee | auto
vocabulary = ["AIVoiceControl", "pytest", "Jean"]  # termes et noms propres, avec leur casse
nonbreaking_spaces = true        # espaces insécables avant ; : ! ? % et dans « »
typographic_apostrophe = true    # ’ au lieu de '
record_streams = false           # diagnostic : son et transcription des dictées en flux gardés sur l'ordinateur
                                 # (~/.local/state/aivoicecontrol/streams/, effacés après 14 jours)
```

## Commandes (étape 3, en cours)

`aivc ask "…"` envoie une demande au LLM (OpenRouter par défaut), qui appelle des outils exposés par des serveurs MCP. Outils fournis :

| Serveur | Outil | Effet |
|---|---|---|
| `web` | `web_search` | recherche ouverte dans le navigateur (DuckDuckGo ; autre moteur : `AIVC_SEARCH_URL="https://…?q={query}"`), dont la page de résultats est lue une fois chargée |
| `files` | `search_files` | fichiers par nom, type, date, taille ou contenu (dossiers cachés exclus) |
| `files` | `open_path` | ouvrir un fichier ou un dossier avec l'application par défaut |
| `files` | `move_path` ⚠ | déplacer ou renommer, sans jamais écraser |
| `files` | `trash_path` ⚠ | mettre à la corbeille (récupérable) |
| `apps` | `launch_app` | lancer une application et dire quelle fenêtre s'est ouverte ; « navigateur », « tableur », « terminal »… lancent l'application choisie pour cet usage (ci-dessous) |
| `apps` | `open_project` | ouvrir un projet dans VS Code ou VSCodium (nom approximatif accepté) |
| `system` | `system_status`, `disk_usage`, `service_status`, `network_status` | état de l'ordinateur, des disques, des services et du réseau |
| `mail` | `find_contact` | adresse e-mail d'une personne d'après son nom (carnets d'adresses de Thunderbird, nom approximatif accepté) |
| `mail` | `compose_email` | nouveau message rempli (destinataires donnés par leur nom ou leur adresse, objet, texte) dans l'application de messagerie choisie ; jamais envoyé par cet outil |
| `desktop` | `list_windows` | fenêtres ouvertes, celle au premier plan, et si leur contenu est lisible |
| `desktop` | `read_window` | contenu d'une fenêtre (boutons, champs, liens, menus, textes), numéroté ; une page web en entier (par parties si elle est longue) ; confirmé par défaut |
| `desktop` | `focus_window` | mettre une fenêtre au premier plan |
| `desktop` | `act` ⚠ | cliquer, saisir dans un champ, cocher ou décocher un élément de la dernière fenêtre lue (désigné par son numéro et son nom, vérifié) ; dans un document, remplacer, supprimer ou insérer un passage sans renvoyer tout le texte ; le résultat dit ce qui a changé ou quelle fenêtre s'est ouverte |
| `desktop` | `press_keys` ⚠ | touches dans la fenêtre au premier plan (« Entrée », « ctrl+s »…, par le clavier virtuel de la dictée, sinon `wtype`), après avoir vérifié que c'est la bonne |

Les projets sont cherchés dans `~/workspace`, `~/projets`, `~/dev`… ou dans `AIVC_PROJECT_DIRS` (dossiers séparés par `:`). L'éditeur par défaut est le premier installé de VS Code puis VSCodium, ou `AIVC_EDITOR` (`vscode`, `vscodium` ou une commande).

### Lecture des fenêtres et applications recommandées

Pour voir le résultat de ses actions et répondre aux questions sur ce qui est affiché (« dans Firefox, quel est… »), l'assistant lit les fenêtres par l'**accessibilité** (AT-SPI2, ce qu'utilisent les lecteurs d'écran) : il active l'accessibilité de la session (réglage persistant, comme un lecteur d'écran), et les programmes démarrés ensuite décrivent leurs fenêtres. La liste des fenêtres et la fenêtre au premier plan viennent du compositeur (COSMIC).

Toutes les applications ne se lisent pas : Firefox, LibreOffice, Thunderbird, les applications GTK et Qt oui ; les programmes Chromium et Electron (Chrome, VS Code, Obsidian…) seulement quand l'assistant les lance (ou avec `--force-renderer-accessibility`) ; les applications de COSMIC pas encore (Éditeur de texte COSMIC compris) ; OnlyOffice non plus, et WordCraft seulement pour ses boutons (pas le texte du document). Le texte d'un éditeur (Éditeur de texte de GNOME, KWrite, VSCodium par pages de 500 lignes autour du curseur, dans son mode « lecteur d'écran » : Maj+Alt+F4 s'il n'y est pas passé seul, l'assistant le propose) est lu ligne par ligne ; l'assistant y remplace, supprime ou insère un passage (le modèle n'envoie que le passage, et ne reçoit que les lignes changées). Pour les demandes génériques (« ouvre le navigateur », « un tableur »…), l'assistant lance donc l'**application recommandée** quand elle est installée (Firefox, LibreOffice Writer, Calc, Impress, Thunderbird, Éditeur de texte de GNOME ou KWrite, Fichiers de GNOME), sinon celle du système ; le choix se règle dans la configuration (onglet « Bureau »). Cet onglet dit, en tête, quelles applications recommandées sont installées et lesquelles installer (ce sont des logiciels libres) : la vision du bureau fonctionne avec elles.

Le contenu lu part chez le fournisseur du modèle : chaque lecture est confirmée (« Autoriser pour la session » évite de répondre à chaque fois ; réglable dans l'onglet « Bureau »), les titres des onglets non affichés ne sont pas transmis, les champs de mot de passe ne sont jamais lus, ni les programmes de `never_read`. Les noms de l'utilisateur et de l'ordinateur sont masqués dans les titres (« utilisateur@ordinateur » pour un terminal).

Chaque demande part avec le **programme et le titre de la fenêtre au premier plan** au moment où elle a été dite (relevés par le compositeur, suivis en continu : aucun délai) : « ferme ça », « enregistre », « résume cette page » ou « réponds-lui » sont compris sans chercher la fenêtre. Le titre passe par les mêmes masques ; pour un programme de `never_read`, seul son nom est donné ; le contenu de la fenêtre n'est jamais joint d'office. Case « Joindre à chaque demande la fenêtre au premier plan » de l'onglet « Bureau ».

### Pendant que l'assistant réfléchit

Depuis l'icône (`aivc tray`), une commande vocale comprise affiche aussitôt une notification « Je réfléchis… » avec la demande transcrite, retirée à l'arrivée de la réponse ; les points de l'icône s'animent. Si la réponse tarde (3 s par défaut), une courte phrase d'attente est dite à voix haute (« Voyons voir… », « Un instant… ») ; la réponse la suit sans la couper. Réglage : « Phrase d'attente après » (onglet Commandes vocales), `[tts] filler_delay_s` (0 : jamais).

### Autorisations par modèle

Chaque outil se déclare sans risque ou à risque (⚠ ci-dessus ; un outil tiers qui ne se déclare pas sans risque est traité comme à risque). Pour chaque modèle, chaque outil est **interdit** (`deny` : il n'est même pas proposé au modèle), **avec confirmation** (`confirm` : `aivc ask` pose la question ; « session » évite de la reposer) ou **autorisé** (`allow`). L'application vérifie au moment de chaque appel, avec le modèle qui a réellement fait la demande.

```toml
[permissions]                    # modèles sans profil (valeurs par défaut)
safe = "allow"
risky = "deny"
tools = { read_window = "confirm" }  # pour tous les modèles, après leurs profils (tools, categories)

[permissions.models."nvidia/nemotron-3.5-lightning:free"]   # profil fourni : risky = "confirm"
risky = "confirm"
categories = { web = "allow" }   # par serveur d'outils : files, apps, web, system, desktop
tools = { trash_path = "deny" }  # par outil : le plus précis l'emporte
```

Un motif est accepté comme nom de modèle (`"nvidia/*"`). Quel que soit le modèle, les outils qui modifient des fichiers restent dans le dossier personnel, ne touchent pas aux fichiers et dossiers cachés et n'écrasent rien.

### Journal des actions

Chaque commande est enregistrée dans `~/.local/state/aivoicecontrol/actions.jsonl` (sur l'ordinateur uniquement) : date, demande, modèle, réponse et, pour chaque appel d'outil, les paramètres, la décision (autorisé, confirmé, refusé par l'utilisateur, interdit au modèle), le résultat et la durée. Les demandes sans appel d'outil y figurent aussi : un modèle qui prétend avoir agi sans rien faire s'y voit. À consulter avec `aivc journal` ou depuis l'icône (« Journal des actions… »), fenêtre qui se met à jour d'elle-même.

### Confidentialité

Le modèle ne reçoit ni le nom de l'utilisateur ni les noms de ses dossiers personnels (le dossier personnel s'écrit `~`). En revanche, **les résultats des outils lui sont envoyés** : une recherche de fichiers transmet les chemins trouvés, une lecture de fenêtre son contenu visible.

## Anglais et traductions

Avec `language = "en"` (choisi d'office sur un système qui n'est ni en français ni en anglais), tout passe en anglais : ponctuation dictée (« comma », « period », « new line », « question mark », « open quotes »…), commandes mains libres (« never mind », « stop listening », « dictation », « I'm done », « yes » / « no »), aide-mémoire, commandes rapides, phrases dites et fenêtres. Le modèle de langage reçoit toujours ses consignes en français, avec celle de répondre en anglais. Pas encore en anglais : Gmail dans le navigateur (lu par ses libellés français), les messages de `aivc run` et l'installateur Windows.

Les textes des fenêtres, notifications et phrases dites sont traduits par des catalogues gettext (`src/aivoicecontrol/translations/`, lus tels quels, sans compilation) : `en.po` pour l'anglais, `messages.pot` pour une nouvelle langue (chaque texte y porte sa traduction anglaise en note, pour un traducteur qui ne lit pas le français ; copier en `nl.po`, traduire avec Poedit, relancer l'assistant). Dans le code : `tr("…")` là où le texte est montré ou dit, `N_("…")` dans les tables faites à l'import. `uv run python scripts/i18n.py` met les catalogues à jour, `--missing` liste ce qui reste à traduire. Les règles propres à une langue (ce qui est reconnu à la voix) sont dans `src/aivoicecontrol/i18n/<langue>.py`.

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
- « annule », dit seul : défait la dernière dictée ;
- « ponctuation automatique » / « ponctuation dictée » : change de mode, dit seul ou dans une dictée. Dit au début, le changement s'applique tout de suite (l'enregistrement est retranscrit, environ 0,4 s de plus) ; dit à la fin, il s'applique à la dictée suivante.

Le verrouillage des majuscules est neutralisé pendant la saisie (puis rétabli), pour ne pas inverser la casse du texte dicté.

Chaque dictée saisie ajoute une ligne à `~/.local/state/aivoicecontrol/latency.csv` : durées de chaque étape (VAD, transcription, saisie) et nombre de caractères, jamais le texte. `aivc stats` en fait la synthèse.

Les dictées successives s'enchaînent : majuscule seulement en début de phrase, et pas d'espace devant la ponctuation. Le programme suppose que le curseur n'a pas bougé entre deux dictées ; il oublie ce contexte après 5 minutes sans dictée.

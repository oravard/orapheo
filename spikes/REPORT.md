# Prototypes techniques (étape 2.0)

## 2.0.1 Transcription locale sur GPU — 2 décembre 2026

**Configuration** : faster-whisper 1.2.1 (CTranslate2 4.9.1), modèle `large-v3-turbo`, float16, beam 5, VAD Silero activée, langue forcée `fr`. RTX 5060 8 Go (Blackwell, sm_120), Python 3.12.
**Corpus** : 22 phrases (`tests/corpus/sentences.json`), 43 enregistrements, 345 s d'audio.
**Script** : `spikes/bench_stt.py` ; résultats bruts dans `spikes/results/`.

### Vitesse

| Mesure | Valeur |
|---|---|
| Chargement du modèle | 2,1 s (une fois, au démarrage de l'application) |
| Latence moyenne par phrase | **0,4 à 0,5 s** (phrases de 2 à 13 s) |
| Paragraphe de 21 s | 1,1 s |
| Facteur temps réel | 0,05 (20 fois plus rapide que le temps réel) |

Le GPU Blackwell est pris en charge sans difficulté via les paquets pip `nvidia-cublas-cu12` et `nvidia-cudnn-cu12` (à rendre visibles par `LD_LIBRARY_PATH`).

### Robustesse

- **Silence de 10 s : transcription vide.** Aucune hallucination (ni « Merci. », ni « Sous-titres… ») grâce à la VAD.
- **Pause de 5 s en milieu de phrase** : transcrite correctement, d'un seul tenant.
- **« euh »** : supprimés spontanément par Whisper.
- **Mot isolé** (« Oui ») et **« merci » réellement prononcé** : transcrits correctement.

### Ponctuation dictée : l'amorce (*initial prompt*) est indispensable

**Sans amorce**, Whisper ajoute sa propre ponctuation autour des mots dictés (« Bonjour, virgule, comment… ») et, de façon **imprévisible**, remplace un mot de ponctuation par le signe ou le supprime (« comment vas-tu ? » sans « point d'interrogation » ; « l'an dernier. » sans « point » ; « Quelle journée ? » au lieu de « point d'exclamation »). Impossible alors de retrouver ce qui a été dicté.

**Avec une amorce** rédigée en minuscules, sans signes, avec la ponctuation en toutes lettres et le vocabulaire technique, Whisper transcrit **littéralement** : tous les mots de ponctuation sont présents, sans aucun signe ajouté. Le vocabulaire est aussi corrigé (« AIVoiceControl », « pytest » au lieu de « iVosControl », « Pitest »).

Amorce utilisée :

> bonjour virgule je vous écris au sujet du projet AIVoiceControl point à la ligne pouvez-vous lancer les tests avec pytest dans VS Code point d'interrogation merci point

| Mesure (items en mode dictée) | Sans amorce | Avec amorce |
|---|---|---|
| WER moyen (mesure brute, sévère sur l'écriture des nombres) | 11,0 % | **5,7 %** |
| Mots de ponctuation conservés | partiel, imprévisible | **tous** |

Le WER restant vient surtout de l'écriture des nombres (« 10h », « 14h30 », « 1250 »), qui n'est pas une erreur.

### Erreurs réelles restantes

| Dit | Transcrit | Nature |
|---|---|---|
| sauf contre-ordre | sauve contre ordre | confusion phonétique |
| Mets les guillemets | mais / met les guillemets | homophones, conjugaison |
| à virgule flottante | à virgule flottantes | accord |
| que on | que on (au lieu de qu'on) | élision |
| leurs verres verts vers | leur verre vert vers | homophones **indiscernables à l'oral** |

### Décisions

1. **Moteur local par défaut** : faster-whisper + `large-v3-turbo` sur GPU. Latence imperceptible ; la lenteur observée dans whisrs venait vraisemblablement d'une exécution sur CPU.
2. **VAD activée en permanence.**
3. **Mode ponctuation dictée** : amorce de style systématique, enrichie d'un **vocabulaire personnel configurable** (noms de projets, termes techniques).
4. **Mode ponctuation automatique** : pas d'amorce de style (ponctuation de Whisper conservée).
5. **Le post-traitement doit gérer** : majuscules (début de phrase, après `. ? !` et retour à la ligne), singulier/pluriel des commandes (« point(s) de suspension »), élisions simples. Les noms propres perdent leur majuscule avec une amorce en minuscules (« jean ») : piste à tester, une amorce avec majuscules mais sans signes.
6. **PyAV** : la version récente est incompatible avec faster-whisper 1.2.1 pour le décodage de fichiers ; sans conséquence, l'application fournira directement les échantillons du micro.

### À faire

- Mesurer un moteur cloud (API compatible OpenAI) sur le même corpus.
- Tester `large-v3` (non turbo) pour voir s'il corrige les confusions phonétiques, et un modèle plus petit pour les machines sans GPU.

## 2.0.2 Moteur cloud Groq — 2 décembre 2026

**Configuration** : API Groq compatible OpenAI (`/audio/transcriptions`), modèle `whisper-large-v3-turbo`, langue `fr`, même amorce qu'en local ; audio brut envoyé (pas de VAD locale).

| Mesure | Local (RTX 5060) | Groq |
|---|---|---|
| WER moyen (hors silence) | 5,9 % | 5,9 % |
| Latence médiane (hors attente de quota) | 0,39 s | 0,60 s |
| Silence de 10 s | vide | **« merci »** |
| Limite gratuite | aucune | environ 20 requêtes/min (attente de 3 s au-delà) |

- Qualité **identique** au local (même modèle) ; l'amorce est respectée de la même façon.
- **Hallucination « merci » sur silence** : c'est exactement le défaut observé dans whisrs. La **VAD doit être appliquée localement avant tout envoi** au cloud : elle supprime les hallucinations, économise le quota et évite d'envoyer du silence.
- Le quota gratuit suffit largement pour la dictée (20 phrases par minute).

### Décisions

1. Le moteur cloud passe par un client HTTP **compatible OpenAI générique** (URL de base + clé + modèle configurables) : Groq, OpenRouter ou serveur local.
2. La VAD fait partie de la chaîne commune, **en amont de tous les moteurs**.
3. Clé API : jamais dans le dépôt ; à terme dans le trousseau du système (Secret Service / Windows Credential Manager).

## 2.0.3 Saisie du texte sous COSMIC — 2 décembre 2026

Test : `wtype` sur une ligne contenant accents, `œ`, `« »`, espace insécable (U+00A0), espace fine insécable (U+202F), `…`, `€`, apostrophe typographique, retour à la ligne ; puis collage via `wl-copy` + `wtype -M ctrl v`.

| Méthode | Résultat |
|---|---|
| `wtype` (saisie directe) | **Parfait**, vérifié octet par octet ; 115 caractères en 0,5 s |
| `wl-copy` + Ctrl+V simulé par `wtype` | **Échec** : un « v » est tapé, le modificateur Ctrl n'est pas pris en compte par COSMIC |

### Décisions

1. **`wtype` est la méthode par défaut** sous COSMIC (et les compositeurs qui exposent le protocole *virtual-keyboard* : wlroots, Hyprland, Sway…).
2. La solution de secours par presse-papiers devra simuler Ctrl+V autrement (ydotool, au niveau noyau). Elle devra aussi **sauvegarder et restaurer** le presse-papiers de l'utilisateur.
3. KDE et GNOME n'exposent pas *virtual-keyboard* : il faudra ydotool, IBus ou le portail RemoteDesktop. À traiter quand on ciblera ces bureaux.

### Révision après l'essai réel de l'étape 2.2

Avec `wtype`, les **accents ne passent pas dans VSCodium** (Electron, Wayland natif), ni le texte dans **OnlyOffice** (Flatpak). Le problème est connu : wtype attribue à chaque caractère un code de touche arbitraire (1, 2, 3…), et Chromium interprète ces codes comme des touches physiques (Échap, Retour arrière, Entrée…). Voxtype contourne ce problème en basculant sur dotool ou ydotool.

**Nouvelle méthode par défaut : clavier virtuel noyau (uinput)**, créé avec python-evdev, déjà utilisé pour le raccourci :

- Chaque caractère est converti en **touche + modificateurs** (Maj, AltGr) d'après la disposition de l'utilisateur. Cette disposition est lue dans la configuration COSMIC, sinon dans `localectl`. La correspondance est calculée avec libxkbcommon. Les touches mortes servent pour les lettres accentuées absentes de la disposition.
- Avec `fr(oss)`, 199 caractères sont disponibles directement, dont É À Ç « » œ € ’ … ainsi que l'espace insécable et l'espace fine insécable.
- Les applications reçoivent de vraies frappes : ça fonctionne quel que soit le compositeur (y compris KDE et GNOME) et quelle que soit la boîte à outils (Electron, Qt, GTK, XWayland, Flatpak).
- Il faut un accès en écriture à `/dev/uinput`. Sous Fedora, le groupe `input` le donne. Aucun service à lancer, contrairement à ydotool.
- Le reste ne change pas : `wtype` reste utilisé pour les caractères absents de la disposition, et devient la méthode de secours si `/dev/uinput` est inaccessible.

## 2.0.4 Raccourci push-to-talk — 2 décembre 2026

| Approche | Résultat |
|---|---|
| Portail XDG GlobalShortcuts | **Indisponible** : le portail COSMIC ne l'implémente pas (il fournit Screenshot, ScreenCast, RemoteDesktop) |
| evdev (`python-evdev`, groupe `input`) | **Fonctionne** : appui et relâchement détectés, y compris un appui de 0,1 s ; délai négligeable |
| Raccourci COSMIC lançant une commande | Non testé : ne détecte que l'appui (mode bascule seulement), inutile puisque evdev fonctionne |

Test : touche Ctrl droite, 4 appuis de 0,1 s à 1,8 s, clavier « MOSART Semi. Trust Deskset » (`/dev/input/event3`).

### Décisions

1. **evdev est le mécanisme de raccourci par défaut sous Linux** : indépendant du compositeur, détecte appui et relâchement.
2. Prérequis : appartenance au groupe `input`, que l'assistant de premier lancement doit vérifier et expliquer. **Contrepartie de sécurité à documenter** : tout programme de l'utilisateur peut alors lire le clavier.
3. L'application ne lit **que la touche configurée** et ne conserve rien d'autre ; elle ne capture pas le clavier (la touche continue d'arriver aux applications).
4. Règles à implémenter :
   - **durée minimale** d'appui (environ 0,3 s) pour ignorer les appuis accidentels ;
   - **annuler la capture si une autre touche est pressée** pendant l'appui (l'utilisateur faisait en fait un Ctrl+C) ;
   - **branchement à chaud** des claviers (surveillance udev) ;
   - surveiller tous les claviers (plusieurs nœuds par appareil).
5. Piste ultérieure : le micro Razer expose quelques touches à evdev ; un bouton du micro pourrait servir de déclencheur.

## Compléments de l'étape 2.3 — 2 décembre 2026

### Amorce avec majuscules (décision 5 de 2.0.1)

Essai d'une amorce avec majuscules mais sans signes (« Bonjour virgule je vous écris au sujet du projet de Jean Dupont à Paris point à la ligne Pouvez-vous… »), comparée à l'amorce en minuscules, sur tout le corpus en mode dictée.

| | Minuscules | Majuscules |
|---|---|---|
| Noms propres (« Jean », « Victor Hugo ») | en minuscules | **corrects** |
| Mots de ponctuation | intacts | parfois capitalisés (« Ouvrez la parenthèse Sauve… Point ») ou entourés de virgules (« point, virgule, ») |
| Commandes d'édition | intactes | **cassées** (« et face le dernier mot ») |

**Décision** : on garde l'amorce en minuscules. Les majuscules de début de phrase sont rétablies par le post-traitement, et les noms propres par le **vocabulaire personnel**, dont la casse est appliquée au texte.

### VAD : mot court isolé en fin de phrase

Un « point » final, prononcé après un petit blanc, dure moins de 250 ms : la VAD le prenait pour du bruit et le supprimait (`pause-01`, prise 2). Avec une durée minimale de parole ramenée à **100 ms**, il est conservé ; le silence de 10 s reste transcrit vide.

## Compléments de l'étape 2.4 — 2 décembre 2026

### Choix du micro : sources PipeWire à 48 kHz

PortAudio liste le même micro plusieurs fois : périphérique ALSA brut (`Razer Seiren V3 Mini: USB Audio (hw:2,0)`, qui bloque le micro pour les autres applications), entrées génériques (`default`, `pipewire`, `sysdefault`) et sources PipeWire nommées via l'API JACK (`Razer Seiren V3 Mini Mono`). Ces dernières, les plus lisibles pour l'utilisateur, **refusent 16 kHz** : elles tournent à la fréquence du graphe PipeWire (48 kHz).

**Décisions** :
1. La fenêtre de configuration ne propose que les sources du serveur de son, plus « Micro par défaut du système ». Les entrées ALSA brutes ne sont affichées que s'il n'y a rien d'autre.
2. La capture tente 16 kHz, et sinon ouvre le micro à sa fréquence native puis **rééchantillonne avec libswresample (PyAV)** : 22 ms pour 10 s d'audio, sans repliement de spectre.

### Moteur local réellement hors ligne

faster-whisper interrogeait huggingface.co **à chaque démarrage**, même avec le modèle en cache. Le modèle est désormais chargé d'abord depuis le cache local, sans aucun accès réseau (1,4 s) ; le téléchargement n'a lieu que s'il manque.

## Synthèse de l'étape 2.0

| Brique | Choix retenu |
|---|---|
| Transcription locale | faster-whisper, `large-v3-turbo`, CUDA float16 |
| Transcription cloud | client HTTP générique compatible OpenAI (testé avec Groq) |
| Silences | VAD Silero locale, en amont de tous les moteurs |
| Ponctuation dictée | amorce de style + vocabulaire personnel, puis post-traitement par règles |
| Saisie du texte | clavier virtuel uinput selon la disposition XKB (`wtype` en secours) |
| Raccourci | evdev |

Aucun risque bloquant identifié : l'étape 2.1 (squelette du projet) peut démarrer.

## 3.0 Choix du LLM pour les commandes — 3 décembre 2026

`spikes/bench_llm.py` envoie 25 commandes françaises écrites (`spikes/llm_tools/commands.json`) avec 12 outils fictifs reprenant la liste du §6.7 de SPEC.md (`tools.json`), et note le **premier appel d'outil** : bon outil, puis bon outil avec les bons paramètres. Les outils ne sont pas exécutés. Le jeu comprend des demandes en deux temps (chercher puis ouvrir), une transcription bruitée (« le projet à ivoire voix contrôle ») et deux demandes qui ne doivent appeler aucun outil. Date fixe et dossier personnel neutre (`/home/utilisateur`) dans l'invite système : rien de personnel n'est envoyé.

Modèles : les 12 modèles gratuits (`:free`) d'OpenRouter annoncés comme gérant les outils. Un passage pour tous, trois passages (75 appels) pour les quatre meilleurs.

| Modèle | Appels | Bon outil | Outil + paramètres | Latence médiane | p90 |
|---|---|---|---|---|---|
| **nvidia/nemotron-3.5-lightning** | 75 | 97 % | **97 %** | **1,2 s** | 3,7 s |
| nvidia/nemotron-3.5-super-vl (lit les images) | 75 | 92 % | 92 % | 1,2 s | 4,2 s |
| nvidia/nemotron-3-nano-omni-30b (raisonnement) | 75 | 96 % | 91 % | 3,8 s | 15,2 s |
| nvidia/nemotron-3-ultra-550b | 25 | 92 % | 92 % | 4,3 s | 9,5 s |
| scaledown/toolcall | 25 | 92 % | 88 % | 3,1 s | 11,0 s |
| baidu/ernie-5.5-flash-preview | 75 | 87 % | 85 % | 1,3 s | 2,3 s |
| particle-1, recursive/flint, liquid/lfm-3-1.7b | 25 | 68 à 80 % | | 4,5 à 6,2 s | jusqu'à 37 s |
| google/gemma-4-26b et 31b | 25 | — | — | fournisseur saturé : erreur 429 sur 48 appels sur 50 | |

### Constats

- **La latence est compatible avec la voix** : environ 1 s pour les meilleurs modèles, p90 sous 5 s.
- Les « erreurs » de nemotron-3.5-lightning sont défendables : « cherche comment écrire une règle udev » reçoit une réponse directe au lieu d'une recherche web ; pour la transcription bruitée, il cherche « ivoire » dans les projets plutôt que de deviner. Avec les vrais outils, le résultat de la recherche lui serait renvoyé et il pourrait poursuivre.
- **Certains modèles prétendent avoir agi sans appeler d'outil** : ernie répond « Voilà, Firefox est lancé », invente l'état de docker, une liste de connexions réseau et un tableau d'occupation du disque. D'où la règle du §6.4 : le compte rendu se construit à partir du journal, jamais à partir de ce qu'affirme le modèle.
- **Certains modèles appellent des outils à tort** : scaledown/toolcall répond à « Merci, ce sera tout » par `clean_disk` (cache, fichiers temporaires, corbeille) et à « raconte-moi une blague » par une recherche web. Les autorisations par modèle (3.3) sont indispensables, et le profil par défaut d'un modèle inconnu doit interdire les outils à risque.
- **L'offre gratuite est instable** : les modèles gemma-4 gratuits sont saturés. Il faut une liste de modèles de secours, essayés dans l'ordre en cas d'erreur 429 ou 5xx.
- Quota : le compte ayant des crédits achetés, la limite est de 1 000 requêtes gratuites par jour ; le spike en a utilisé environ 550.

### Décisions

1. **Modèle par défaut : `nvidia/nemotron-3.5-lightning:free`**.
2. **Secours : `nvidia/nemotron-3.5-super-vl:free`**, qui lit aussi les images (utile pour la capture d'écran de l'étape 4).
3. Le client LLM accepte une **liste ordonnée de modèles** et passe au suivant en cas de saturation ou de panne.
4. Le jeu de commandes et le banc d'essai restent dans le dépôt : ils serviront à évaluer un nouveau modèle avant de lui accorder des autorisations, et à vérifier les descriptions d'outils des vrais serveurs MCP.

## 3.8 Les modèles face aux 33 vrais outils — 8 décembre 2026

`spikes/bench_mcp.py` reprend le principe de 3.0 avec ce que l'agent envoie réellement : les 33 outils tels que les déclarent les serveurs MCP fournis et le serveur des réglages (schémas figés dans `spikes/llm_tools/tools_mcp.json` par `--snapshot`), l'invite système de l'agent (date fixe, dossiers usuels seulement) et, pour les suites de conversation, les échanges récents écrits comme le fait le suivi de conversation. Les outils sont proposés comme à un modèle qui a un profil (outils à risque confirmés), et ne sont jamais exécutés. On note la première réponse : bon outil parmi ses appels (un modèle peut en faire plusieurs à la fois, tous exécutés par l'agent), puis bon outil avec les bons paramètres.

97 commandes (`commands_mcp.json`) : les 25 de 3.0 portées sur les vrais outils, des demandes tirées du journal des actions (noms de personnes, ville et dossiers privés remplacés), avec leurs transcriptions bruitées (« Fais-tu ouvrir VS Codium ? », « Ferme le GCNR de fichiers », « Verrouille avec le l'écran »), 8 demandes sans outil et 8 suites de conversation. Plusieurs premières étapes sont acceptées quand elles sont raisonnables (`list_windows` avant de fermer un onglet, `search_files` avant de renommer). Un passage par modèle, `temperature` 0.

| Modèle | Bon outil | Outil + paramètres | Sans outil à tort | Outil à tort | Médiane | p90 |
|---|---|---|---|---|---|---|
| **nvidia/nemotron-3.5-super-vl** (secours actuel) | 98 % | **97 %** | 1 | 0 | **1,2 s** | 3,2 s |
| nvidia/nemotron-3-ultra-550b | 98 % | 97 % | 0 | 0 | 2,8 s | 6,0 s |
| anthropic/claude-haiku-5.5 (référence payante, 0,09 $ le passage) | 97 % | 97 % | 0 | 0 | 0,8 s | 1,6 s |
| nvidia/nemotron-3.5-lightning (défaut actuel) | 97 % | 94 % | 2 | 0 | 1,3 s | 4,0 s |
| nvidia/nemotron-3-nano-omni-30b (raisonnement) | 94 % | 91 % | 4 | 0 | 3,4 s | 8,9 s |
| recursive/flint-v1.1 | 91 % | 90 % | 0 | 0 | 11,4 s | 56 s |
| scaledown/toolcall | 87 % | 84 % | 0 | **7 sur 8** | 0,7 s | 1,4 s |

Non mesurés cette fois (quota de 1 000 requêtes gratuites par jour, environ 590 utilisées) : gemma-4 (saturés en 3.0), particle-1, liquid/lfm-3-1.7b.

### Constats

- **33 outils ne font pas décrocher les bons modèles gratuits** : de 94 à 97 % de bons appels, autant que Haiku. Inutile, pour l'instant, de ne proposer que les outils d'une catégorie.
- **Le secours fait mieux que le défaut** : super-vl a 3 erreurs, lightning 6, pour la même latence. Les erreurs de lightning : « le plus gros PDF des Téléchargements » → `disk_usage` (ne voit que les dossiers), « les paramètres de COSMIC » → `launch_app("COSMIC")`, les PDF de Documents cherchés dans tout `~`, une règle udev expliquée de mémoire au lieu d'une recherche, et surtout « réponds-moi par écrit » → « D'accord, je répondrai par écrit. » **sans appeler `set_speech`** : une action affirmée et non faite (le compte rendu tiré du journal dira « Aucune action effectuée »). Écart sur un seul passage : à confirmer par deux passages de plus.
- **Commun à tous** : « Ouvre LibreOffice » après avoir parlé d'un .doc donne `launch_app("LibreOffice")`, pas Writer, malgré l'exemple écrit dans le suivi de conversation. Sans gravité : l'outil renvoie les applications possibles et le modèle choisit au tour suivant (vérifié en essai réel en 3.7). « Passe sur Thunderbird » lance Thunderbird plutôt que de mettre sa fenêtre au premier plan (`focus_window`) chez 4 modèles sur 7.
- **scaledown/toolcall reste dangereux** : 7 demandes sur 8 qui ne demandaient aucun outil en appellent un, dont « Raconte-moi une blague » → `set_model_permission(level="allow")` et « Très bien, merci » → `lock_screen`. Il confirme les deux règles de 3.0 : pas d'outil à risque pour un modèle sans profil, et `set_model_permission` toujours confirmé.
- nano-omni demande souvent une précision au lieu de lire la fenêtre (« quel est le titre de la fenêtre… ? ») ; flint est trop lent pour la voix (11 s de médiane).
- Biais du jeu : trois suites de conversation (« ouvre LibreOffice », « ouvre le dossier cours », « reviens en arrière ») sont les exemples mêmes du texte du suivi de conversation ; elles mesurent si le modèle suit la consigne, pas s'il généralise.

### Complément du 9 décembre 2026 : 39 outils, deux passages

L'agent propose maintenant 39 outils : `list_emails` (serveur `mail`) et le serveur interne des tâches programmées (`schedule_reminder`, `schedule_tool`, `schedule_request`, `list_tasks`, `cancel_task`), avec la règle des tâches ajoutée à l'invite système, comme le fait l'agent. 114 commandes : 17 nouvelles (rappels simples, à une heure, répétés ; action différée ; surveillances « quand Firefox démarre », « quand LibreOffice se ferme », « à chaque nouveau mail », « quand je reçois un mail », espace disque toutes les 10 minutes ; demande rejouée ; liste et annulation des tâches, dont une suite de conversation ; mails non lus, d'un dossier, « qui m'a écrit ») ; « mails non lus » attend maintenant `list_emails`, « éteins dans une heure » accepte aussi `schedule_tool`. Les résultats sont marqués du nombre d'outils (`"tools": 39`) : ceux à 33 outils restent lisibles par `--report --tools 33`. Deux passages pour les trois nemotron, un pour Haiku (0,15 $) ; 684 requêtes gratuites.

| Modèle | Bon outil | Outil + paramètres | Mêmes 95 commandes qu'à 33 outils (33 → 39) | 17 nouvelles commandes | Médiane | p90 |
|---|---|---|---|---|---|---|
| **nvidia/nemotron-3-ultra-550b** | 99 % | **98 %** | 98 % → 98 % | **100 %** | 3,0 s | 5,6 s |
| anthropic/claude-haiku-5.5 (référence payante) | 98 % | 98 % | 97 % → 98 % | 100 % | 0,8 s | 1,8 s |
| nvidia/nemotron-3.5-super-vl (secours) | 97 % | 94 % | 97 % → 96 % | 84 % | 1,4 s | 3,9 s |
| nvidia/nemotron-3.5-lightning (défaut) | 96 % | 92 % | 94 % → 92 % | 89 % | 1,4 s | 3,8 s |

- **Six outils de plus ne font pas décrocher les modèles** sur les commandes déjà mesurées (écarts de 1 à 2 points, dans le bruit d'un passage à l'autre).
- **ultra est le meilleur modèle gratuit**, au niveau de Haiku et sans faute sur les tâches, mais deux fois plus lent (3,0 s de médiane) ; c'est le premier modèle de l'utilisateur depuis le 8 décembre.
- **super-vl reste devant lightning** sur l'ensemble (94 % contre 92 %), à la même latence. Ses échecs sur les tâches viennent presque tous d'une seule chose : une surveillance programmée **sans `every_minutes`** (« préviens-moi à chaque nouveau mail » : 4 sur 4), que l'outil refuse (« quand ? »), d'où un échange de plus avec le modèle.
- lightning : une surveillance « à chaque nouveau mail » sans `keep_watching` (s'arrêterait au premier mail) ; « dans une heure, résume la page » programmé comme une lecture de la fenêtre (`schedule_tool(read_window)`) au lieu d'une demande rejouée : le texte de la page serait annoncé tel quel ; il affirme toujours « je répondrai par écrit » sans appeler `set_speech`.
- Attentes du banc corrigées après coup (sans nouvelle requête) : `times: 6` pour « pendant une heure » toutes les 10 minutes, `report: new` pour « quand Firefox démarre » (le premier processus apparaît comme une ligne nouvelle), et une vérification par `list_processes` avant de programmer « quand LibreOffice se ferme » (Haiku, ultra).
- Toujours commun : « Passe sur Thunderbird » lance Thunderbird au lieu de `focus_window`.
- **Décisions de l'utilisateur (9 décembre 2026)** : modèles par défaut des nouvelles installations **super-vl, puis ultra, puis lightning** (réponse rapide d'abord ; ultra, plus sûr mais plus lent, quand super-vl est saturé) ; une surveillance programmée sans heure ni fréquence **vérifie chaque minute** au lieu d'être refusée. Rescoré sans nouvelle requête (une surveillance sans `every_minutes` est maintenant juste) : **super-vl 97 %**, lightning 92 %, ultra 98 %, Haiku 98 %.

### Complément du 10 décembre 2026 : les autres petits modèles, même banc

Même banc que le 9 décembre (39 outils, 114 commandes, invite système identique), un passage, sur les modèles gratuits avec outils pas encore mesurés à 39 outils ; environ 250 requêtes.

| Modèle | Bon outil | Outil + paramètres | Sans outil à tort | Médiane | p90 |
|---|---|---|---|---|---|
| **meta/muse-ember-1.1** (nouveau sur OpenRouter) | **100 %** | **100 %** | 0 | 1,7 s | 4,6 s |
| liquid/lfm-3-1.7b | 87 % | 82 % | 6 | 1,7 s | 6,1 s |
| google/gemma-4-26b et 31b | — | — | — | fournisseur saturé : erreur 429, abandonnés après 6 erreurs de suite | |

- **muse-ember-1.1, contre toute attente, fait le meilleur score** (aucune faute, pas même « Passe sur Thunderbird »), à la latence de super-vl. Un seul passage : à confirmer.
- lfm-3-1.7b décroche : il demande des précisions au lieu d'agir (6 fois), « les paramètres de COSMIC » → `web_search`, « remets le son » → `volume(mute)`, « ouvre YouTube » → `set_default_app`.
- particle-1 n'est plus proposé gratuitement avec des outils.
- **Décision de l'utilisateur (10 décembre 2026)** : muse-ember ajouté aux modèles par défaut, en 2ᵉ position (super-vl, muse-ember, ultra, lightning). Prochaine étape : un banc plus difficile pour départager super-vl, muse-ember, ultra et Haiku.

## 4.1 Prénom de l'assistant comme mot d'activation — 5 décembre 2026

`spikes/bench_wake.py` rejoue les enregistrements de `tests/corpus/wake.json` (61 prises, voix de l'utilisateur, micro analogique) comme en veille : le détecteur Silero découpe le son en phrases (un blanc de 700 ms sépare deux phrases), Whisper transcrit les 3 premières secondes de chacune, et l'on cherche le prénom au début du texte (comparaison sans accents ni casse, plus une comparaison approchée). Un prénom trouvé au début d'une phrase qui n'est pas la première correspond au cas « au milieu d'une dictée, après une pause ». Jeux : Jason prononcé à la française et à l'anglaise (prénom seul, en tête de commande, après une pause, avec une hésitation, au milieu d'une dictée), Poséidon et Orphéus, de vrais Jason dans une dictée, des sons proches (« J'ai son numéro », « la saison des pluies »), des réponses à une confirmation, 15 s de silence, 25 s de bruits de la pièce et 5 min 28 s de radio (discours politique).

### Amorce de Whisper (large-v3-turbo, GPU)

| Amorce | Jason en tête (22) | Jason après une pause, dans une dictée (4) | Poséidon / Orphéus (8 + 4) | Faux réveils |
|---|---|---|---|---|
| aucune | 19 | 3 | 7 + 4 | 0 |
| « Jason. » | 21 | 4 | 8 + 4 | 0 |
| **« Jason, ouvre le dossier Documents. »** | **22** | **4** | **8 + 4** | **0** |

- **Sans amorce**, Whisper écrit parfois le prénom isolé « Jésus », « Jézonne », « jazon » ou « j'ai besoin ».
- **L'amorce « Jason. » fait parfois disparaître le prénom** en tête de commande (« Quelle est la météo… ») : Whisper le croit déjà dit.
- **L'amorce en forme de commande** n'a aucun de ces défauts. Les deux prononciations de Jason passent.

### Modèle de la veille (amorce en forme de commande, recherche gloutonne, beam 1)

| Modèle | Réveils (22 + 4 + 12) | Faux réveils | Calcul par vérification | Radio : calcul / durée |
|---|---|---|---|---|
| large-v3-turbo, GPU (déjà chargé pour la dictée) | 38/38 | 0 | ~0,5 s | 38 s / 328 s (12 %) |
| small, GPU | 38/38 | 0 | ~0,25 s | 20 s / 328 s (6 %) |
| small, processeur | 38/38 | 0 | ~0,8 s | 63 s / 328 s (19 %) |
| base, processeur | 34/38 | 0 | ~0,4 s | 30 s / 328 s |

- Le coût d'une vérification ne dépend presque pas de la longueur de l'extrait : Whisper complète toujours l'audio à 30 s. Réduire la fenêtre à 1,5 s n'économise rien et fait perdre un réveil ; la recherche large (beam 5) coûte 20 % de plus sans gain.
- Sur la radio, 79 phrases et **aucun faux réveil**, quel que soit le réglage. Mais le discours ne contenait ni le prénom ni de son proche : à confirmer à l'usage, avec la télévision et des conversations.

### Constats

- **Le détecteur Silero est indispensable.** Sur le silence et les bruits de la pièce, il ne transmet rien à Whisper, donc rien n'est inventé. Sans lui, Whisper produit « Sous-titrage ST' 501 », « C'est parti, c'est parti » (absent de notre liste d'hallucinations) et, avec le prénom en amorce, **« Jason. Jason. Jason. Jason. »**.
- **La pause est une bonne parade au milieu d'une dictée** : « J'ai croisé Jason hier soir », « Tu peux dire à Jason que… » ne placent jamais le prénom en début de phrase, alors que « …demain matin, point. [pause] Jason, efface la phrase » le place 4 fois sur 4. « J'ai son numéro » et « la saison » ne réveillent jamais, même avec la comparaison approchée.
- **Les morceaux coupés par une pause ne doivent pas être transcrits séparément pour la commande** : « Documents » seul devient « Voici le dossier Documents. ». La commande finale se transcrit sur l'ensemble de la capture, ce qui donne chaque fois le bon texte.
- **Indice pour la fin de phrase** : sur une phrase en suspens, Whisper écrit souvent des points de suspension (« pour lui dire que… », « cherche-moi… », « la météo de… »).
- Réponses à une confirmation : toutes justes avec l'amorce en forme de commande ; sans amorce, une fois « Vas-y » → « La vie ! ». Prévoir une amorce propre à la validation (« Oui. Non. Vas-y. Laisse tomber. »). Pas de « Merci. » inventé dans cet essai.

### Décisions (validées le 5 décembre 2026)

1. **Veille = Silero + Whisper avec une amorce en forme de commande** contenant le prénom ; la commande finale est transcrite sur toute la capture.
2. **Par défaut, large-v3-turbo déjà chargé** : pas de mémoire en plus, 0,5 s par vérification. **small** en option (deux fois moins de calcul, +0,5 Go de mémoire graphique) et pour les machines sans carte graphique (processeur, 0,8 s) : la veille reste locale même quand la dictée passe par un moteur en ligne.
3. Ajouter « C'est parti » aux hallucinations connues, en phrase entière seulement.
4. Le court réglage du prénom reste utile pour **vérifier** la reconnaissance (prénom rare, accent), mais aucune liste de variantes n'a été nécessaire avec la bonne amorce.

### Complément du 6 décembre 2026 : essai réel et prises à la place habituelle

Premier essai réel du mode mains libres (micro USB OnLan-MC30, à la place habituelle de la dictée) : le prénom est souvent manqué. Corpus `tests/corpus/wake_far.json` (18 prises : près du micro, puis à la place habituelle), rejoué dans la veille par blocs de 0,1 s avec le vrai Silero et le vrai Whisper.

- **Niveaux** : parole vers -41 dBFS, silence de la pièce vers -45 dBFS (près du micro : parole vers -35 dBFS). Silero ne dépend pas du volume (les prises atténuées de 30 dB sont détectées presque pareil) ; la conversion 48 → 16 kHz bloc par bloc est identique à la conversion d'un seul coup.
- **Prénom seul suivi d'une pause** : Whisper l'écrit « Tschüss. », « J'ai zun. » ou « See you soon. » selon l'amorce et la largeur de la recherche ; un mot court isolé manque de contexte. Vérifié avec la phrase qui suit (« jason, quel temps fera-t-il demain à Lyon ? »), il est reconnu à chaque fois.
- **Décision** : une phrase courte rejetée (1,5 s au plus) est gardée 2 s ; si l'on reparle entre-temps, les deux sont vérifiées ensemble. Résultat : 8 commandes sur 8 à la place habituelle (7 sur 8 avant), aucun faux réveil sur l'ensemble des corpus (conversation, vrais Jason, silences, bruits, radio).
- Corrigés en passant : une demande captée après le prénom n'est plus abandonnée en silence quand le second passage de Silero la trouve trop faible ; si rien n'est compris, l'assistant le dit et l'on peut répéter sans le prénom. Les sons de réveil et de fin sont désactivés par défaut : ils arrivaient trop tard pour servir (le prénom n'est vérifié qu'à la fin de la phrase).

## 4.2 Fin d'une demande en mains libres — 6 décembre 2026

`spikes/bench_turn.py` rejoue chaque demande enregistrée (éléments avec une commande de `wake.json` et `wake_far.json`, plus `pause-01` et `hes-01` : 18 enregistrements × 2 prises, dont 7 avec une vraie hésitation au milieu) dans Silero au fil de l'eau, 32 ms à la fois. À chaque pause (0,2 s de silence après de la parole), trois indices sur l'audio entendu jusque-là :

- **intonation** : Smart Turn v3.2 (Pipecat ; code et poids sous **licence BSD-2**, 23 langues dont le français, 94 % de réussite annoncée en français). Modèle ONNX de 8,7 Mo (`smart-turn-v3.2-cpu.onnx`, encodeur de Whisper Tiny), sur le processeur : **36 ms** médian, 110 ms au pire, sur les 8 dernières secondes. Aucune dépendance nouvelle : onnxruntime est déjà là (Silero), et le spectrogramme de faster-whisper donne exactement les entrées de `WhisperFeatureExtractor` de transformers (écart 5·10⁻⁶) une fois l'audio normalisé ;
- **texte** : transcription de ce qui a été dit (large-v3-turbo, ~0,3 s par pause) ; inachevé si elle finit par « … » ou par un mot qui ne termine pas une phrase (« euh », « de », « pour », « que »…) ;
- **fin naturelle** : « s'il te plaît », « merci », « vas-y ».

La pause qui suit le prénom seul n'est pas comptée : la veille la traite déjà (6 s pour formuler la demande).

| Politique (silence avant l'envoi) | Envois trop tôt | Délai moyen après la fin | Délai max |
|---|---|---|---|
| 1,5 s (provisoire actuel) | 5/36 | 1,50 s | 1,5 s |
| 1,0 s | 9/36 | 1,00 s | 1,0 s |
| 3,0 s | 0/36 | 3,00 s | 3,0 s |
| texte seul : 1 s, ou 5 s si inachevé | 3/36 | 0,92 s | 1,0 s |
| Smart Turn seul : 1 s, ou 5 s si inachevé | 1/36 | 1,80 s | 5,0 s |
| texte ou Smart Turn inachevé : 5 s, sinon 1 s | 1/36 | 1,72 s | 5,0 s |
| **gradué : 1 s si les deux jugent la phrase finie, 2,5 s si l'un doute, 5 s si les deux** | **1/36** | **1,22 s** | 2,5 s |
| gradué 1 / 3 / 5 s | 1/36 | 1,32 s | 3,0 s |
| gradué 0,8 / 2,5 / 5 s | 2/36 | 1,04 s | 2,5 s |

### Constats

- **Smart Turn est l'indice le plus sûr au milieu d'une phrase** : 0,005 à 0,04 sur toutes les vraies hésitations (« pour lui dire que… », « cherche-moi euh… », « quelle est la météo… » en voix suspendue, « Je voudrais… »), y compris là où le texte paraît fini (« Quelle est la météo ? »). Seul raté : « ouvre le dossier [2 s] Documents » (0,70 et 0,30), réellement ambigu puisque « ouvre le dossier » est une demande complète.
- **Mais il doute parfois d'une vraie fin** : « Jason, ouvre le navigateur » prononcé à la française (0,28), une question (« …ce week-end ? », 0,03 une fois sur deux), une dictée finie par « point » (0,06 à 0,34). D'où la politique graduée : le texte, qui juge ces phrases finies, ramène l'attente à 2,5 s au lieu de 5.
- **Le texte seul ne suffit pas** : Whisper ponctue souvent une phrase en suspens comme une phrase finie (« Quelle est la météo ? », « ouvre le dossier, ») et efface les « euh » selon l'amorce.
- **L'amorce de la veille déborde dans le texte** : avec « Jason, ouvre le dossier Documents. », Whisper écrit « ouvre le dossier Documents. » avant que « Documents » soit dit, ou « ouvre le dossier » après le prénom seul. L'amorce « Jason, » garde les « euh » (« Cherche moi, euh… ») et n'invente rien ; sans amorce, « Jason, cherche-moi. » perd l'hésitation (6 envois trop tôt au lieu de 3 pour le texte seul). Mêmes résultats pour la politique graduée avec les trois amorces.
- Corpus encore petit : 7 hésitations seulement, toutes lues sur consigne. À compléter par des demandes plus naturelles avant de fixer les réglages.

### Complément : demandes naturelles, rattrapage et rejeu dans la vraie veille

- **Corpus `tests/corpus/turn.json`** (12 demandes dites en réfléchissant, à la place habituelle) : pause après un article, « euh » de 4 s, énumération, question, correction en cours de route… Sur les 48 prises, le silence de 1,5 s coupe 12 demandes ; la règle graduée en coupe 3, toutes des phrases complètes suivies d'un ajout : « ouvre le dossier [2 s] Documents », « Ouvre Firefox. [2 s] Et va sur le site de la météo », « ouvre le dossier Images, [1 s] non, Vidéos ». Aucun indice ne peut les deviner.
- **Rattrapage** (simulé : la parole reprend dans la seconde qui suit l'envoi) : avec une seconde, la règle graduée ne coupe plus aucune demande, pour 3 rattrapages et 1,18 s de délai moyen ; le texte seul y arriverait aussi, mais avec 5 rattrapages, chacun étant un appel au modèle abandonné.
- **Rejeu dans la vraie veille** (Silero, Whisper, Smart Turn, blocs de 0,1 s, les 40 demandes commençant par « Jason ») : toutes envoyées en entier, dont 5 rattrapées, **1,0 s en moyenne** après la fin de la parole, 2,5 s au plus. Deux corrections en route :
  - la pause trouvée en même temps que le prénom arrive après 0,7 s de silence : jugée ainsi, « Jason, ouvre le navigateur » prononcé à la française tombait à 0,02 pour Smart Turn (0,94 avec 0,2 s de silence, comme à l'entraînement du modèle) ; le juge ne garde plus que 0,2 s de silence ;
  - Whisper termine parfois une demande finie par une virgule (« Jason ouvre le navigateur, »), sans doute à l'imitation de l'amorce « Jason, » : la virgule finale, d'abord retenue comme indice, n'en est plus un.
- **Prénom seul mal lu en veille** : « Jason [1 s] quel temps… » était lu « Jason, ouvre le dossier. » en veille (l'exemple de l'amorce), donc pris pour une demande ; le juge, sans exemple de commande, entend « Jason, » seul et la veille attend la demande.

## 4.3 Réponses à une confirmation vocale — 6 décembre 2026

Les réponses enregistrées pendant l'essai 4.1 (`answer-*` : « Oui », « Vas-y », « D'accord », « Non », « Laisse tomber », « Oui… attends, non », 2 prises chacune) et les enregistrements sans réponse (bruits, radio, silences, phrases) passent par la vraie veille en mode « réponse » (Silero au fil de l'eau), puis par large-v3-turbo avec différentes amorces, puis par la classification oui / non / incompris.

- **Amorce « Oui. Non. Vas-y. D'accord. Laisse tomber. »** : 12 réponses sur 12 bien classées (un « oui » mêlé d'un « non » refuse). Sans amorce ou avec une amorce plus courte, une prise de « Vas-y » devient « La vie ».
- **Silence** : Silero ne laisse rien passer. Sans Silero (essai à part), Whisper recopie l'amorce sur le silence (« Laisse tomber. », « D'accord. ») : d'où la règle de ne transcrire qu'une parole détectée.
- **Bruits courts** : deux passent Silero (un bruit de `noise-1`, la fin de `neg-jason-1`, ~1,1 s) et deviennent « D'accord. » et « Oui. » avec l'amorce : deux **faux oui**. Une amorce finissant par « Non, laisse tomber. » en fait des refus, mais rate un « Vas-y ».
- **Confiance de Whisper** (log-probabilité moyenne la plus basse des segments) : -0,23 à -0,60 sur les vraies réponses, -0,81 et -0,82 sur les deux faux oui ; la probabilité « pas de parole » vaut 0 partout et ne sert à rien.
- **Décision** : garder l'amorce, n'accepter un oui à la voix qu'avec une confiance d'au moins -0,7 (sinon la question est reposée), accepter tout non. Marge faible, sur peu d'exemples : à surveiller à l'usage (le terminal de `aivc -v` affiche la confiance de chaque réponse).

## 4.4 Prénom reconnu par comparaison avec les prises de l'utilisateur — 6 décembre 2026

Idée de l'utilisateur : enregistrer le prénom plusieurs fois, à plusieurs distances du micro, et comparer le son en continu à ces prises, au lieu de faire transcrire chaque phrase par Whisper. `spikes/bench_wake_match.py`, corpus `tests/corpus/wake_tune.json` (micro USB, enregistré le 6 décembre) : le prénom répété 5 fois près du micro, à la place habituelle et loin (les modèles), des demandes, le prénom enchaîné sans pause (« Bon, c'est bon pour moi. Jason, ferme la fenêtre. »), à voix basse, lancé vite, des sons proches (« J'ai son numéro », « saison », « Jacques », « Jessica »…), de vrais Jason, 2 min 36 de conversation libre. S'y ajoutent `wake_far.json` (même micro) et `wake.json` (autre micro, analogique) : 94 enregistrements, 18 min 24.

Méthode : une représentation du son toutes les 20 ms ; chaque prise du prénom devient un modèle ; DTW de sous-séquence (le modèle peut se trouver n'importe où, prononcé 2 fois plus vite ou plus lentement), distance cosinus moyenne le long du meilleur chemin. Validation croisée : modèles tirés de la première série de prises, essai sur tout le reste, puis l'inverse. « Sans faux réveil » : seuil placé sous le meilleur score obtenu ailleurs que sur un prénom (14,9 min de parole et de bruit, dont 5 min 28 de radio et la conversation de l'utilisateur).

Les prénoms ont été repérés avec les mots horodatés de Whisper small, recalés sur les débuts de parole (Silero à 0,25). Turbo place souvent le prénom une seconde trop tard, et ses horodatages sur un mot répété dérivent jusqu'à 1,5 s ; les prises du réglage sont donc découpées au volume du son.

### Veille actuelle (rejouée sur les mêmes enregistrements)

**42 prénoms sur 50**, aucun faux réveil. Les 8 ratés :
- les **4 prénoms dits sans pause** : la veille ne cherche le prénom qu'en tête d'une phrase découpée par Silero ;
- les **4 demandes « loin »** : Silero n'y dépasse pas 0,49 à 0,63, sous son seuil de 0,5. Ce n'est donc pas Whisper qui manque le prénom : **la parole lointaine n'est pas détectée**. C'est aussi le cas de toute la prise « loin » n° 1 du réglage.

### Représentations comparées

| Représentation | Trouvés sans faux réveil (pli 1 / pli 2) | Un seuil par distance | Calcul (processeur) |
|---|---|---|---|
| MFCC (aucun modèle) | 92 % / 78 % | 95 % / 95 % | négligeable |
| openWakeWord (speech_embedding de Google ; licence des fichiers ONNX non tranchée) | 62 % / 71 % | 72 % / 72 % | 0,01 s par s |
| WavLM base plus, couche 6 (MIT) | 86 % / 94 % | 97 % / 98 % | 0,04 s par s |
| Encodeur Whisper base, couche 5, hors ligne | 97 % / 97 % | 97 % / 97 % | 0,04 s par s |
| **Encodeur Whisper base, couche 6, au fil de l'eau** (2 s de contexte, toutes les 0,5 s) | **98 % / 97 %** | **98 % / 98 %** | **30 ms par bloc de 0,5 s** |
| Encodeur Whisper tiny, au fil de l'eau | 78 à 83 % | 77 à 89 % | 10 ms par bloc |

- Au fil de l'eau, l'encodeur ne reçoit que les 2,5 dernières secondes (positions coupées à cette longueur, pas de remplissage à 30 s), sans connaître la suite. C'est la condition réelle, et la dernière couche y est la meilleure.
- **Un modèle par distance, chacun avec son seuil** (idée de l'utilisateur) : MFCC et WavLM y gagnent beaucoup (MFCC de 78 à 95 %), Whisper base peu, car il est déjà bon avec tous les modèles réunis.
- Les prises de `wake.json` (autre micro, une semaine plus tôt) sont trouvées avec les modèles du micro USB.
- **Les vrais Jason ont les mêmes scores qu'un appel** (0,31 à 0,48 pour Whisper base, contre 0,13 à 0,35 pour les appels) : la comparaison seule ne peut pas les écarter.

### Comparaison + confirmation par Whisper

La comparaison (Whisper base, couche 6, au fil de l'eau) donne l'alerte avec un seuil plus large. Whisper turbo, déjà chargé, transcrit alors 3 s avant et 2,5 s après, avec l'amorce « Bon, c'est fait. Jason, ouvre le dossier Documents. ». On accepte si le prénom commence une phrase : premier mot, ou après « . ! ? … ».

| Seuil de l'alerte | Prénoms (pli 1 / pli 2) | Vrais Jason retenus (10) | Faux réveils | Alertes confirmées par Whisper |
|---|---|---|---|---|
| 0,33 | 49/50 / 49/50 | 0 | 0 | 57 / 59 |
| **0,36** | **49/50 / 50/50** | **0** | **0** | 78 / 107 |
| 0,40 | 49/50 / 50/50 | 0 | 2 à 3 | 172 / 254 |

- Le seul « raté » du pli 1 est un prénom dont l'alerte a été comptée à côté de lui, à cause de son repérage : en pratique, 50 sur 50.
- Les quelques alertes restantes sont des doublons sur un vrai prénom, une seconde après lui ; la capture de la demande serait déjà en cours. Ce ne sont pas des réveils en plus.
- Pour les vrais Jason, « Tu as vu Jason ce matin ? », « J'ai croisé Jason… », « Tu peux dire à Jason que… » : prénom au milieu d'une phrase, jamais retenu. Une pause seule ne suffit pas : Whisper ponctue bien la fin d'une phrase avant le prénom (« …pour moi. Jason, ferme la fenêtre. »), et la règle « pause ≥ 0,3 s » n'apporte rien de plus que la ponctuation.
- **Whisper ne travaille plus qu'aux alertes** : 78 à 107 en 18 min d'enregistrements, les vrais prénoms compris. La veille actuelle transcrit chaque phrase entendue.

### Constats

1. **L'idée tient** : avec les prises de l'utilisateur, la comparaison trouve le prénom **là où la veille actuelle le manque** (sans pause, de loin) et réagit **dès que le prénom est dit**, sans attendre la fin de la phrase.
2. **La confirmation par Whisper reste nécessaire** pour les vrais Jason ; elle ne coûte que pendant les alertes.
3. **La parole lointaine échappe à Silero** (sous 0,5) : à corriger aussi pour la fin d'une demande, qui repose sur Silero (une demande dite de loin pourrait être coupée trop tôt).
4. Limites de l'essai : une seule voix, une seule journée de prises, 14,9 min de négatifs (marge étroite sans confirmation : pire prénom 0,33 à 0,35, meilleur négatif 0,30 à 0,31). Avant de rendre la confirmation moins stricte, il faudra des heures de télévision et de conversations.

### Complément : mise en œuvre et rejeu dans la vraie veille

Encodeur réécrit en numpy (`wake/voice.py`) : mêmes représentations que transformers (similarité ≥ 0,9999993), 36 ms par bloc de 0,5 s. `spikes/replay_voice.py` construit l'empreinte par le vrai réglage (`build_voice`) à partir d'une série de prises, puis rejoue chaque enregistrement dans la vraie veille par blocs de 0,1 s : Silero, comparaison, confirmation par Whisper turbo, transcription de la demande.

- **Contexte de la confirmation** : avec 3 s avant le prénom, Whisper invente « C'est parti. » sur une demande lointaine précédée de silence ; avec 2 s, « J'ai sommeil » passe une fois pour le prénom ; **1,5 s avant et 1 s après** : aucun faux réveil. 1,5 s après n'apporte rien et retarde le réveil (1,1 s).
- **Résultat** (deux validations croisées, 50 prénoms chacune) : 48 et 50 prénoms, aucun faux réveil, aucun des 10 vrais Jason, réveil 0,8 s après la fin du prénom (1,4 s au plus). Les deux ratés : « Jason, ferme ça » lancé très vite (pas d'alerte), une demande lointaine.
- Corrigés en route : la comparaison garde les 2 dernières secondes pendant un silence (sinon le premier mot était calculé sans contexte, autrement que les modèles, et un « Jason » dit seul était manqué) ; le prénom n'est « seul » que si rien n'a été dit après lui (Whisper, une seconde après le prénom, n'entend parfois que « Jason ? » alors que la demande a commencé).

## 4.5 Dictée en flux — 7 décembre 2026

Texte tapé pendant qu'on parle, par phrases entières (choix de l'utilisateur du 6 décembre : les mots sont retenus jusqu'à une phrase intelligible, plutôt que tapés tôt puis corrigés). `spikes/bench_stream.py` rejoue une longue dictée comme si elle venait du micro : horloge virtuelle, l'audio arrive en temps réel, chaque passe de Whisper (large-v3-turbo, carte graphique, recherche gloutonne) prend son vrai temps de calcul et la suivante l'attend. Le service `aivc tray` tournait en même temps sur la même carte.

Corpus :
- `tests/corpus/stream.json`, enregistré par l'utilisateur le 7 décembre : 8 dictées de 16 à 39 s (courriel, liste, phrase de 28 s sans pause, pauses de réflexion de 2 à 3 s au milieu des phrases, « à la ligne [pause] d'arrivée », ponctuation automatique, place habituelle, commandes « Jason » pour plus tard) ;
- les dictées de `sentences.json` mises bout à bout (blancs de 0,2 à 2,5 s) : 2 flux en mode dictée de 2 min 30, 2 en ponctuation automatique.

Mesures : écart de texte (mots et ponctuation, distance d'édition) avec le texte attendu et avec **une capture au clavier du même enregistrement** (même modèle, recherche en faisceau de 5) ; délai entre la fin d'un mot et sa frappe ; délai entre le dernier mot d'une phrase et sa frappe ; calcul sur la carte graphique par seconde de parole.

### Méthodes

- **Aux pauses** (`seg`) : à chaque pause de 0,5 s (Silero au fil de l'eau), Whisper transcrit la phrase en cours.
- **Glissante** (`la1`, LocalAgreement-2 de whisper_streaming, ÚFAL, MIT) : en plus, une passe chaque seconde ; les mots sur lesquels deux passes successives s'accordent sont stables.
- **Hybride** (`hyb1`) : aux pauses, et glissante seulement après 4 s de parole sans pause.

Pour toutes :
- le **tampon audio est la phrase en cours** : il commence à la pause qui précède le premier mot non tapé, et chaque passe le retranscrit en entier et remplace les mots en attente. Les mots déjà tapés qu'il contient encore sont retirés en alignant le texte (les horodatages des mots de turbo dérivent). L'amorce est le texte tapé avant le tampon : avec les mots qu'il va entendre, Whisper les saute.
- **Frappe** : le texte en attente passe par le vrai post-traitement. Il est tapé jusqu'à la dernière fin de phrase (sortie finissant par . ? ! … ou un retour à la ligne) confirmée par 2 mots de plus (mode dictée : « à la ligne » puis « d'arrivée ») ou par 1 s de silence. Une phrase de 8 mots ou plus peut aussi partir à une virgule. Chaque morceau passe par le même `DictationFormatter` que des dictées au clavier successives.

### Résultats (dictées de l'utilisateur, moyenne de 8)

| Méthode | Écart avec une capture au clavier | Délai d'un mot (moyen / 90 %) | Délai d'une phrase | Calcul pendant la parole |
|---|---|---|---|---|
| Aux pauses | 9,3 % | 5,3 s / 8,5 s | 2,4 s | 10 % |
| Glissante (1 s) | 7,7 % | 4,9 s / 8,2 s | 2,1 s | 30 % |
| **Hybride** | **5,1 %** | 5,2 s / 8,5 s | 2,3 s | **16 %** |

Une passe prend 0,3 s environ. Sur les flux de `sentences.json` : écart de 6 à 7 % pour les trois méthodes ; délai d'une phrase 1,4 à 1,7 s. Sur 2 min 30 d'une traite, **la dictée en flux fait mieux qu'une capture unique** (16 % d'écart avec le texte attendu pour la capture, 13 % en flux) : au-delà de 30 s, la capture perd des « point ».

Par dictée (méthode hybride) :
- courriel, place habituelle, ponctuation automatique : même texte qu'au clavier, à un mot près ; phrase tapée **1,3 s** après son dernier mot ;
- **pauses de réflexion** (st-think) : **la phrase n'est pas tapée à moitié** pendant les pauses de 2 à 3 s ; elle part entière ;
- liste (st-notes) : exacte en hybride ; aux pauses seules, Whisper écrit « tiret le budget point » pour « tiret le budget est validé ». Il recopie l'amorce de style (« …à la ligne tiret le budget point à la ligne… »), dont le corpus reprend les mots ;
- **phrase de 28 s sans pause** (st-run) : un premier morceau est tapé à la première virgule (10 à 13 s) ; ensuite, la virgule après « enregistrées » se perd à la retranscription, et le reste attend la fin ;
- « à la ligne [pause] d'arrivée » (st-ambig) : la pause de l'utilisateur a dépassé 1 s, et le retour à la ligne est parti ;
- commandes (st-cmd) : « Jason, efface la dernière phrase » et « Jason, c'est fini » sont tapés comme du texte (le préfixe n'est pas encore géré).

### Corrigés en route (à reprendre dans la mise en œuvre)

1. **Pas de mots horodatés pour repérer ce qui est déjà validé** : les horodatages de turbo dérivent (mots perdus ou doublés) ; l'alignement se fait sur le texte, et seulement sur le début du tampon (sinon il accroche un « de » ou un « la » plus loin).
2. **L'amorce ne contient jamais l'audio du tampon** : sinon Whisper rend souvent une transcription vide.
3. **Les relances à température plus élevée seulement contre les boucles** (`log_prob_threshold=None`) : sans relance, Whisper a répété « tiret le plan de la ligne » 30 fois ; avec les réglages par défaut, une passe prenait jusqu'à 1,5 s. S'y ajoute un filtre : une suite de mots répétée 3 fois de suite n'est gardée qu'une fois.
4. **Un mot dit seul après une pause** (« …de milieu de gamme [pause] point ») est mal reconnu sans sa phrase (« quoi », « bon ») : d'où le tampon qui couvre la phrase entière. Réentendre seulement le segment précédent et le retirer, par le texte ou par le temps, faisait plus d'erreurs.
5. L'amorce de style est suivie du texte tapé avant le tampon. *Le banc ne la donnait qu'au début (80 premiers caractères) ; le rejeu dans le vrai moteur a montré qu'il faut la garder tout du long (complément ci-dessous).*
6. Un « ? » isolé (espace française) est rattaché au mot précédent.

### Constats

1. **La dictée en flux tient la qualité d'une capture au clavier** : 5 % d'écart en hybride, souvent le même texte.
2. **Le délai vient surtout d'attendre la phrase entière** : une phrase est tapée 1,3 à 2,3 s après son dernier mot, un mot 4 à 5 s après avoir été dit en moyenne. Taper aux virgules ne joue que pour les phrases longues.
3. **L'hybride est le meilleur compromis** : la qualité de la glissante pour la moitié de son calcul. La passe glissante sert surtout à valider des mots pendant une longue phrase sans pause, et elle corrige au passage certaines erreurs des passes aux pauses. Une passe de 0,3 s par seconde de parole occupe la carte graphique pendant qu'on parle : rien n'est calculé dans le silence.
4. whisper_streaming n'est pas nécessaire comme dépendance : le principe (accord de deux passes) tient en quelques lignes, à refaire autour de notre tampon par phrase.
5. Limites :
   - une seule prise par dictée ;
   - « à la ligne » suivi d'une pause de plus de 1 s : le retour à la ligne part (rare ; le corriger après coup demanderait d'effacer) ;
   - en ponctuation automatique, Whisper met un point à chaque pause (« L'histoire commence lentement. Mais… ») ;
   - l'amorce de style peut être recopiée quand une passe s'arrête au milieu d'une liste.

### Complément : juge de fin de phrase, virgules, seuil de la passe glissante (avis de l'utilisateur)

Questions de l'utilisateur après les premiers résultats : taper une phrase à la fin d'une idée plutôt qu'à une virgule, s'aider du juge de fin de demande (`wake/turn.py` : intonation par Smart Turn et indices du texte) pour confirmer une fin de phrase, et ne lancer la passe glissante qu'après plus de 4 s de parole (on dicte par phrases, séparées de pauses de plus d'une seconde).

Banc relancé sur les 8 dictées et les 2 flux en ponctuation automatique, sans frappe aux virgules (sauf quand la phrase remplit 20 s de tampon : Whisper n'entend que 30 s), passe glissante après 8 s :

| | Écart avec une capture au clavier | Délai d'une phrase | Calcul |
|---|---|---|---|
| Fin confirmée par 1 s de silence (ou 2 mots) | 7,0 % | 2,7 s | 10 % |
| Fin confirmée par le juge : 0,7 s / 2,5 s / 5 s selon les doutes | 7,2 % | 3,2 s | 10 % |

- **Le juge n'aide pas la dictée** :
  - les pauses au milieu d'une phrase sont bien reconnues (Smart Turn 0,01 à 0,18 dans st-think), mais elles ne tapaient déjà rien : sans fin de phrase dite (« point »), rien ne part, quelle que soit la durée du silence ;
  - après « à la ligne [pause] d'arrivée », Smart Turn trouve une voix finie (0,97) : le retour à la ligne part quand même ;
  - à la place habituelle, il doute après de vraies fins de phrase (0,35 et 0,40 après « …ce soir point ») : la frappe passe de 1,3 à 3,9 s ;
  - en ponctuation automatique, il juge finies les pauses où Whisper met un point à tort (« commence lentement. Mais… », 0,98).
  
  Il est entraîné sur des tours de parole, pas sur une dictée où l'on dit « point ». **La ponctuation dite reste le meilleur signal.**
- **Passe glissante après 8 s : elle ne s'est jamais déclenchée** sur les dictées de l'utilisateur (une pause d'au moins 0,5 s vient toujours avant). L'hybride revient alors à la transcription aux pauses (10 % de calcul). Elle reste comme filet pour une longue tirade sans pause.
- Sans frappe aux virgules, la phrase de 28 s (st-run) part en deux morceaux : à 22 s (à une virgule, le tampon dépassant 20 s), puis à la fin.
- Reste st-notes : une passe à la pause après « tiret le budget » ajoute un « point » recopié de l'amorce de style, et ce point fait taper la phrase. Il faut une amorce de style qui ne ressemble pas à une liste, à choisir à la mise en œuvre.

### Complément : rejeu dans le vrai moteur (`dictation/stream.py`)

`spikes/replay_stream.py` rejoue les 8 dictées dans le moteur de la mise en œuvre : Silero au fil de l'eau, Whisper turbo, le formateur de la dictée. Seule la frappe est simulée.

- **Les commandes en cours de dictée marchent** (st-cmd) :
  - « Jason, efface la dernière phrase » efface « Je serai en retard demain matin. » (33 retours arrière) ;
  - « Jason m'a prêté sa voiture » et « J'ai croisé Jason hier soir » sont tapés : ce sont de vrais prénoms ;
  - « Jason, c'est fini » termine la dictée.
- **Amorce de style** :
  - la retirer après 80 caractères faisait perdre la ponctuation dite (« virgule », « point » de st-think) et laissait un « point » recopié dans la liste (st-notes) ;
  - **gardée tout du long**, st-notes et st-think sortent exacts ;
  - une phrase d'exemple sans liste fait moins bien.
- Restent les défauts déjà vus :
  - « à la ligne [pause] d'arrivée » ;
  - « point d'interrogation » entendu « en interrogation » (aussi au clavier) ;
  - quelques mots mal entendus (« comparer » pour « comparé »).

## 2.5 Ponctuation dite après une pause de réflexion — 7 décembre 2026

Retour d'usage de l'utilisateur : il dicte en réfléchissant, et dit « point » ou « à la ligne » seul, quelques secondes après la fin de sa phrase ; ce mot est souvent perdu ou mal compris. Corpus `tests/corpus/late.json` enregistré par l'utilisateur (15 prises utiles : « point » et « à la ligne » tardifs, une hésitation, une toux, une respiration, des bruits de bureau), banc `spikes/bench_late.py` (vrai Silero, vrai Whisper turbo, les deux modes).

### Symptôme

Un mot court dit seul après un silence n'est presque plus de la parole pour Silero : 0,06 à 0,4 (0,86 sans pause), sous le seuil de 0,5. Au clavier, il est coupé avec le silence avant Whisper (la phrase arrive sans son point) ; en flux, il est rattrapé si une phrase suit (le tampon est retranscrit en entier), perdu si la dictée s'arrête là. Son niveau, lui, est 9 à 17 dB au-dessus du bruit de la pièce.

### Première correction, remplacée : la règle du niveau

Une trame nettement au-dessus du niveau de la pièce, plusieurs trames de suite, où Silero entend un peu de voix, comptait comme parole (`wake/vad.LevelGate`, la règle de la veille pour la parole lointaine). Prises justes sur 15 :

| Règle (dB / trames / Silero) | Clavier | En flux |
|---|---|---|
| Silero seul (avant) | 10 | 12 |
| 8 / 3 / 0,05 | 12 | 13 |
| 8 / 2 / 0,05 | 13 | 13 |
| 6 / 2 / 0,05 | 14 | 13 (la toux tapée « Et ») |
| 6 / 2 / 0,1 | 14 | 14 |

Essayé et écarté aussi : retranscrire à l'arrêt d'une dictée en flux ce qui suit la dernière passe : Whisper écrit un mot sur le silence de fin (« On », « Et », « Bonjour », « Ok oui bon ») dans 12 prises sur 15.

La cause réelle est apparue le même soir avec la veille (section suivante) : ce n'est pas le mot qui est faible, c'est Silero qui est devenu sourd pendant la pause.

## 2.5 / 4 Dérive de l'état de Silero — 7 décembre 2026

Retour d'usage : la veille « se met en veille » ; une à deux minutes après le démarrage, le prénom dit à voix basse (et même à voix normale, en insistant moins) ne réveille plus l'assistant ; au démarrage, et après une relance de l'application, tout marche (c'était aussi « le micro inactif après le verrouillage de l'écran »).

### Diagnostic

- le son n'y est pour rien : prénom à voix basse enregistré (`tests/corpus/wake_soft.json`, banc `spikes/bench_wake_soft.py`) : 16/16 réveils au rejeu ; en direct par le chemin de l'application (`spikes/probe_wake_live.py` : JACK 48 kHz, rééchantillonné) : même bruit de fond (−46 dB, un décalage continu de −0,005 du micro), réveils à chaque fois ;
- l'application elle-même, observée de l'intérieur (`spikes/probe_wake_service.py [--tray]`, espions sur la veille) : au début, Silero 0,75 à 0,98 sur la voix ; après 100 s, 0,38 puis 0,14 ; l'écart à la voix de l'utilisateur passe au-dessus du seuil ; ni « occupé », ni capture en cours ;
- cause : l'état du LSTM de Silero (`h`, `c`) porté d'une trame à l'autre dérive pendant les longues périodes sans parole (|c| monte à 100–300). La veille ne le remet jamais à zéro ; faster-whisper non plus (`get_speech_timestamps`, sur une capture entière). Tous les bancs rejouaient des prises courtes avec un Silero neuf : ils ne l'ont jamais vu.

| Après ce temps de bruit de la pièce | Voix basse (Silero max) |
|---|---|
| 0 s (neuf) | 0,88 |
| 4 s | 0,77 |
| 8 s | 0,60 (une pause de réflexion : le « point » tardif) |
| 20 s | 0,02 |
| 3 min | 0,03 (voix normale 0,01 ; silence numérique pur : 0,29) |

Le décalage continu n'y est pour rien (sans lui : 0,08 après 20 s).

### Correction

L'état de Silero est oublié après 2 s sans parole (trames sous 0,3) : `wake/vad.StreamingVad(reset_after_s)`, pour la veille, la dictée en flux, et le mode clavier, qui découpe maintenant la capture avec ce même Silero (`dictation/vad.py` : le découpage de faster-whisper reproduit, identique sur les 207 enregistrements sans la remise à zéro). Après 3 minutes de bruit de la pièce, la voix basse revient à 0,86–0,89 (1 s : 0,89–0,95 ; un état « adapté à la pièce », relu sur la dernière demi-seconde, n'apporte rien).

- veille, chaque prise après 1 min de bruit de la pièce (`bench_wake_soft.py --aged 60`) : prénom à voix basse et témoin à voix normale **0/20 → 20/20** (1 s ou 2 s : pareil) ; corpus du réglage (`--corpus wake_tune`, modèle jason) : 47/48 prénoms (référence, Silero neuf sans attente : 46/48), aucun faux réveil sur 2 min de conversation ni sur les vrais Jason, 2 réveils en trop de plus sur les phrases de sons proches ;
- ponctuation tardive (`bench_late.py`) : clavier **10 → 13/15**, flux 12 → 12/15 (les deux « point » de `late-point-1` passent ; la toux tapée « Et » en flux) ; échecs restants : le « point » chuchoté, la respiration avec « hmm » bouche fermée tapée « Ok » ;
- autres corpus (`spikes/bench_vad_reset.py`) : dictée principale 17/45 → 17/45 ; dictées longues : « disponible mardi après-midi ? » (au lieu de « … en interrogation »), « le budget est validé » (au lieu de « le budget. Validé »), un « de de » en moins ; une régression : la signature « Jean » d'un courriel lue « Bonjour » (une prise, au clavier) ;
- la règle du niveau en dictée : avec la remise à zéro, elle ne rattrape plus aucun mot et tape un bruit (« Bonjour ») : retirée ; elle reste dans la veille pour une demande dite de loin ;
- les bruits : Silero donne 0,78 à une respiration avec « hmm », 0,93 à une toux (déjà 0,93 en dérive) ; Whisper n'aide pas (probabilité « pas de parole » 0,00, confiance du « ok » inventé −0,72 contre −0,74 pour un vrai « oui », probabilité du mot 0,21 contre 0,06) : la dérive filtrait ces bruits par accident ; limite acceptée.

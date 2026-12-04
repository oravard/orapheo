# Plan de développement

Suivi des étapes. Les spécifications sont dans [SPEC.md](SPEC.md) et les résultats des essais techniques dans [spikes/REPORT.md](spikes/REPORT.md).

Légende : ✅ fait · 🟡 réalisée en partie (version opérationnelle, compléments plus tard) · 🔄 en cours · ⬜ à faire

## Étape 1 — Spécifications ✅

- ✅ Positionnement par rapport à l'existant (whisrs, Voxtype…) et approche hybride
- ✅ Spécifications fonctionnelles (SPEC.md)
- ✅ Choix techniques : Python + PySide6, Linux d'abord, outils exposés en MCP

## Étape 2 — Dictée en push-to-talk 🔄

- ✅ **2.0 Spikes** (voir spikes/REPORT.md)
  - transcription locale sur GPU (faster-whisper, large-v3-turbo) ;
  - transcription cloud (Groq) ;
  - saisie du texte ;
  - raccourci (evdev) ;
  - corpus de phrases enregistrées (tests/corpus).
- ✅ **2.1 Squelette** : projet uv, configuration TOML, moteurs de transcription local et cloud, abstraction de plateforme, tests
- ✅ **2.2 Chaîne complète en ligne de commande** (`aivc run`)
  - capture du micro, préchauffée au démarrage ;
  - suppression des silences (VAD Silero) ;
  - amorce de style et de vocabulaire ;
  - transcription, puis saisie dans la fenêtre active ;
  - **saisie par clavier virtuel uinput** selon la disposition XKB (wtype en secours), validée dans VSCodium, OnlyOffice et le terminal.
- ✅ **2.3 Post-traitement du français** (`dictation/postprocess.py`, règles dans `i18n/fr.py`)
  - ponctuation dictée : « virgule », « point », « à la ligne », « ouvrez les guillemets », « tiret »… ;
  - ambiguïtés résolues par le contexte : déterminant devant (« sur ce point »), compléments connus derrière (« point de départ », « à la ligne d'arrivée », « deux points en fin de match »), nombres (« 3 virgule 14 ») ;
  - typographie française : espaces insécables (fine avant `; ! ?`, normale avant `:` et `%` et dans `« »`), apostrophe `’` ; les deux sont désactivables ;
  - majuscules en début de phrase, d'une dictée à l'autre ; majuscule après `: «` ; casse du vocabulaire personnel ;
  - élisions (« que on » → « qu'on », « si il » → « s'il ») ; hésitations (« euh ») supprimées ;
  - filtre des hallucinations : « Merci. » seul, « Merci d'avoir regardé… », crédits de sous-titres ;
  - commandes d'édition : « efface le dernier mot », « efface la phrase », « annule » (par retours arrière, y compris sur la dictée précédente) ;
  - bascule vocale entre ponctuation dictée et automatique : dite seule, en début de dictée (retranscription immédiate dans le nouveau mode) ou en fin de dictée (pour la suivante) ;
  - tests sur les transcriptions réelles du corpus (`tests/corpus/transcripts.json`), `aivc transcribe` applique le post-traitement ;
  - amorce en minuscules confirmée, VAD réglée pour ne plus couper un « point » isolé (voir spikes/REPORT.md).
  - Retours du premier essai réel : « tiret » entendu « tirez » / « tirer » → mot ajouté à l'amorce, et ces variantes acceptées en début de ligne (`list-01` enregistré, validé en usage réel).
  - Reste à valider en usage réel (2.5) : listes de contextes à enrichir, nombres (« 1 250,50 € »).
- ✅ **2.4 Interface** (`aivc tray`, `ui/`), validée en usage réel
  - icône dans la barre système (SNI, compatible COSMIC) : chargement, prêt, écoute, transcription, pause, erreur ; infobulle avec la dernière dictée ; notifications pour les erreurs et les commandes vocales ;
  - menu : dictée active / en pause, mode de ponctuation, configuration, relancer (après une erreur), quitter ;
  - fenêtre de configuration en PySide6 : langue, ponctuation, typographie, vocabulaire ; moteur local (modèle, calcul) ou cloud (adresse, modèle, clé API, stockée en fichier privé) ; micro, touche de dictée (détection de la touche pressée), appui minimal ;
  - enregistrement du fichier de configuration en conservant les commentaires (tomlkit) ; redémarrage du service en gardant le modèle chargé quand la transcription ne change pas ;
  - service de dictée commun à `aivc run` et `aivc tray` ;
  - corrections trouvées en route : micros PipeWire à 48 kHz (rééchantillonnage), chargement du modèle sans accès réseau.
  - thème clair / sombre du système suivi (portail freedesktop, pour COSMIC que Qt ne reconnaît pas), y compris en cours d'exécution ; couleur d'accent du système : plus tard.
- 🔄 **2.5 Validation en usage réel**
  - 🔄 usage quotidien (dictée des prompts en permanence) : relevé `aivc stats` à faire ;
  - ✅ mesure des latences : durée de chaque étape (VAD, transcription, saisie) dans `aivc run -v`, journal `latency.csv` (sans le texte) et synthèse `aivc stats` ;
    - corpus rejoué sur GPU (44 dictées) : total médian 0,60 s pour 3 à 10 s de parole, dont transcription 0,37 s et **saisie 0,23 s** ; 2,0 s pour une dictée de 18 s (saisie 1,2 s pour 291 caractères) ;
    - la saisie (2 ms entre événements clavier) était le premier levier : essai réel sans perte jusqu'à 0,1 ms, pertes à 0 → **0,5 ms par défaut** (saisie 4 fois plus rapide, marge ×5) ;
  - ⬜ corrections ;
  - ✅ verrouillage des majuscules neutralisé pendant la saisie, puis rétabli : le clavier virtuel déclare un voyant Verr Maj, que le compositeur tient à jour ; validé en usage réel ;
  - 🔄 installation par `uv tool install '.[cuda]'` (Flatpak / AppImage plus tard, pour une version sans GPU) :
    - `aivc setup` : lanceur dans le menu, icône, démarrage avec la session ; vérification du clavier, de `/dev/uinput` (signale un accès accordé par la règle udev d'un autre logiciel, ici whisrs, et donne la nôtre), du micro, du GPU ; `--remove` ;
    - une seule instance à la fois (verrou dans le répertoire d'exécution) ;
    - `uv tool install` et `aivc setup` validés en usage réel ; reste à confirmer le démarrage automatique sous COSMIC.

## Étape 3 — LLM et outils (MCP) 🟡

Version opérationnelle et fonctionnelle (5 décembre 2026) : commandes à la voix, outils fichiers, applications, web, mail et système, autorisations, journal, lecture et modification des fenêtres (Firefox, Writer, Gmail, Thunderbird, éditeurs de texte, VSCodium). Les points à vérifier et à ajouter sont listés en fin d'étape, à reprendre en fin de projet.

Décisions (3 décembre 2026) :
- **LLM par défaut : OpenRouter**, modèles gratuits (les modèles cloud d'Ollama ne sont plus gratuits, et un modèle local ne tient pas avec Whisper dans les 8 Go du GPU). Un seul client de type OpenAI, donc Ollama local, Groq… restent possibles.
- **Touche des commandes : Maj droite** (la dictée reste sur Ctrl droite ; Alt droite est AltGr en français).
- **Le texte d'abord, la voix ensuite** : l'agent est mis au point avec `aivc ask "…"`, la voix n'est branchée qu'en 3.5.

- ✅ **3.0 Spike LLM** (`spikes/bench_llm.py`, voir spikes/REPORT.md) : 25 commandes françaises, 12 outils fictifs, 12 modèles gratuits d'OpenRouter.
  - **modèle par défaut : `nvidia/nemotron-3.5-lightning:free`** (97 % de bons appels sur 75, médiane 1,2 s) ; secours : `nemotron-3.5-super-vl:free` (lit aussi les images) ;
  - liste de modèles de secours essayés dans l'ordre (gemma-4 gratuit saturé : l'offre gratuite est instable) ;
  - observé : modèles qui prétendent avoir agi sans appeler d'outil, et un modèle qui nettoie le disque en réponse à « merci » → compte rendu tiré du journal, autorisations indispensables.
- ✅ **3.1 Cœur de l'agent** (`agent/`, commande `aivc ask`), validé par un essai réel
  - client LLM pour toute API de type OpenAI, avec liste de modèles essayés dans l'ordre (saturation, panne) ; clé dans `[llm] api_key_file` ou `AIVC_LLM_API_KEY`, vérifiée par `aivc setup` ;
  - client MCP (SDK `mcp` 2.x) : serveurs en sous-processus, ceux qui ne démarrent pas sont ignorés ; les serveurs fournis reçoivent l'environnement du bureau, les autres l'environnement minimal du SDK ;
  - boucle bornée (6 échanges par défaut, délai par appel d'outil), chaque appel enregistré comme une action réellement faite, erreurs d'outil et arguments invalides renvoyés au modèle ;
  - invite système en français : date, dossier personnel écrit `~` et seuls les dossiers standard nommés (rien de personnel envoyé), consigne de ne jamais prétendre avoir agi ;
  - premier serveur fourni : `web` (`web_search`, recherche ouverte dans le navigateur, DuckDuckGo par défaut, `AIVC_SEARCH_URL`) ;
  - essai réel : recherche météo en 5,6 s (2 échanges), blague sans outil en 1,2 s, demande sans outil adapté refusée honnêtement ;
  - en passant : la configuration n'enregistre plus que les valeurs différentes des défauts (une liste de modèles gratuits figée serait vite périmée).
- ✅ **3.2 Premiers serveurs MCP** (`mcp_servers/`, Python, SDK officiel `mcp`) : outils sans risque
  - `files` : `search_files` (nom avec motif, type, dates, taille, contenu des fichiers texte ; accents et casse ignorés ; dossiers cachés exclus ; plus récents d'abord ; 5 s au plus) et `open_path` ; chemins tolérants (« Downloads » → Téléchargements, sans accents) et affichés avec `~` ;
  - `apps` : `launch_app` (lanceurs freedesktop, Flatpak compris, `OnlyShowIn`/`NotShowIn` respectés ; « navigateur », « gestionnaire de fichiers », « messagerie », « éditeur de texte » → application par défaut du système, « terminal » → celui du bureau ; homonymes → liste renvoyée au modèle) et `open_project` (VS Code / VSCodium, nom approximatif : « à ivoire voix contrôle » → AIVoiceControl) ;
  - agent : au dernier échange autorisé, le modèle doit conclure sans outil (une facture introuvable donnait 6 recherches puis aucune réponse) ;
  - essai réel (lanceurs simulés) : projet, terminal, navigateur, dossier en 2 à 3 s ; recherche de PDF en 4,4 s ; « LibreOffice » ambigu → le modèle choisit Writer de lui-même ;
  - à savoir : les résultats d'outils (chemins de fichiers) partent chez le fournisseur du modèle ;
  - validé par un essai réel ; éditeur par défaut : VS Code.
- ✅ **3.3 Autorisations par modèle** (`agent/permissions.py`, section `[permissions]`)
  - risque déclaré par chaque outil (annotations MCP) ; un outil qui ne se déclare pas sans risque est traité comme à risque ;
  - deny / confirm / allow, résolus dans l'ordre : outil, catégorie (serveur), niveau safe/risky du modèle, niveau global ; motifs acceptés (`nvidia/*`) ; modèle sans profil : outils à risque interdits ; profils fournis pour les deux modèles par défaut : outils à risque avec confirmation ;
  - outils interdits non proposés au modèle, et vérification au moment de chaque appel avec le modèle qui l'a demandé (le modèle de secours a son propre profil) ;
  - confirmation dans le terminal pour `aivc ask` (oui / session / non ; sans terminal : refus) ; la fenêtre Qt viendra avec la voix (3.5) ;
  - décision enregistrée dans chaque action (auto, confirmed, session, refused, denied, invalid), pour le journal ;
  - premiers outils à risque : `move_path` et `trash_path` (corbeille via `gio`), limités au dossier personnel, hors fichiers cachés, sans écrasement, quel que soit le modèle ;
  - essai réel : corbeille refusée sans terminal (le modèle le dit sans réessayer) ; modèle sans profil → corbeille non proposée ; renommage confirmé en 1,9 s ;
  - en passant : les tables de la configuration (profils) se fusionnent avec les valeurs par défaut au chargement.
  - validé par un essai réel (renommer, corbeille acceptée puis refusée, dossier caché refusé).
- ✅ **3.4 Journal des actions** (`agent/journal.py`, `ui/journal.py`)
  - une ligne JSON par demande dans `~/.local/state/aivoicecontrol/actions.jsonl` : date, demande, modèles, réponse ou erreur, et pour chaque appel d'outil : paramètres, modèle, décision, résultat (2 000 caractères au plus), durée ; demandes sans outil comprises ;
  - compte rendu factuel tiré des actions enregistrées, pas de la réponse du modèle (`account`), pour les notifications et la voix ;
  - `aivc journal` et fenêtre « Journal des actions… » dans le menu de l'icône (demandes et actions en arbre, refus en rouge, mise à jour automatique quand le fichier change) ;
  - essai réel : blague (aucune action), projet ouvert après deux recherches inutiles, `.ssh` refusé.
  - validé par un essai réel.
- ✅ **3.5 Commandes à la voix** (`agent/runner.py`, `ui/confirm.py`), validé par un essai réel
  - push-to-talk sur **Maj droite** (`[hotkey] command_key`, vide = désactivé) ; une seule capture à la fois, le micro est partagé avec la dictée ;
  - Maj droite sert aussi aux majuscules : le micro ne s'ouvre qu'après 0,2 s de maintien sans autre touche, donc taper une majuscule ne l'ouvre jamais ;
  - transcription sans post-traitement de dictée : amorce réduite au vocabulaire, ponctuation de Whisper, seules les hallucinations connues sont retirées (« Merci. » seul n'atteint pas le modèle) ;
  - agent ouvert une fois sur son propre fil (boucle asyncio) : serveurs MCP démarrés au lancement, autorisations « pour la session » conservées jusqu'au redémarrage du service ; demandes traitées dans l'ordre, la dictée continue pendant ce temps ;
  - icône : « Écoute (commande) » (violet clair), « Réflexion… » (violet, trois points) ; une dictée pendant la réflexion revient à « Réflexion… » ;
  - notification : réponse du modèle, puis les actions réellement faites, tirées des enregistrements (« Aucune action effectuée. » sinon) ; un échec du modèle ne met pas l'icône en erreur ;
  - fenêtre de confirmation Qt (Autoriser / pour la session / Refuser, refus par défaut, Échap, sans réponse en 2 min → refus et fermeture) ;
  - configuration : touche des commandes, onglets « Commandes vocales » (adresse, modèles dans l'ordre, clé API enregistrée en fichier privé, nombre d'échanges) et « Autorisations » (niveaux des modèles non listés, profils par modèle ; réglages par catégorie et par outil conservés) ;
  - `aivc run` gère aussi les commandes (confirmation dans le terminal) ;
  - journal : modèle de chaque demande et de chaque action (colonne « Modèle » dans la fenêtre, `aivc journal`) ; replis enregistrés avec la raison de l'échec des modèles précédents (saturation 429, panne), signalés en orange ;
  - vérifié : `AgentRunner` réel avec OpenRouter et les serveurs fournis (lanceurs simulés) : recherche météo 4,7 s, corbeille → confirmation demandée, blague 0,8 s sans outil ; transcription des commandes sur GPU avec le corpus.
  - en passant : les tests n'atteignent plus la session D-Bus du bureau (ils laissaient des icônes fantômes dans la barre de COSMIC et envoyaient de vraies notifications) ;
  - relevé pour 3.7 : corbeille refusée par l'utilisateur, le modèle répond « refusée par le système (probablement le fichier n'existe pas) » — la ligne factuelle de la notification corrige.
- ✅ **3.6 Outils système** (`mcp_servers/system.py`, psutil ajouté : licence BSD, portable vers Windows), validé en essai réel
  - quatre outils en lecture seule, donc sans confirmation : `system_status` (allumé depuis, processeur, mémoire, batterie, carte graphique, plus gros consommateurs regroupés par programme), `disk_usage` (espace libre par disque, un disque monté plusieurs fois n'apparaît qu'une fois ; ou ce qui prend de la place dans un dossier, dossiers cachés compris), `service_status` (un service systemd, système ou utilisateur, avec ses derniers messages s'il est arrêté ou en échec ; sans nom : services en échec, instances d'un même modèle regroupées), `network_status` (accès à Internet, connexions actives, Wi-Fi et signal, VPN, adresses, passerelle, DNS ; avec `ports` : programmes à l'écoute, services système nommés d'après leur port, connexions ouvertes par programme) ;
  - taille d'un dossier : un `du` par élément, 8 en parallèle, arrêt au bout de 8 s avec résultat partiel signalé ; dossier personnel (3,6 millions de fichiers) mesuré en 0,8 s, cache chaud (fils Python en parallèle : plus lents à cause du GIL ; parcours Python seulement sans `du`) ;
  - nom de service approximatif : « ssh » → sshd.service ; références à des services supprimés ignorées ;
  - agent : un argument facultatif rempli par « None », « null » ou vide est retiré (le modèle écrivait `folder="None"`, d'où un appel en échec et un échange de plus) ; Markdown retiré des réponses dans les notifications ;
  - essai réel (11 outils) : 8 questions, bon outil à chaque fois, 1,1 à 5,5 s (« pourquoi mon ordinateur rame ? » → état + espace disque) ;
  - à savoir : les résultats partent chez le fournisseur du modèle (noms des dossiers du dossier personnel, noms des programmes, adresses locales, nom du Wi-Fi).
  - commandes système validées par un essai réel ;
  - retours d'usage : chemins dictés avec « slash » mal transcrits (Whisper écrit `workspace.surveo.target` ou `WorkspaceSurveoTarget`) :
    - l'amorce des commandes contient un exemple avec « slash », et « slash », « barre oblique » deviennent `/` avant d'aller au modèle ;
    - chemins tolérants : un élément introuvable est redécoupé sur les points ou les majuscules collées, si cela mène à des dossiers existants (`config.toml` reste entier) ;
    - `search_files` trouve aussi les dossiers (affichés en premier, type `folder`, y compris `target` ou `node_modules`, non parcourus), et retrouve un chemin collé quand rien ne correspond ;
    - rejoué : `workspace.surveo.target` ouvert en 1 appel, `WorkspaceSurveoTarget` en 2 (5,2 s) ;
  - journal : pour une commande à la voix, ce que Whisper a entendu (affiché quand il diffère de la demande transmise) et les durées audio et de transcription ; temps de réponse de chaque échange avec le modèle (un échange de 80 s observé avec le modèle gratuit, outils en 0,1 s).
- 🟡 **3.7 Revue de toutes les commandes** avec l'utilisateur, pour les enrichir (à poursuivre avec l'usage).
  - ✅ **Suivi de la conversation** (`agent/conversation.py`), validé en essai réel (mieux qu'avant, pas encore parfait ; idée de l'utilisateur à spécifier plus tard : une boucle de retour) : le modèle reçoit les échanges récents pour comprendre la demande courante (« quel est le dernier .doc ouvert ? » puis « ouvre LibreOffice » → Writer) :
    - les 5 dernières demandes (réglable, 0 pour désactiver) avec leur réponse et un résumé des actions (outil, paramètres, début du résultat), sans les résultats complets ; résumé construit sans appel au modèle (pas de délai) ;
    - placés juste avant la nouvelle demande, dans le message de l'utilisateur : en fin de prompt système, le petit modèle les ignorait ;
    - oubli après 10 min sans demande (réglable), entrée « Nouvelle conversation » dans le menu, commande vocale « oublie » / « oublie tout » / « nouvelle conversation » (répondue sans le modèle) ;
    - le modèle peut poser une question courte si la demande est ambiguë ; on lui répond par une nouvelle commande (« oui »), comprise grâce à l'historique ;
    - `launch_app` ambigu (« LibreOffice » → Writer, Calc, Impress) : le message de l'outil invite à choisir d'après les échanges récents, sinon à demander ;
    - chemins : tirets et espaces typographiques tolérés (le modèle recopiait `lettre‑mairie.doc` avec un tiret insécable depuis sa propre réponse) ;
    - journal : nombre de demandes précédentes transmises (`aivc journal` : « ↩ avec les N demande(s) précédente(s) », infobulle de la fenêtre) ;
    - essai réel (dossier personnel factice, nemotron lightning) : 3 fois sur 3, « Ouvre LibreOffice » après la question sur le .doc lance Writer, puis « oui » ouvre le fichier ; sans contexte, « Lance LibreOffice » demande lequel ; une demande sans rapport (blague) n'est pas influencée.
  - ✅ **Micro gardé ouvert** (`audio/capture.py`), validé en essai réel (plus aucune phrase perdue sans OBS) : avec le nouveau micro (entrée analogique de la carte mère), le début des phrases, parfois la phrase entière, était perdu, sauf quand OBS gardait le micro ouvert :
    - mesuré : la puce audio s'endort après 1 s sans usage (`snd_hda_intel power_save=1`, PipeWire suspend aussi la source) ; à chaque ouverture, un décalage continu au-delà de la saturation (crête 2,0, +6 dB) qui met 3,5 à 4 s à retomber au niveau d'une pièce calme (−50 dB) ;
    - le micro reste ouvert tant que la dictée est active (fermé en pause et à l'arrêt), rouvert de lui-même s'il s'est arrêté (débranché) ; option « Garder le micro ouvert » dans la configuration, activée par défaut (`[audio] keep_open`) ;
    - les 0,5 s précédant l'appui sur la touche sont gardées en mémoire (`preroll_s`) et ajoutées à la capture (parole commencée en même temps que l'appui, délai de 0,2 s de la touche des commandes) ; tampon vidé à chaque fin de capture (une capture ne répète pas la fin de la précédente) ; hors dictée, rien n'est conservé ni écrit ;
    - micro ouvert mesuré : −45 à −50 dB dès le début de la capture ;
    - en passant (mode micro fermé) : la capture commence avant l'ouverture du flux, les premiers blocs audio ne sont plus perdus.
  - ✅ **Boucle action → observation : lire le bureau avec AT-SPI2** (idée de l'utilisateur ; la capture d'écran est trop lourde pour les petits modèles) :
    - constat du 4 décembre 2026 : accessibilité désactivée sur la session (seuls 4 programmes GTK d'arrière-plan exposés) ; applications COSMIC (Fichiers, Terminal, Éditeur) compilées sans accessibilité, Paramètres en partie ; Firefox, LibreOffice, GTK et Qt l'exposent si elle est active à leur démarrage ; Chromium et Electron (Wavebox, VSCodium, Obsidian) peut-être seulement avec `--force-renderer-accessibility` ;
    - pistes : fenêtre active seulement, arbre élagué (éléments visibles et interactifs, libellés, titres, numérotés, ~150 lignes) ; outils `read_window` et `act` (cliquer, saisir, choisir, sans coordonnées) ; les outils joignent eux-mêmes l'état observé à leur résultat (« Writer lancé, fenêtre « Sans nom 1 » au premier plan ») ; accès D-Bus direct en Python pur plutôt que PyGObject ;
    - confidentialité : le contenu des fenêtres partirait chez le fournisseur du modèle → catégorie « lecture de l'écran » avec confirmation par défaut, programmes jamais lus (mots de passe…) ;
    - ✅ essai du 4 décembre 2026 (accessibilité activée, programmes relancés ; arbre de la fenêtre élagué aux éléments visibles, interactifs ou textuels) :
      - Firefox (Wikipédia) 317 éléments → 161 gardés, ~2 500 jetons, 0,04 s ; Writer 920 → 131, ~1 650 jetons, 0,07 s ; Mission Center (GTK4) 496 → 267, ~4 400 jetons, 0,19 s ; Obsidian 569 → 199, ~2 300 jetons ; Wavebox (page GitHub) 713 → 340, ~5 250 jetons ; lecture toujours sous 0,2 s ;
      - utilisable : onglets, barre d'adresse et sa valeur, boutons avec leur action (`press`, `jump`, `switch`…), champs modifiables, titres et paragraphes de la page ; paragraphes du document Writer lisibles et modifiables ; onglets masqués absents (messagerie de Wavebox non lue) ;
      - Chromium et Electron (VSCodium, Obsidian, Wavebox) : rien sans `--force-renderer-accessibility` au lancement (option à passer à l'AppImage, pas à `~/.local/bin/obsidian` qui est l'outil en ligne de commande d'Obsidian) ; VSCodium passerait sans doute en mode « lecteur d'écran » (`editor.accessibilitySupport` à régler) ;
      - Obsidian : ses boutons sont des `section` nommées sans action, l'explorateur de fichiers des `static` entourés d'espaces invisibles ;
      - applications COSMIC (Fichiers…) absentes ;
      - élagage à améliorer : doublons (élément de liste + lien, étiquette + bouton, menus de Writer deux fois), liens dans le texte remplacés par `￼` (à remplacer par leur texte), cellules de tableau GTK4 répétées, faux « inactif » en GTK4, espaces invisibles ;
      - fenêtre active peu fiable : VSCodium et Wavebox se déclaraient tous deux actifs (Wayland) ; le compositeur COSMIC publie la vraie liste des fenêtres et l'active (`zcosmic_toplevel_info_v1`) et permet d'en activer une (`zcosmic_toplevel_manager_v1`), applications COSMIC comprises ;
      - confidentialité : les titres de tous les onglets Firefox remontent (banque, courtage…).
    - ✅ **partie 1, observer** (`desktop/`, serveur `desktop`), validée par un essai réel (pages Firefox, documents Writer, notes Obsidian) :
      - `list_windows` : fenêtres ouvertes d'après le compositeur (client Wayland en Python pur, protocoles `ext_foreign_toplevel_list_v1` et `zcosmic_toplevel_info_v1` ; les états arrivent ~0,1 s après la demande), celle au premier plan, contenu lisible ou non ; `focus_window` (`zcosmic_toplevel_manager_v1`) ;
      - `read_window` : arbre d'accessibilité lu par D-Bus (jeepney, licence MIT ; appels d'un niveau en parallèle, 0,1 à 0,3 s par fenêtre), fenêtre active du compositeur rapprochée par son titre ; élagage : éléments visibles, interactifs, textes et conteneurs nommés, sans doublons (menus de Writer, étiquettes répétées, élément de liste autour de son lien), liens numérotés dans le texte des paragraphes, icônes et caractères invisibles retirés, bouton sans nom nommé par son contenu ou son conteneur ; ~700 à 1 500 jetons par fenêtre (6 000 caractères au plus, `query` pour une partie) ;
      - Chromium et Electron : leur arbre se construit à la première lecture (relue après 0,6 s) ; les programmes lancés par l'assistant reçoivent `ACCESSIBILITY_ENABLED=1` ;
      - confidentialité : lecture confirmée par défaut (`[permissions] tools`, nouveau réglage global par outil), titres des onglets non affichés remplacés par leur nombre (sauf s'ils correspondent à `query`), mots de passe jamais lus, programmes de `[desktop] never_read` refusés, noms de l'utilisateur et de l'ordinateur masqués (titre du terminal : « utilisateur@ordinateur:~/… ») ;
      - `launch_app` dit quelle fenêtre s'est ouverte (« Fenêtre « Sans nom 1 — LibreOffice Writer » ouverte au premier plan »), attente de 8 s au plus ;
      - prompt système : lire la fenêtre pour une question sur ce qui est affiché, plutôt que chercher sur le web ;
      - onglet « Bureau » : encadré en tête « La vision du bureau fonctionne avec les applications recommandées », avec celles installées et celles à installer (logiciels libres), pour inciter à les installer (idée de l'utilisateur) ;
      - idées de l'utilisateur : **applications recommandées** (`desktop/recommended.py` : Firefox, LibreOffice Writer, Calc, Impress, Thunderbird, Éditeur de texte et Fichiers de GNOME) lancées pour les demandes génériques (« le navigateur », « un tableur », « Excel »…) quand elles sont installées, au lieu de l'application par défaut du système ; onglet « Bureau » de la configuration : lecture des fenêtres, confirmation, programmes jamais lus, application choisie par usage (recommandée, celle du système ou une autre installée) ;
      - essai réel (nemotron lightning, sans recherche web) : « De quoi parle le document ouvert dans Writer ? », « Quelles fenêtres sont ouvertes ? », « Dans Firefox, quelle recherche est affichée ? » justes en 3,5 à 4,7 s ; « Dans Writer, quels sites sont conseillés… » 3 fois sur 3 après la consigne du prompt (avant : réponse de mémoire) ;
      - à savoir : un essai avec la recherche web a ouvert ~9 recherches dans le navigateur de l'utilisateur (le modèle cherchait sur le web au lieu de lire la fenêtre) ;
    - essai du 4 décembre 2026, OnlyOffice et WordCraft (demande de l'utilisateur) :
      - OnlyOffice (Flatpak, Qt + CEF) : inscrit sur le bus d'accessibilité mais sans aucune fenêtre ; son éditeur dessine le document dans un canevas : contenu non lisible ;
      - WordCraft (AppImage, AccessKit) : interface publiée (ruban, boutons et leurs actions, barre d'état « Page 1 sur 6 », « 2366 mots »), mais les paragraphes du document n'ont ni texte ni nom ; notre lecture échoue en plus sur lui (AccessKit n'a pas `GetRoleName`, seulement `GetRole` ; cadre sans titre, non rapproché de la fenêtre du compositeur) ;
      - ✅ corrigé pour AccessKit (choix de l'utilisateur) : rôle lu par `GetRole` et nommé d'après la table de libatspi quand `GetRoleName` manque (une seule tentative par application) ; cadre sans titre rapproché de la fenêtre du compositeur par le nom du programme, s'il n'a qu'une fenêtre ; validé par l'utilisateur sur WordCraft : fenêtre et boutons vus, texte du document toujours absent (paragraphes vides publiés par WordCraft) ;
      - éditeurs de texte (essai de l'utilisateur : aucun ne semblait lisible ; vérifié sur des fichiers de test) :
        - Éditeur de texte COSMIC : absent du bus d'accessibilité (comme les autres applications COSMIC) ;
        - KWrite : lisible, mais tout le document tenait sur une ligne coupée à 300 caractères ;
        - Éditeur de texte de GNOME : le texte est publié (rôle « text box » de GTK 4, modifiable), mais notre élagage ne connaissait pas ce rôle : seule la barre de titre restait ;
        - ✅ corrigé : « text box » reconnu ; un champ multiligne modifiable est écrit ligne par ligne sous l'élément (`| …`, 20 000 caractères au plus, découpé en parties comme une page web), comparé ligne par ligne après une action ; la mini-carte de l'éditeur GNOME (même texte) n'est pas répétée ; un corps sans nom s'appelle « texte du document » pour être désigné par `act` ; vérifié : lecture des deux éditeurs, et `act` « saisir » qui remplace le texte (lignes modifiée et ajoutée signalées) ; KWrite ajouté aux applications recommandées (après celui de GNOME) ; validé par l'utilisateur (Éditeur de texte de GNOME et KWrite) ;
        - ✅ **modification partielle** (demande de l'utilisateur : que tout le fichier ne parte pas au LLM), validée par l'utilisateur (« ça fonctionne ») :
          - `act` : `remplacer` (passage `find` → `text`, supprimé si `text` est vide) et `inserer` (`text` après ou avant `find`, à la fin sans `find`, avant le dernier saut de ligne du fichier) ; le modèle n'envoie que le passage, le résultat ne donne que les lignes changées ; `read_window` avec `query` ne lit que les lignes utiles ;
          - passage unique exigé (sinon : introuvable, ou trouvé N fois → passage plus long) ; variantes typographiques tolérées (apostrophes, guillemets, tirets, espaces insécables) ; espaces autour du passage gardés s'ils sont dans le texte ;
          - par l'accessibilité (`DeleteText`, `InsertText`, longueur en octets UTF-8), résultat vérifié, texte rétabli si l'application a fait autre chose ; sinon au clavier : passage sélectionné (ou curseur placé) puis frappe, mêmes vérifications que la saisie ;
          - confirmation : « remplacer « x » par « y » dans … », « supprimer « x » dans … », « insérer « y » après « x » dans … » ;
          - vérifié sur fichiers de test (Éditeur de texte de GNOME, KWrite) : remplacement avec apostrophes droites recopiées, insertion après, avant et à la fin, suppression, passage introuvable ; le contrôle du nom a refusé d'agir quand un bandeau (« Modifications du brouillon rétablies ») avait décalé les numéros ;
      - VSCodium (essai de l'utilisateur : arborescence et structure vues, pas le contenu du fichier ; vérifié dans une instance séparée, profil temporaire) :
        - lancé avec l'accessibilité, il passe de lui-même en mode « Screen Reader Optimized » : l'éditeur (Monaco) met le texte du fichier dans sa zone de saisie, par pages de 500 lignes autour du curseur (au-delà : déplacer le curseur, Ctrl+Fin ou « aller à la ligne », puis relire) ;
        - notre rendu le perdait : la zone de saisie est sous un « static » de l'onglet, traité comme du texte en ligne, et tout le sous-arbre était aplati dans la ligne au-dessus → un élément en ligne qui contient un champ ou un bouton est parcouru normalement ; texte d'un champ lu jusqu'à 20 000 caractères aussi avec l'état « modifiable » seul (Chromium n'a pas l'interface d'écriture) ; le « static » qui répète le texte du champ n'est pas réécrit ;
        - modifier : pas d'écriture directe (Chromium) → au clavier ; Monaco montre la frappe un peu plus tard (vérification patiente, 1,5 s au plus, et sur le passage et son voisinage puisque la page peut bouger) ; le titre change après une modification (« ● fichier ») → la fenêtre lue est retrouvée par son identifiant chez le compositeur ; placer le curseur est accepté mais ignoré, et une sélection posée sur un saut de ligne place mal le texte → une insertion sélectionne le passage voisin et le retape avec le texte (jamais de curseur seul) ; chaque erreur a été signalée par la vérification, rien n'a été tapé dans une autre fenêtre ;
        - vérifié : fichier de 60 lignes lu en entier (2 parties), fichier de 1 500 lignes lu sur 500 lignes ; remplacement, insertion avant et après, au clavier ;
        - limite : « à la fin » d'un fichier plus long qu'une page de VSCodium serait la fin de la page ;
        - second essai de l'utilisateur (journal, 4 décembre au soir) : toujours pas de texte, l'assistant n'a vu que la structure et une ligne de l'aperçu. Son VSCodium, lancé depuis le bureau, n'était pas passé en mode « lecteur d'écran » (le mode `auto` ne bascule pas toujours, par exemple si l'accessibilité de la session est arrivée après le démarrage). La zone d'édition ne contient alors qu'une phrase : « L'éditeur n'est pas accessible… utilisez Maj+Alt+F4 ». Vérifié dans une instance séparée avec `editor.accessibilitySupport: "off"`, puis Maj+Alt+F4 : le mode s'active, le texte revient, et VSCodium enregistre de lui-même `"on"` dans ses paramètres ;
        - correctif : `read_window` repère cette phrase (« Alt+F4 » dans le nom d'un champ) et prévient le modèle en tête de lecture, même avec `query`. Le modèle active le mode avec press_keys « shift+alt+F4 », en le disant, puis relit ;
      - mis de côté (choix de l'utilisateur) : lire le texte d'un document illisible par tout sélectionner, copier, lire le presse-papiers ; lecture seule, alors que le but est de modifier les documents.
    - ✅ **partie 2, agir**, validée par les essais réels de l'utilisateur (Firefox, Writer, Gmail, Thunderbird, météo par `web_search`) :
      - `act(element, label, action, text, submit)` : cliquer (action par défaut de l'élément : press, click, jump…), saisir (le texte remplace celui du champ, `EditableText`), cocher, décocher, sur un élément de la dernière fenêtre lue ; le nom est vérifié (un numéro périmé ou inventé est refusé avec le vrai nom de l'élément) ;
      - numéros stables d'une lecture à l'autre (par fenêtre) : après une action, les éléments restants gardent leur numéro, les nouveaux prennent les suivants ;
      - observation : la fenêtre est relue 0,5 s après l'action (encore 1,5 s plus tard si rien n'a changé : page qui charge) ; le résultat donne les éléments modifiés, apparus (avec leurs numéros) et disparus, sans les déplacements du focus ; la fenêtre entière si presque tout a changé ; une fenêtre ouverte par l'action (absente avant : un changement de fenêtre fait par l'utilisateur pendant ce temps n'est pas pris pour un résultat) est lue ; une fenêtre fermée est signalée ;
      - `press_keys` (`wtype`, noms français : Entrée, Échap, ctrl+s, Tab…) : la fenêtre nommée est mise au premier plan et vérifiée, sinon rien n'est envoyé ; « saisir puis valider » fait de même avant Entrée (les touches vont à la fenêtre au premier plan : elles ne doivent jamais arriver dans celle où l'utilisateur travaille) ;
      - les deux outils sont à risque (confirmation : « saisir « Jean » dans « Nom » », « cliquer sur « Valider » ») ;
      - Qt n'implémente pas `GetAll` des propriétés d'accessibilité : lecture une par une (les fenêtres Qt n'étaient pas vues) ;
      - retours de l'essai de l'utilisateur (Firefox, Writer : « vraiment pas mal ») et corrections :
        - page Firefox vue en partie seulement → dans un document web, les éléments hors de l'écran sont lus aussi (Firefox et Chromium décrivent toute la page) ; une fenêtre longue est découpée en parties (`read_window(part=2)`) ; un document LibreOffice ne décrit que la partie affichée : faire défiler avec `press_keys` « page suivante » puis relire ;
        - « on ne peut pas aller plus loin » : 15 échanges avec le modèle par commande au lieu de 6 (réglage jusqu'à 40) ;
        - boutons de Writer sans effet (les menus marchaient) : LibreOffice donne des noms d'action vides dans `GetActions` (noms traduits) ; ils sont maintenant demandés un par un (`GetName` : « press »), vérifié sur « Marques de formatage » ;
        - Gmail (rédiger un message) : ce n'était pas Gmail qui refusait mais l'outil :
          - Wavebox (Chromium) : boutons « ne se cliquent pas » (noms d'action vides, même cause que Writer) et champs sans écriture directe (`EditableText` absent) ;
          - Firefox : saisies faites mais « aucun changement » : la fenêtre de rédaction était au-delà de la première partie de la page ; l'écriture directe dans l'objet était acceptée puis ignorée par Gmail ;
          - corrections : comparaison avant/après sur la fenêtre entière (toutes les parties, numérotées dans l'ordre de lecture) ; écriture directe vérifiée exactement, sinon saisie au clavier : fenêtre mise au premier plan et vérifiée, focus donné au champ et vérifié, ancien contenu sélectionné par l'accessibilité (`Text.SetSelection`), puis frappe ; rien n'est tapé si une vérification échoue ;
          - `wtype` : sous COSMIC, ses touches de modification sont ignorées (« ctrl+a » arrive comme « a » : un « a » en trop dans chaque champ du premier essai Gmail, et « ctrl+s » de `press_keys` ne pouvait pas marcher) → touches et frappe passent par le clavier virtuel noyau de la dictée (uinput, disposition de l'utilisateur), `wtype` en secours ;
          - vérifié : brouillon Gmail dans Firefox (nouveau message, destinataire, objet, corps avec accents et €, ~2 à 4 s par champ, jamais envoyé) ; sur la fenêtre de test, ctrl+a, frappe de « Économie à 10 € ? », « ctrl+a Suppr » ;
        - essai de l'utilisateur dans Gmail (Firefox) : « nouveau message » cliqué, mais les 3 champs refusés (« le champ n'a pas pris le focus ») ; non reproduit (ni directement ni par le serveur en sous-processus, comme dans le tray) → attente du focus jusqu'à 1 s, clic sur le champ si la demande de focus ne suffit pas, message précis selon l'étape en échec (fenêtre, focus, clavier) ; à réessayer ;
        - Writer : Ctrl+B par `press_keys` validé ; un champ sans nom prend celui de l'étiquette qui le précède (« Rechercher : » de la boîte Rechercher et remplacer : le modèle visait l'étiquette) ;
        - essais de l'utilisateur concluants : envoi d'un mail avec Gmail dans Firefox et avec Thunderbird, commandes dans Writer (« ça commence vraiment à être un outil intéressant pour interagir avec le bureau ») ;
        - `web_search` ne renvoyait rien (« la météo de demain à Brest » : recherche ouverte, page non lue) → il attend la page de résultats (fenêtre du navigateur dont le titre contient la recherche, puis contenu stable, 8 s au plus) et renvoie son texte (document affiché seulement, sans les autres onglets ni la barre d'outils, sans numéros) ; ancien comportement si la page n'est pas lisible ; validé par l'utilisateur ;
        - météo par `web_search` validée par l'utilisateur ; Firefox et Writer entièrement validés ;
        - mails avec Thunderbird : l'adresse dictée n'était jamais comprise (« olivier.ravart.gmail.com ») → serveur `mail` (idée de l'utilisateur : donner un nom, chercher dans les contacts de Thunderbird) :
          - `find_contact` : carnets d'adresses du profil Thunderbird par défaut (`profiles.ini`, profil hors du dossier personnel accepté ; `abook*.sqlite`, adresses collectées `history.sqlite`, adresses aussi tirées des fiches vCard), lus depuis une copie (Thunderbird les verrouille et garde les derniers changements dans le journal WAL) ; nom approximatif (« Ravart », « olivier point ravart ») ; 5 contacts au plus, jamais tout le carnet ; chez l'utilisateur : 26 contacts avec adresse sur 206, lus en 0,03 s ;
          - `compose_email` : destinataires par nom (contact unique et sûr, sinon question : deux « Ravard » de la famille) ou adresse ; adresse mal transcrite refusée avec la consigne de donner le nom ; message ouvert rempli (`mailto:` passé au lanceur de l'application choisie pour la messagerie : Thunderbird, alors que le `mailto:` du système est Evolution) ; jamais envoyé par l'outil ;
          - l'index des correspondants de Thunderbird (`global-messages-db`) n'est plus tenu depuis 2023 chez l'utilisateur : non utilisé ;
          - essai de l'utilisateur : contact trouvé (Natacha, ajoutée au carnet), message ouvert et envoyé, mais l'adresse s'affichait « ///adresse » : `gio launch` transforme l'URI en fichier (`mailto:///…`) → l'application est lancée par la commande de son lanceur (`Exec`, `%u` remplacé ; renvoi de fichiers Flatpak `@@u` retiré) ; le premier envoi est parti vers une adresse invalide, le second (adresse corrigée par le modèle) est arrivé ; correction validée par l'utilisateur (plus de « /// ») ;
      - essai réel sur une fenêtre de test Qt : saisie, case, clic, boîte de dialogue ouverte puis fermée par Entrée, chacune en ~0,8 s ; avec le modèle gratuit, « écris Jean dans le champ Nom, coche Accepter les conditions puis clique sur Valider » : lecture, 3 actions, message constaté (16 s, une confirmation pour la session).
  - Déjà relevé :
    - ✅ `search_files` ne trouvait pas les dossiers (corrigé en 3.6) ;
    - ✅ « Lance LibreOffice » : le modèle choisissait Writer lui-même au lieu de demander (corrigé avec le suivi de la conversation).
- ⬜ **À vérifier et à ajouter en fin de projet** (l'utilisateur a d'autres idées à y joindre) :
  - à vérifier : Calc et Impress, applications recommandées jamais essayées (la grille d'un tableur risque de poser problème) ;
  - limites connues : applications COSMIC (Fichiers, Éditeur, Terminal) absentes du bus d'accessibilité ; OnlyOffice illisible ; WordCraft (AccessKit) lu pour ses boutons seulement, pas le texte du document ; VSCodium lu par pages de 500 lignes autour du curseur (« à la fin » = fin de la page) ; un programme Chromium ou Electron lancé hors de l'assistant peut demander une relance, et VSCodium son mode « lecteur d'écran » (Maj+Alt+F4) ;
  - idées mises de côté : boucle de retour pour le suivi de la conversation (à préciser avec l'utilisateur) ; lire un document illisible par tout sélectionner, copier, lire le presse-papiers (lecture seule, alors que le but est de modifier) ;
  - revue des commandes (3.7) : les retours d'usage s'ajoutent ici comme corrections, comme pour la dictée à l'étape 2.

## Étape 4 — Mode mains libres ⬜

- ⬜ Préfixe pour les commandes prononcées au milieu d'une dictée (idée « slash ») : choisir un mot que Whisper transcrit toujours pareil et qu'on ne dicte jamais, à tester sur le corpus
- ⬜ Mot d'activation (« Jarvis ») et mots-clés (« allez go ! », « laisse tomber », « mets-toi en veille », « oui, vas-y »)
- ⬜ Validation vocale des actions
- ✅ Retour vocal (synthèse de qualité) — comparatif du 4 décembre 2026 (licence d'usage commercial, français, à côté de Whisper sur 8 Go) :
  - **Pocket TTS** (Kyutai, 100 M paramètres ; code MIT, poids CC BY 4.0, voix « estelle » CC0) : processeur seul (pas de mémoire GPU), premier son en ~50 ms, 8 fois plus rapide que le temps réel, chargement 0,7 s ; lit mal les chiffres (« 18 h 30 » → « APSF ») : écrits en toutes lettres, retranscription Whisper exacte ; mots anglais approximatifs (« Writer » → « waiter ») ; clonage de voix réservé (accès restreint Hugging Face), catalogue de voix intégré utilisable ; dépend de PyTorch (version processeur) ;
  - Qwen3-TTS 0.6B (Apache 2.0) : lit bien les nombres, mais 1,8 fois plus lent que le temps réel sur la RTX 5060 (7 à 13 s par phrase) et voix non natives ;
  - écartés : Kyutai TTS 1.6B (5 Go de mémoire GPU), XTTS-v2 et Fish Speech (non commerciaux), Piper (moteur GPL, qualité moindre), Chatterbox (filigrane imposé, 4 à 6 Go).
  - ✅ **implémenté et validé par un essai réel**, Pocket TTS avec la voix « estelle » (choix de l'utilisateur : naturelle, sans accent ; les autres voix du catalogue ont un accent anglais) :
    - `tts/` : moteur Pocket TTS (option d'installation `tts`, PyTorch version processeur), lecteur sur son propre fil (son diffusé dès les premiers mots, 0,1 s de silence avant pour la sortie audio qui se réveille) ;
    - mise en forme pour la voix (`tts/fr.py`, écrite à la main : num2words est sous LGPL) : nombres, décimales, heures, dates, mois abrégés, unités (Go, %, °C, km/h…), ordinaux, adresses IP et versions, chemins (« rapport point pdf, dans Documents »), extensions et sigles épelés, liens réduits au domaine ; vérifié par retranscription Whisper de réponses types ;
    - seule la réponse du modèle est lue (sans Markdown), « Désolé, la commande n'a pas abouti. » en cas d'échec ;
    - interruption à tout appui sur une touche de dictée ou de commande, à une nouvelle réponse et en pause ; la mémoire tampon du micro est vidée quand une réponse vient d'être jouée (sinon la capture commencerait par la voix de l'assistant) ;
    - configuration : « Lire les réponses à voix haute » et choix de la voix (onglet Commandes vocales), entrée « Réponses à voix haute » dans le menu de l'icône (sans redémarrage) ; `aivc say "texte"` pour essayer ;
    - mesuré : chargement 2,2 s (préchauffage compris), premier son en 55 à 65 ms, ~1 Go de mémoire vive ;
    - corrigé en passant : `libnvblas` n'est plus préchargée avec les bibliothèques NVIDIA de Whisper (elle détournait le calcul matriciel de PyTorch : la voix échouait au lancement de `aivc tray`).
  - ✅ **Signaler que l'assistant réfléchit** (idée de l'utilisateur : le changement de couleur de l'icône ne suffit pas, un utilisateur non averti ne sait pas que la demande est en cours), validé par l'utilisateur (« ajoutent au confort d'utilisation ») :
    - notification « Je réfléchis… » avec la demande transcrite, dès qu'elle est comprise (envoyée directement par D-Bus, `ui/notify.py` : les messages de Qt ne peuvent pas être retirés), retirée à l'arrivée de la réponse ; message de l'icône en secours sans démon de notifications ; un message juste sous l'icône n'est pas possible sous Wayland (une application ne place pas ses fenêtres ; il faudrait le protocole layer-shell) ;
    - points de l'icône animés pendant la réflexion et le chargement ;
    - phrase d'attente dite si la réponse tarde (`[tts] filler_delay_s`, 3 s par défaut, 0 : jamais ; « Phrase d'attente après » dans l'onglet Commandes vocales) : courte, tirée au hasard, jamais deux fois la même de suite ; la réponse attend la fin de la phrase au lieu de la couper ; rien pendant une confirmation, quand l'utilisateur reparle ou si une réponse est déjà lue.
- ⬜ Capture d'écran envoyée au LLM
- ⬜ Dictée en flux (texte tapé pendant qu'on parle), utile dans un éditeur : impossible avec une touche maintenue (Ctrl enfoncé transformerait la saisie en raccourcis), naturel en mains libres. Retranscription glissante sur GPU, en ne tapant que les mots stables d'une passe à l'autre et en retenant les derniers mots pour le post-traitement (« point de départ », « efface la phrase »…) ; moteur local seulement (coût et quotas en cloud).

## Étape 5 — Portage Windows ⬜

- ⬜ Adaptateurs de plateforme : raccourci, saisie, capture d'écran
- ⬜ Outils système Windows et distribution (.exe)

## Décisions transverses

- **Licence** : encore à choisir, mais toutes les options restent ouvertes, y compris une future licence payante. Règle absolue : aucune dépendance, aucun modèle ni aucune voix à usage non commercial.
- Pas de contribution externe sans accord de contribution (CLA).

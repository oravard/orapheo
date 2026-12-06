# AIVoiceControl — Spécifications

> Document de travail. Les points marqués **[à valider]** sont des propositions issues de la discussion, pas encore des décisions définitives.

## 1. Concept

Un assistant pour l'ordinateur capable d'écouter et de comprendre la voix de l'utilisateur, pour :

1. **Dicter du texte** (voice to text) : le texte est saisi comme si l'utilisateur le tapait au clavier, directement dans l'application active (mail, traitement de texte…). La ponctuation doit pouvoir être dictée.
2. **Donner des consignes d'actions courantes** : chercher, ouvrir un fichier, rechercher dans les dossiers selon des critères, ouvrir un projet donné avec VS Code, etc.
3. **Donner des consignes d'actions système** : surveiller les accès réseau, notifier en cas de coupure d'un service, nettoyer le disque, etc.

Les actions sont classées selon leur niveau de risque, et **les actions autorisées sont configurables pour chaque modèle de LLM** : on peut faire pleinement confiance à un modèle éprouvé et restreindre un modèle en cours d'évaluation (voir §6.2).

L'assistant peut **rendre compte vocalement** de ce qu'il a fait, et utiliser une **capture de l'écran** pour guider l'utilisateur.

## 2. Positionnement par rapport à l'existant

Un état des lieux (décembre 2026) montre que :

- **La dictée seule est déjà bien couverte** en libre sous Linux : Voxtype, Vocalinux, TuxTalk, voiceio, Handy, nerd-dictation, Speech Note…
- **L'assistant vocal à actions** est encore jeune et éclaté : whisrs, VoxInput, fursman/Assistant, DesktopAI…
- **Aucun projet ne réunit** : dictée + actions, autorisations par modèle avec validation, choix du moteur depuis une interface, qualité en français, outils système, retour vocal.

Retours des premiers tests :

| Outil | Constat |
|---|---|
| whisrs | Transcription française de bonne qualité. Mais : configuration lourde et peu compréhensible, ponctuation dictée non reconnue, insertion de « . » lors des silences. |
| Voxtype | Se lance mais ne capte pas le son (probablement un problème de sélection de la source audio, non résolu). |

Ces défauts définissent des axes sur lesquels le projet doit faire mieux : **configuration simple via l'interface**, **ponctuation dictée**, **robustesse face aux silences**. S'y ajoute un défaut fréquent des assistants vocaux : **l'écoute s'arrête sur un simple blanc** (pendant qu'on réfléchit à sa phrase) et l'action part trop tôt.

## 3. Principes directeurs

- **Démarche hybride** : réutiliser des **bibliothèques** existantes et éprouvées (transcription, détection de voix et de mots-clés, synthèse vocale, capture audio), et **non des applications complètes** (whisrs, Voxtype), dont on hériterait la configuration et les limites. L'effort porte sur ce qui manque : post-traitement de la dictée, couche agent, autorisations, interface.
- **L'utilisateur contrôle l'écoute** : il décide quand l'écoute commence **et quand elle se termine**. Un blanc seul ne met jamais fin à une capture. Rien n'est transmis (à un LLM, a fortiori sur le net) avant la fin de la demande : relâcher le raccourci ou, en mains libres, une phrase reconnue comme finie (§4.4), encore rattrapable si l'on reprend aussitôt la parole.
- **Deux destinations, choisies sans LLM** :
  - **dictée** : la voix est transcrite et saisie dans l'application active, **sans passer par le LLM** (rapide, prévisible, utilisable hors ligne) ;
  - **commande** : la voix est transcrite puis interprétée par le LLM qui appelle des outils.

  La destination est choisie par le raccourci utilisé ou par le mot-clé prononcé après le mot d'activation (voir §4).
- **La sécurité est assurée par l'application, jamais par le LLM** : autorisations, validations et journal sont gérés par le client.
- **Gratuité** : toutes les solutions proposées doivent être utilisables gratuitement (OpenRouter accepté pour ses modèles gratuits).
- **Configurable** : moteurs, modèles, langue, mots-clés et autorisations se règlent dans l'interface, avec des choix clairs plutôt que l'édition d'un fichier.
- **Libre et multiplateforme** : projet open source, **Linux en priorité**, Windows ensuite.

## 4. Activation et écoute

### 4.1 Deux modes de déclenchement (cumulables)

| Mode | Début | Fin | Usage |
|---|---|---|---|
| **Raccourci clavier** (push-to-talk, par défaut) | Appui maintenu | Relâchement | Devant l'écran. Un raccourci pour la dictée (Ctrl droite), un pour les commandes (Maj droite). |
| **Mot d'activation** (wake word) | Le prénom de l'assistant, choisi dans la configuration | Phrase reconnue comme finie, ou fin naturelle (« s'il te plaît »…) (§4.4) | À distance de l'écran, mains occupées. |

### 4.2 États d'écoute

| État | Micro | Ce qui tourne | Indicateur |
|---|---|---|---|
| **Désactivé** | Fermé | Rien (seul le raccourci clavier reste actif) | Icône grise |
| **Veille** | Ouvert | Uniquement la détection locale du prénom : le son est comparé à la voix de l'utilisateur disant le prénom (une fois enregistrée), et seuls les quelques secondes autour d'une ressemblance sont transcrites pour confirmer ; sans enregistrement, le début des phrases entendues est transcrit pour y chercher le prénom. Tout est aussitôt oublié ; rien n'est conservé ni envoyé | Icône neutre |
| **Écoute active** | Ouvert | Capture et transcription | Icône colorée + son au début et à la fin |

**Reconnaissance du prénom dans la voix de l'utilisateur** (idée de l'utilisateur, décidée le 6 décembre 2026, essai 4.4 dans spikes/REPORT.md) : au réglage (onglet « Écoute », « Enregistrer ma voix »), l'utilisateur dit le prénom cinq fois près du micro, à sa place habituelle et de loin, puis lit une phrase sans le prénom. Chaque prise devient un modèle (représentation du son par l'encodeur de Whisper base, licence MIT, calculée sur le processeur). En veille, le son est comparé en continu à ces modèles ; une ressemblance donne l'alerte, et Whisper confirme que le prénom **commence une phrase** (premier mot, ou après une fin de phrase), ce qui écarte la personne réelle dont on parle (« Tu as vu Jason ce matin ? »). Le prénom est ainsi reconnu au milieu d'une phrase sans pause avant lui, et de loin ; le réveil ne marche bien qu'avec la voix enregistrée (accepté : chaque utilisateur enregistre la sienne à l'installation). Les prises restent sur la machine.

Le passage entre états se fait par la barre système, le raccourci clavier ou la voix, avec une exception : **« [Prénom], arrête d'écouter » ferme le micro** (état Désactivé, pour un appel ou une réunion), et l'on ne peut alors le rouvrir que par le raccourci clavier ou l'icône, jamais à la voix.

**Le raccourci clavier l'emporte toujours** (décidé le 5 décembre 2026) : geste volontaire et sans ambiguïté, il interrompt la veille, la fenêtre de suite et la lecture d'une réponse.

**Retour en veille automatique** : après chaque commande, l'assistant repasse de lui-même en veille. Une **fenêtre de suite** de quelques secondes (5 à 8, réglable) après la réponse permet d'enchaîner sans redire le prénom (« Jason, ouvre le navigateur » → « C'est fait » → « et va sur le site de la météo ») ; sans nouvelle demande, retour en veille.

### 4.3 Dictionnaire de mots-clés vocaux

Les mots-clés sont regroupés dans un **dictionnaire extensible**, défini par langue et modifiable dans l'interface. La liste ci-dessous est un point de départ ; elle sera complétée au fil de l'usage (commandes d'écoute, d'édition de la dictée, de bascule de mode…).

| Mot-clé | Effet |
|---|---|
| « [Prénom] » | Passe en écoute active |
| « [Prénom], dictée… » | Le texte capté sera saisi dans l'application active |
| « [Prénom], [autre chose]… » (ex. « peux-tu… ») | Le texte capté sera envoyé au LLM comme commande |
| « S'il te plaît », « merci », « vas-y » (en fin de demande) | Fin naturelle, facultative : la demande part aussitôt, sans attendre de silence |
| « Laisse tomber » (aussi « annule », « oublie », « stop », « arrête ») | Arrêt universel : jette la capture en cours (seule, ou en fin de demande : « …ouvre le navigateur, non, laisse tomber »), abandonne la demande en attente de réponse (aucun autre outil appelé ; ce qui est fait n'est pas défait) et coupe la lecture de la réponse ; l'assistant répond « D'accord. ». « Oublie » sans rien en cours garde son sens : nouvelle conversation. Pendant une dictée, précédé du prénom (« Jason, laisse tomber »), l'expression pouvant figurer dans un texte. Pendant la lecture d'une réponse, l'assistant n'écoute pas (sa propre voix) : la lecture se coupe par une touche ; l'arrêt à la voix demandera un essai (écoute par-dessus sa voix) |
| « [Prénom], arrête d'écouter » | Ferme le micro (état Désactivé) ; réouverture par le raccourci clavier ou l'icône seulement. Remplace « mets-toi en veille », jugé ambigu : le retour en veille est automatique |
| « Oui », « vas-y », « d'accord », « confirme » / « non », « laisse tomber », « annule » | Valide ou refuse une action en attente de confirmation (§6.2) |

Les commandes d'édition de la dictée (§5.3) font partie du même dictionnaire.

### 4.4 Règles

- **Le blanc seul n'arrête jamais la capture** en mode mot d'activation : il faut aussi que **la phrase soit finie**. On réfléchit en parlant, et la plupart des envois trop tôt correspondent à des phrases inachevées. Un mot de fin obligatoire (l'idée de départ, « allez go ! ») a été écarté : trop pesant à chaque commande. La fin d'une commande est jugée en plusieurs étages :
  1. **l'intonation** : un petit modèle local juge, à partir du son, si la personne a fini de parler (voix qui retombe) ou hésite (voix suspendue) : Smart Turn v3 (Pipecat, licence BSD-2, français pris en charge, ~40 ms sur le processeur) ; écarté : le modèle de LiveKit (licence restrictive) ;
  2. **le texte** : une transcription qui se termine par « … », « euh », « et », « de », « pour », « que »… n'est pas finie, quel que soit le silence ;
  3. **une durée de silence adaptée** : 1 seconde si l'intonation et le texte jugent la phrase finie, 2,5 secondes si l'un des deux doute, 5 secondes si les deux (réglables) ;
  4. **les fins naturelles** (§4.3) : « s'il te plaît », « merci », « vas-y » en fin de demande l'envoient aussitôt ; elles ne sont jamais obligatoires ;
  5. **un filet de sécurité, le rattrapage** (décidé le 6 décembre 2026, à la place du petit son avant l'envoi qui aurait retardé chaque demande) : la demande part sans attendre ; si l'on reprend la parole dans la seconde, elle est retirée tant qu'elle n'a eu aucun effet (aucun outil appelé, aucune réponse donnée ; le modèle met au moins une seconde à répondre), et la suite lui est ajoutée (« …ouvre le dossier Images. Non, Vidéos »). Trop tard, ce qui suit devient une nouvelle demande, sans redire le prénom.
- **Fin d'une dictée en mains libres** : un blanc n'y a pas de conséquence irréversible ; le texte peut être saisi au fil de la parole (§13). La dictée se termine par « [Prénom], c'est fini » ou par une commande préfixée du prénom.
- **Annulation** : « laisse tomber » met fin à tout moment à la capture, à la demande en cours et à la lecture de la réponse.
- **Délai de sécurité** : si l'on s'éloigne en laissant l'assistant en écoute (aucune fin de demande au bout de **5 minutes**, configurable), la capture est **jetée sans être traitée** et l'assistant repasse en veille.
- **Détection en local uniquement** : le mot d'activation et les mots-clés sont détectés sur la machine, sans aucun envoi réseau.
- **Pas d'auto-déclenchement** : la détection est suspendue pendant que l'assistant parle (retour vocal).
- **Le prénom sert aussi de préfixe** pour les commandes prononcées au milieu d'une dictée (« …et voilà. [Prénom], efface la phrase. »).
- **Détection sans entraînement** (décision du 5 décembre 2026) : le détecteur de parole repère qu'on parle, puis la reconnaissance vocale locale (Whisper) vérifie que la phrase commence par le prénom ; un court réglage (prononcer le prénom quelques fois) relève ses transcriptions et prévient s'il est mal reconnu. Écartés : openWakeWord (entraînement à partir de voix de synthèse, modèles déjà entraînés non commerciaux) et Porcupine (propriétaire).

## 5. Dictée (voice to text)

### 5.1 Moteurs de transcription

L'utilisateur choisit le moteur dans l'interface :

| Type | Exemples | Remarques |
|---|---|---|
| Local | `faster-whisper`, `whisper.cpp`, Parakeet TDT v3 | Hors ligne, confidentiel ; modèle téléchargé au premier lancement |
| API cloud | Groq, OpenRouter, toute API compatible OpenAI | Rapide, sans GPU ; nécessite une clé et une connexion |

### 5.2 Langue

- **La langue est choisie dans l'interface de configuration** (français par défaut) ; **pas de détection automatique**, source d'erreurs.
- Les éléments dépendant de la langue (règles de ponctuation dictée, mots-clés, voix du retour vocal) sont regroupés dans des **fichiers par langue**, pour faciliter l'ajout d'autres langues.
- Pour le français :
  - **exclure les modèles anglais uniquement** : modèles `*.en`, distil-whisper ;
  - modèles recommandés : Whisper `small` (correct), `large-v3-turbo` (très bon), Parakeet TDT v3 (multilingue).

### 5.3 Post-traitement

- **Détection de voix (VAD)**, par exemple Silero VAD : supprime les silences avant transcription, ce qui évite les « . » parasites et les hallucinations.
- **Filtrage des hallucinations connues** de Whisper (en français, typiquement « Sous-titres réalisés par la communauté d'Amara.org », « Merci. », « Merci d'avoir regardé »).
- **Commandes d'édition** pendant la dictée, issues du dictionnaire de mots-clés (§4.3) : par exemple « efface le dernier mot », « efface la phrase », « annule ». La liste sera enrichie au fil de l'usage.
- **Deux modes de ponctuation** :
  - *dictée* (**par défaut**) : on retire la ponctuation automatique et on applique des règles de remplacement : « virgule » → `,`, « point » → `.`, « point à la ligne » → `.\n`, « à la ligne » → `\n`, « point d'interrogation » → `?`, « ouvrez / fermez les guillemets » → `« »`, etc. Les règles doivent gérer l'ambiguïté (« le point » comme mot ou comme commande) et la typographie française (espaces insécables avant `; : ! ?`) ;
  - *automatique* : on garde la ponctuation produite par Whisper à partir de l'intonation.

  Le mode par défaut se règle dans l'interface ; une **commande vocale** permet de basculer de l'un à l'autre.

### 5.4 Saisie du texte dans l'application active

| Plateforme | Mécanismes | Remarques |
|---|---|---|
| Linux (Wayland et X11) | **Clavier virtuel uinput** (par défaut), wtype en secours | uinput demande les droits sur `/dev/uinput` (groupe `input`) et la disposition du clavier, détectée automatiquement. wtype ne fonctionne pas sous KWin et pose problème avec Electron |
| Windows | API `SendInput` | |
| Secours | Presse-papiers + simulation de Ctrl+V | Quand aucun mécanisme direct n'est disponible |

L'application **détecte les mécanismes disponibles** et guide l'utilisateur s'il manque une dépendance ou une permission.

## 6. Commandes et actions

### 6.1 Architecture : outils exposés via MCP

Les actions sont implémentées comme des **serveurs MCP** (Model Context Protocol). L'application joue le rôle de client MCP : elle récupère la liste des outils et la transmet au LLM au format standard d'appel de fonctions.

Avantages :
- réutilisation de serveurs MCP existants (système de fichiers, recherche…) ;
- indépendance entre les outils et le LLM choisi ;
- outils réutilisables par d'autres clients MCP.

Pour le LLM, un outil MCP n'est qu'un outil ordinaire : un petit modèle le gère aussi bien qu'une liste d'outils classique. La difficulté pour un petit modèle tient au **nombre d'outils** et à la **qualité de leurs descriptions**, d'où les règles suivantes :
- **une dizaine d'outils au maximum** par requête ; au-delà, une première étape choisit une catégorie (fichiers, applications, système…) et seuls les outils de cette catégorie sont exposés ;
- descriptions courtes et précises, paramètres typés (schéma JSON).

### 6.2 Autorisations par modèle

Chaque outil a un **niveau de risque par défaut** (`safe` ou `risky`). Pour **chaque modèle**, l'utilisateur définit un **profil d'autorisations**, modifiable à tout moment dans l'interface :

| Niveau | Effet |
|---|---|
| **Interdit** | L'outil n'est pas proposé au modèle |
| **Avec confirmation** | L'utilisateur doit valider chaque appel (ou pour la session) |
| **Autorisé** | L'outil s'exécute sans demander |

Les autorisations se règlent **par catégorie d'actions** ou **par outil**, l'outil primant sur la catégorie.

Exemple : confiance progressive envers un modèle en cours d'évaluation.

| Outil | Fable 5 | gpt-oss:20b (début des tests) | gpt-oss:20b (après validation) |
|---|---|---|---|
| Rechercher des fichiers | Autorisé | Autorisé | Autorisé |
| Supprimer des fichiers | Autorisé | Interdit | Avec confirmation |
| Rédiger un mail | Autorisé | Autorisé | Autorisé |
| Envoyer un mail | Avec confirmation | Interdit | Avec confirmation |

Règles :
- **Un modèle sans profil** reçoit le profil le plus restrictif (outils `risky` interdits).
- La **validation est faite par le client, au moment de l'appel de l'outil, jamais par le LLM** : même si le modèle se trompe, aucune action non autorisée n'est exécutée.
- L'autorisation « pour la session » reste possible en plus du profil.
- **Validation à distance** : en mode mains libres, une action *avec confirmation* est annoncée vocalement (« Mettre à la corbeille rapport.pdf demande une autorisation. Je peux continuer ? » ; un raccourci connu est dit par ce qu'il fait : « Fermer « COSMIC Files » » plutôt que « appuyer sur alt+F4 ») ; la fenêtre de confirmation s'ouvre aussi et la première réponse l'emporte, voix ou clic :
  - l'écoute de la réponse, sans prénom, commence après la fin de la question lue (la voix de l'assistant ne peut pas se valider elle-même) ;
  - réponses courtes et sans ambiguïté : « oui », « vas-y », « d'accord », « confirme » valident ; « non », « laisse tomber », « annule » refusent ; une réponse mêlée (« oui… attends, non ») vaut un refus ou une seconde question, jamais un oui ;
  - seule une parole réellement détectée compte : Whisper invente souvent « Merci. » ou « Oui. » sur du silence ou du bruit ;
  - au clavier aussi : la touche des commandes et « oui » ou « non » répondent à la question en attente ;
  - une réponse incomprise fait reposer la question une fois, puis vaut un refus ; un « oui » dont la reconnaissance n'est pas sûre (bruit pris pour une parole) n'est jamais un oui ;
  - sans réponse vocale au bout de 15 secondes, l'assistant dit qu'il ne fait rien ; la fenêtre reste ouverte pour un clic (jusqu'au délai habituel) ;
  - **« Autoriser pour la session » se fait au clic seulement** : un « oui » mal compris ne doit pas ouvrir une autorisation durable.
- **Limite à garder en tête** : la confiance dans un modèle ne protège pas de l'**injection d'instructions** (une page web, un fichier ou un mail lu par l'assistant peut contenir des consignes malveillantes). Il est recommandé de garder les actions irréversibles (envoi de mail, suppression définitive) sur *avec confirmation*, même pour un modèle de confiance.

### 6.3 Journal des actions

- **Chaque appel d'outil est journalisé** : date, modèle utilisé, demande d'origine (texte transcrit), outil et paramètres, décision d'autorisation (automatique, confirmée, refusée), résultat.
- Le journal est **consultable dans l'interface**. C'est le seul moyen fiable de savoir ce que le LLM a réellement fait, et c'est la base pour décider d'étendre ou non les autorisations d'un modèle.

### 6.4 Retour vocal

- Quand une commande est terminée, l'assistant l'annonce et **résume vocalement les actions réalisées** (« C'est fait. J'ai trouvé 3 fichiers et ouvert le projet dans VS Code. »). C'est particulièrement utile lorsque l'utilisateur n'est pas devant son écran.
- **Le résumé est construit à partir du journal**, et non à partir de ce que le LLM affirme avoir fait : le LLM peut reformuler, mais pas inventer.
- Les demandes de confirmation et les erreurs peuvent aussi être annoncées vocalement.
- Retour vocal activable ou non dans l'interface (par exemple : seulement en mode mot d'activation).
- **La qualité de l'expression vocale est un critère critique** : naturel de la voix, intonation, prononciation correcte du français (nombres, noms de fichiers, sigles). Le moteur sera choisi sur **tests d'écoute comparatifs**, et la voix sera configurable.
- Candidats pour une synthèse vocale **locale** : **Piper** (bonnes voix françaises, rapide, hors ligne), Kokoro ; espeak-ng seulement en dernier recours (voix robotique). Une synthèse cloud gratuite pourra être envisagée si la qualité locale est insuffisante.
- Le texte envoyé à la synthèse vocale est **préparé pour l'oral** : phrases courtes, chemins de fichiers et sigles reformulés plutôt que lus tels quels.

### 6.5 Capture d'écran

- Lors d'une commande, l'assistant peut joindre une **capture de l'écran** au LLM, pour qu'il comprenne le contexte et guide l'utilisateur (« que dois-je faire dans cette fenêtre ? »).
- La capture est un **outil MCP soumis aux autorisations par modèle** : envoyer son écran à un LLM dans le cloud touche à la vie privée.
- Déclenchement : à la demande explicite de l'utilisateur (« [Prénom], regarde mon écran… ») ou **à l'initiative du LLM si son profil l'autorise**.
- Portée : **écran entier ou fenêtre active**.
- Nécessite un **modèle capable de lire les images** : cette capacité est indiquée dans la configuration de chaque modèle.
- Mécanismes : portail XDG Screenshot sous Wayland (GNOME peut demander une autorisation), `grim` pour les compositeurs wlroots, `mss` sous X11 et Windows.

### 6.6 LLM

| Type | Exemples |
|---|---|
| Local | Ollama avec un modèle de 4 à 20 milliards de paramètres supportant l'appel d'outils (Qwen3, gpt-oss:20b ou équivalent récent) |
| Cloud gratuit | Modèles gratuits d'OpenRouter (attention aux limites de débit et à une offre qui change souvent) |

**Choix par défaut (décidé) : OpenRouter**, modèle gratuit choisi par un comparatif sur des commandes françaises. Les modèles cloud d'Ollama ne sont plus gratuits, et un modèle local ne tient pas avec Whisper dans un GPU de 8 Go. Le client utilise l'API de type OpenAI : Ollama local reste utilisable pour qui a la mémoire nécessaire.

### 6.7 Liste des outils (première version)

Liste suffisante pour commencer ; elle sera enrichie au fil de l'usage et des besoins.

| Catégorie | Outil | Risque par défaut |
|---|---|---|
| Fichiers | Rechercher des fichiers (nom, type, date, taille, contenu) | safe |
| Fichiers | Ouvrir un fichier ou un dossier avec l'application par défaut | safe |
| Fichiers | Déplacer / renommer | risky |
| Fichiers | Supprimer (vers la corbeille de préférence) | risky |
| Applications | Lancer une application | safe |
| Applications | Ouvrir un projet dans VS Code | safe |
| Web | Lancer une recherche web dans le navigateur | safe |
| Écran | Capturer l'écran et l'envoyer au LLM | risky (vie privée) |
| Système | État des services, notification en cas de coupure | safe |
| Système | Surveiller les connexions réseau | safe |
| Système | Analyser l'occupation du disque | safe |
| Système | Nettoyer le disque (caches, fichiers temporaires) | risky |
| Communication | Rédiger un mail (brouillon) | safe |
| Communication | Envoyer un mail | risky |

## 7. Interface

- **Icône dans la barre système** (system tray), dont l'aspect reflète l'état d'écoute (§4.2), avec un menu : changer d'état, ouvrir la configuration, consulter le journal, quitter.
- **Fenêtre de configuration** : moteurs et modèles, langue, raccourcis, mots-clés, mode de ponctuation, retour vocal, profils d'autorisations par modèle.
- **Fenêtre du journal** des actions.
- **Fenêtre de confirmation** pour les actions à valider.

## 8. Architecture logicielle

**Un seul outil**, avec un cœur commun et des adaptateurs par plateforme (plutôt que deux outils séparés, ce qui doublerait la maintenance) :

```
core/                  commun à toutes les plateformes
  audio/               capture audio (sounddevice / PortAudio)
  listening/           états d'écoute, détection du mot d'activation et des mots-clés
  stt/                 moteurs de transcription (local, cloud)
  dictation/           post-traitement : VAD, filtrage, ponctuation
  agent/               client MCP, LLM, autorisations par modèle, validation, journal
  tts/                 retour vocal (Piper…)
  i18n/                fichiers par langue : ponctuation, mots-clés, voix
  ui/                  barre système, configuration, journal, confirmations
platform/              adaptateurs : une interface, une implémentation par OS
  hotkey               Linux : evdev ou portail XDG GlobalShortcuts │ Windows : RegisterHotKey
  text_input           Linux : uinput (+ disposition XKB) / wtype   │ Windows : SendInput
  screenshot           Linux : portail XDG Screenshot / grim / mss  │ Windows : mss
mcp_servers/
  files, apps, web     communs
  screen               capture d'écran (s'appuie sur platform/screenshot)
  system_linux         systemd, journalctl, NetworkManager…
  system_windows       services Windows, observateur d'événements…
```

Les interfaces `HotkeyBackend`, `TextInjector` et `ScreenCapturer` sont définies dès le départ ; seules les implémentations Linux sont réalisées dans un premier temps. Le cœur ne doit pas dépendre de spécificités Linux (chemins en dur, D-Bus…).

## 9. Langage et technologies

**Python + PySide6 (Qt)** (décidé).
- Bibliothèques natives : transcription (`faster-whisper`, liaisons `whisper.cpp`), Silero VAD, détection de mots-clés (openWakeWord, Vosk), synthèse vocale (Piper).
- SDK MCP officiel en Python.
- Qt offre une interface de bonne qualité, multiplateforme, avec gestion de la barre système.

## 10. Distribution

- **Linux** : Flatpak ou AppImage ; `pipx install` pour les développeurs.
- **Windows** : `.exe` produit avec PyInstaller ou Nuitka.
- **Modèles non inclus** dans le paquet (500 Mo à 3 Go) : téléchargés au premier lancement, après choix de l'utilisateur dans l'interface.
- **Assistant de premier lancement** : choix du micro avec test, choix de la langue, du moteur et du modèle, vérification des dépendances système (droits sur `/dev/uinput` et `/dev/input`, disposition du clavier) avec instructions si nécessaire.

## 11. Déroulé

1. **Affinage des spécifications** : fonctionnalités, liste des outils, choix du langage. Ce fichier reflète les choix au fur et à mesure.
2. **Première version « voice to text »** (push-to-talk) : valider la qualité en français, la saisie sous Wayland, la ponctuation dictée et la robustesse face aux silences.
3. **Intégration du LLM et des outils** : client MCP, premiers serveurs d'outils, autorisations par modèle, journal.
4. **Mode mains libres** : mot d'activation, dictionnaire de mots-clés, validation vocale, retour vocal, capture d'écran.
5. **Portage Windows** : implémentation des adaptateurs de plateforme et des outils système Windows.

## 12. Questions ouvertes

- **Dictionnaire de mots-clés** : à compléter (autres commandes d'écoute, d'édition, de bascule de mode…).
- **Mots-clés définitifs** : prénom par défaut « Jason » (choix secondaires : « Poséidon », « Orphéus »), à valider par un essai. Fins naturelles : la liste (« s'il te plaît », « merci », « vas-y ») est à confirmer à l'usage ; « merci » sera retiré si Whisper l'invente sur des silences.
- **Licence** : libre et open source, sans exclure une distribution commerciale ultérieure (double licence, version payante…). En conséquence : éviter les dépendances à usage non commercial (modèles pré-entraînés d'openWakeWord, certaines voix Piper) ou sous licence copyleft chargées dans le processus (Piper récent, GPL-3.0) ; prévoir un accord de contribution (CLA) si des contributions externes sont acceptées.

## 13. Choix laissés à l'implémentation

- **Dictée en mode mains libres** : texte saisi d'un bloc à la fin (« [Prénom], c'est fini ») ou au fil de la parole ; on retiendra le plus efficace après essais.
- **Dictée en flux** : retranscription glissante en local (piste : whisper_streaming, MIT), seuls les mots stables d'une passe à l'autre sont tapés. Quand le prénom apparaît, la saisie est suspendue jusqu'à savoir si une commande suit (exécutée, rien n'est tapé) ou non (c'est un vrai prénom dans le texte, il est tapé). Aussi au clavier, devant l'écran : un mode « appui pour commencer, appui pour finir » sur la touche de dictée (par exemple double appui sur Ctrl droite pour démarrer, appui simple pour arrêter) ; la touche maintenue reste la dictée d'un bloc.

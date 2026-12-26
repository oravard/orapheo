# Orapheo — Spécifications

> Document de référence : ce que fait l'assistant et les décisions qui le fondent. L'avancement est suivi dans [PLAN.md](PLAN.md), les mesures et essais techniques dans [spikes/REPORT.md](spikes/REPORT.md). Les points marqués **[à décider]** sont encore ouverts. Mis à jour le 9 décembre 2026, d'après les étapes 1 à 4 réalisées.

## 1. Concept

Un assistant pour l'ordinateur capable d'écouter et de comprendre la voix de l'utilisateur, pour :

1. **Dicter du texte** (voice to text) : le texte est saisi comme si l'utilisateur le tapait au clavier, directement dans l'application active (mail, traitement de texte…). La ponctuation se dicte. La dictée se fait d'un bloc (touche maintenue) ou **en flux**, le texte étant tapé phrase par phrase pendant qu'on parle.
2. **Donner des consignes d'actions courantes** : chercher et ouvrir des fichiers, lancer une application, ouvrir un projet dans VS Code, rédiger un mail, lire et modifier le contenu d'une fenêtre, régler le volume, verrouiller ou mettre en veille l'ordinateur, etc.
3. **Donner des consignes d'actions système** : état de la machine, des disques, des services et du réseau, programmes en cours, et **tâches différées ou répétées** (rappels, surveillances : « préviens-moi à chaque nouveau mail »).

Les actions sont classées selon leur niveau de risque, et **les actions autorisées sont configurables pour chaque modèle de LLM** : on peut faire pleinement confiance à un modèle éprouvé et restreindre un modèle en cours d'évaluation (voir §6.2).

L'assistant **répond à voix haute**, et **lit le contenu des fenêtres** par l'accessibilité du bureau pour comprendre ce qui est affiché et y agir (§6.5).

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

- **On sait quand et où partent les données** (pilier de la conception, posé le 19 décembre 2026) : pour chaque étage (transcription, modèle de langage, synthèse vocale), l'utilisateur choisit où il s'exécute, sur la machine ou chez un fournisseur, selon ses exigences de confidentialité. Tout ce qui quitte la machine part vers une destination qu'il a choisie, et cela lui est dit. Aucune télémétrie. Les principes ci-dessous (écoute, confidentialité) en découlent.
- **Démarche hybride** : réutiliser des **bibliothèques** existantes et éprouvées (transcription, détection de voix, synthèse vocale, capture audio, SDK MCP), et **non des applications complètes** (whisrs, Voxtype), dont on hériterait la configuration et les limites. L'effort porte sur ce qui manque : post-traitement de la dictée, mode mains libres, couche agent, autorisations, interface.
- **L'utilisateur contrôle l'écoute** : il décide quand l'écoute commence **et quand elle se termine**. Un blanc seul ne met jamais fin à une capture. Rien n'est transmis (à un LLM, a fortiori sur le net) avant la fin de la demande : relâcher le raccourci ou, en mains libres, une phrase reconnue comme finie (§4.4), encore rattrapable si l'on reprend aussitôt la parole.
- **Deux destinations, choisies sans LLM** :
  - **dictée** : la voix est transcrite et saisie dans l'application active, **sans passer par le LLM** (rapide, prévisible, utilisable hors ligne) ;
  - **commande** : la voix est transcrite puis interprétée par le LLM qui appelle des outils.

  La destination est choisie par le raccourci utilisé ou, en mains libres, par ce qui suit le prénom de l'assistant (§4.3).
- **La sécurité est assurée par l'application, jamais par le LLM** : autorisations, validations, questions de confirmation et journal sont gérés par le client ; ce que l'application dit avoir fait est tiré de ce qu'elle a réellement exécuté.
- **Confidentialité** :
  - la voix est traitée sur la machine (veille, dictée, reconnaissance du prénom) ; seule la demande transcrite part chez le fournisseur du modèle ;
  - rien de personnel dans ce qui est envoyé de soi-même : dossier personnel écrit `~`, seuls les dossiers standard nommés, noms de l'utilisateur et de l'ordinateur masqués dans les fenêtres lues ;
  - **les résultats des outils partent chez le fournisseur du modèle** (chemins de fichiers, programmes, contenu des fenêtres lues, texte sélectionné ou copié, expéditeurs et objets des mails listés), de même que le titre de la fenêtre active joint à chaque demande (§6.6) : c'est dit à l'utilisateur, et les lectures sensibles sont confirmées par défaut (§6.5, §6.7) ;
  - une tâche programmée qui rejoue un outil tourne sans le modèle (§6.8).
- **Gratuité** : toutes les solutions proposées doivent être utilisables gratuitement (OpenRouter accepté pour ses modèles gratuits).
- **Configurable** : moteurs, modèles, langue, prénom, autorisations et voix se règlent dans l'interface, avec des choix clairs plutôt que l'édition d'un fichier ; certains réglages se changent aussi à la voix (§6.7).
- **Libre et multiplateforme** : logiciel libre sous AGPL-3.0 (§12), **Linux en priorité**, Windows ensuite. Le public visé est le grand public et les personnes qui ne peuvent pas utiliser le clavier et la souris ; les premiers utilisateurs seront ceux de Linux avancés. Ces publics sont surtout sous Windows, qui n'est donc pas écarté, mais l'esprit du libre fait de Linux la cible prioritaire.
- **Engagements** [décidés le 19 décembre 2026] :
  - **aucun compte obligatoire** : un compte ne sera demandé que pour le futur serveur (paiement) ; le fonctionnement sur la machine ou avec le fournisseur de son choix restera toujours possible sans compte ;
  - **aucune télémétrie** ;
  - **captures d'écran évitées** tant que c'est possible, sans s'interdire d'y recourir pour une application illisible autrement (§6.5) ; l'utilisateur en est **toujours averti**.
- **Objectif à long terme** (pas une promesse, précisé le 20 décembre 2026) : **un seul compte, ouvert sur orapheo.org**, à la place des comptes et clés d'API à créer chez chaque fournisseur (OpenRouter, Groq sans carte graphique, Azure pour la voix), démarches difficiles pour les non-avertis, et dont la gratuité ne garantit pas la confidentialité. Un **serveur Orapheo auto-hébergé en Europe**, avec les données stockées en Europe, fournirait les trois étages ; pour chacun, l'utilisateur choisit dans les réglages : sur sa machine, sur le serveur Orapheo (confidentialité garantie), ou chez un autre fournisseur :
  - transcription : sur la machine si elle a une carte graphique, sinon sur le serveur Orapheo ;
  - modèle de langage : sur la machine, modèle à poids ouverts hébergé par Orapheo, ou modèle plus élaboré d'un grand fournisseur (classe Claude Haiku) avec Orapheo en passerelle (la demande part alors chez ce fournisseur, et l'utilisateur le sait) ;
  - voix : sur la machine, ou sur le serveur Orapheo avec un modèle dédié.
  Le serveur est financé par ses utilisateurs, quand la communauté le permettra : le compte est payant, prix et modalités à définir (abonnement mensuel avec quota, achat de quotas…). Contraintes techniques à étudier. La voie gratuite sans compte reste toujours possible.

## 4. Activation et écoute

### 4.1 Modes de déclenchement (cumulables)

| Mode | Début | Fin | Usage |
|---|---|---|---|
| **Touche maintenue** (push-to-talk, par défaut) | Appui maintenu : **Ctrl droite** pour la dictée, **Maj droite** pour les commandes | Relâchement | Devant l'écran. Maj droite servant aussi aux majuscules, le micro ne s'ouvre qu'après 0,2 s de maintien sans autre touche. |
| **Double appui** (dictée en flux) | Deux appuis brefs sur Ctrl droite | Un appui | Devant l'écran, pour une longue dictée (§5.5). |
| **Prénom de l'assistant** (mains libres) | Le prénom, choisi dans la configuration (« Jason » par défaut) | Phrase reconnue comme finie, ou fin naturelle (« s'il te plaît »…) (§4.4) | À distance de l'écran, mains occupées. Désactivé par défaut. |

Les 0,5 s qui précèdent l'appui sont ajoutées à la capture (le micro reste ouvert, §4.4) : une parole commencée en même temps que l'appui n'est pas coupée.

### 4.2 États d'écoute

| État | Micro | Ce qui tourne | Indicateur |
|---|---|---|---|
| **Pause** | Fermé | Rien, les touches sont ignorées | Icône « pause » |
| **Désactivé** (mains libres coupé) | Gardé ouvert pour les touches (mémoire des 0,5 s précédant l'appui) ; fermé hors des captures après « arrête d'écouter » | Les touches seules | Icône neutre |
| **Veille** | Ouvert | Uniquement la détection locale du prénom : le son est comparé à la voix de l'utilisateur disant le prénom, et seules les quelques secondes autour d'une ressemblance sont transcrites pour confirmer ; sans enregistrement de la voix, le début des phrases entendues est transcrit pour y chercher le prénom. Tout est aussitôt oublié ; rien n'est conservé ni envoyé | « Veille (« Jason ») » |
| **Écoute active** | Ouvert | Capture d'une demande ou d'une dictée | Icône colorée (dictée, commande, « Dictée en cours ») ; petit son quand le prénom est entendu (réglable) |
| **Réflexion** | Ouvert | Le modèle travaille | Icône animée, notification « Je réfléchis… » avec la demande, phrase d'attente dite si la réponse tarde |
| **Suite** | Ouvert | Quelques secondes après une réponse : une demande sans le prénom | « À l'écoute de la suite » |

**Reconnaissance du prénom dans la voix de l'utilisateur** (idée de l'utilisateur, décidée le 6 décembre 2026, essai 4.4) : au réglage (onglet « Écoute », « Enregistrer ma voix… »), l'utilisateur dit le prénom cinq fois près du micro, à sa place habituelle et de loin, puis lit une phrase sans le prénom. Chaque prise devient un modèle (représentation du son par l'encodeur de Whisper base, licence MIT, calculée sur le processeur en 36 ms toutes les 0,5 s). En veille, le son est comparé en continu à ces modèles ; une ressemblance donne l'alerte, et Whisper confirme que le prénom **commence une phrase** (premier mot, ou après une fin de phrase), ce qui écarte la personne réelle dont on parle (« Tu as vu Jason ce matin ? »). Le prénom est ainsi reconnu au milieu d'une phrase sans pause avant lui, et de loin (98 prénoms sur 100 au rejeu, aucun faux réveil) ; le réveil ne marche bien qu'avec la voix enregistrée (accepté : chaque utilisateur enregistre la sienne à l'installation). Les prises restent sur la machine. Une demande dite de loin n'est pas coupée en cours de capture (seuils de détection abaissés, son nettement au-dessus du bruit de la pièce compté comme parole).

Le passage entre états se fait par la barre système, le raccourci clavier ou la voix, avec une exception : **« [Prénom], arrête d'écouter » coupe la veille** (état Désactivé, pour un appel ou une réunion), et l'on ne peut la rouvrir que par l'entrée « Mains libres » du menu, ou par la touche des commandes et « reprends l'écoute », jamais par le seul prénom.

**Le raccourci clavier l'emporte toujours** (décidé le 5 décembre 2026) : geste volontaire et sans ambiguïté, il interrompt la veille, la fenêtre de suite, une dictée en flux et la lecture d'une réponse.

**Retour en veille automatique** : après chaque commande, l'assistant repasse de lui-même en veille. Une **fenêtre de suite** de quelques secondes (6 par défaut, réglable) après la réponse lue permet d'enchaîner sans redire le prénom (« Jason, ouvre le navigateur » → « C'est fait » → « et va sur le site de la météo ») ; sans nouvelle demande, retour en veille.

### 4.3 Dictionnaire de mots-clés vocaux

Les mots-clés sont regroupés par langue (`i18n/fr.py`) et seront complétés au fil de l'usage. Un **aide-mémoire** les listera avec le prénom choisi (§7) **[à faire]**.

| Mot-clé | Effet |
|---|---|
| « [Prénom] » | Passe en écoute active ; dit seul, l'assistant attend la demande quelques secondes |
| « [Prénom], [demande] » | La demande est envoyée au LLM comme commande |
| « [Prénom], dictée » (aussi « prends note », « mode dictée », « mode prise de notes ») | Démarre une dictée en flux (§5.5) |
| « [Prénom], c'est fini » (aussi « fin de dictée », « c'est terminé », « fin des notes », « c'est tout »…) | Termine la dictée en flux ; la phrase en cours est tapée |
| « [Prénom], efface la dernière phrase », « efface le dernier mot », « annule » | Commandes d'édition pendant une dictée en flux ; sans le prénom pendant une dictée au clavier (§5.3) |
| « S'il te plaît », « merci », « vas-y », « stp » (en fin de demande) | Fin naturelle, facultative : la demande part aussitôt, sans attendre de silence |
| « Laisse tomber » (aussi « annule », « oublie », « stop », « arrête », « abandonne », « arrête de chercher ») | Arrêt universel : jette la capture en cours (seule, ou en fin de demande : « …ouvre le navigateur, non, laisse tomber »), abandonne les demandes en cours ou en attente (aucun autre outil appelé ; ce qui est fait n'est pas défait), retire une question de confirmation et coupe la lecture ; l'assistant répond « D'accord. ». Jamais au milieu d'une phrase (« vérifie si le vol est annulé »). Pendant une dictée en flux, précédé du prénom : la dictée s'arrête et la phrase pas encore tapée est jetée |
| « Oublie », « oublie tout », « nouvelle conversation » (sans rien en cours) | Le modèle oublie les échanges récents (§6.6) |
| « [Prénom], arrête d'écouter » | Coupe la veille (état Désactivé). Remplace « mets-toi en veille », jugé ambigu : le retour en veille est automatique |
| « Reprends l'écoute » (aussi « écoute-moi », « rouvre le micro »), avec la touche des commandes | Rouvre la veille |
| « Oui », « ouais », « vas-y », « d'accord », « ok », « confirme », « fais-le » / « non », « laisse tomber », « annule », « attends », « pas… » | Valide ou refuse une action en attente de confirmation (§6.2) |
| « Ponctuation dictée » / « ponctuation automatique » | Change le mode de ponctuation (§5.3) |

**Écarté** (7 décembre 2026, choix de l'utilisateur) : arrêter la lecture d'une réponse à la voix. L'assistant n'écoute pas pendant qu'il parle (sa propre voix), il faudrait une annulation d'écho ; les réponses sont courtes et une touche coupe la lecture.

### 4.4 Règles

- **Le blanc seul n'arrête jamais une demande** en mains libres : il faut aussi que **la phrase soit finie**. On réfléchit en parlant, et la plupart des envois trop tôt correspondent à des phrases inachevées. Un mot de fin obligatoire (l'idée de départ, « allez go ! ») a été écarté : trop pesant à chaque commande. À chaque pause, la fin de la demande est jugée en plusieurs étages :
  1. **l'intonation** : un petit modèle local juge, à partir du son, si la personne a fini de parler (voix qui retombe) ou hésite (voix suspendue) : Smart Turn v3.2 (Pipecat, licence BSD-2, français pris en charge, ~40 ms sur le processeur, version figée) ; écarté : le modèle de LiveKit (licence restrictive) ;
  2. **le texte** : une transcription qui se termine par « … », « euh », « et », « de », « pour », « que »… n'est pas finie, quel que soit le silence ;
  3. **une durée de silence adaptée** : 1 seconde si l'intonation et le texte jugent la phrase finie, 2,5 secondes si l'un des deux doute, 5 secondes si les deux (réglables) ; sans Smart Turn (hors ligne), le texte seul, jamais 1 seconde ;
  4. **les fins naturelles** (§4.3) : « s'il te plaît », « merci », « vas-y » en fin de demande l'envoient aussitôt ; elles ne sont jamais obligatoires ;
  5. **un filet de sécurité, le rattrapage** (décidé le 6 décembre 2026, à la place d'un petit son avant l'envoi qui aurait retardé chaque demande) : la demande part sans attendre ; si l'on reprend la parole dans la seconde, elle est retirée tant qu'elle n'a eu aucun effet (aucun outil appelé, aucune réponse donnée), et la suite lui est ajoutée (« …ouvre le dossier Images. Non, Vidéos »). Trop tard, ce qui suit devient une nouvelle demande, sans redire le prénom.

  Mesuré au rejeu de 40 demandes : toutes envoyées en entier, 1,0 s en moyenne après la fin de la parole.
- **Fin d'une dictée en mains libres** : un blanc n'y a pas de conséquence irréversible (la dictée tape les phrases au fil de la parole, §5.5). Elle se termine par « [Prénom], c'est fini », par une touche, ou après 2 minutes sans parole (réglable).
- **Annulation** : « laisse tomber » met fin à tout moment à la capture, à la demande en cours et à la lecture de la réponse.
- **Délai de sécurité** : si l'on s'éloigne en laissant l'assistant en écoute (capture de plus de **5 minutes**, configurable), la capture est **jetée sans être traitée** et l'assistant repasse en veille.
- **Détection en local uniquement** : le prénom et les mots-clés sont détectés sur la machine, sans aucun envoi réseau.
- **Pas d'auto-déclenchement** : la veille n'écoute pas pendant que l'assistant parle, ni pendant l'écho de sa voix (0,8 s après) ; la mémoire du micro est vidée quand une réponse vient d'être jouée.
- **Le prénom sert aussi de préfixe** pour les commandes prononcées au milieu d'une dictée en flux (« …et voilà. Jason, efface la dernière phrase. ») ; seules les commandes de dictée y sont reconnues, tout autre « Jason, … » est un vrai prénom, tapé.
- **Détection sans entraînement** (décision du 5 décembre 2026) : ni openWakeWord (entraînement à partir de voix de synthèse, modèles déjà entraînés non commerciaux) ni Porcupine (propriétaire). La reconnaissance repose sur la voix enregistrée par l'utilisateur et la confirmation par Whisper (§4.2), sans apprentissage.
- **Robustesse du micro et de la sortie son** :
  - le micro reste ouvert tant que l'assistant est actif (`[audio] keep_open`) : la puce son et PipeWire endorment une source inutilisée, ce qui faisait perdre le début des phrases ;
  - un flux de micro qui ne reçoit plus rien, ou que des zéros (cas observé après une mise en veille de l'ordinateur), est rouvert de lui-même ; de même pour la sortie son qui ne demande plus de son, sinon la lecture est abandonnée ;
  - l'état du détecteur de voix (Silero) est oublié après 2 s sans parole : il dérivait pendant les longs silences et rendait la veille sourde au bout d'une minute.

## 5. Dictée (voice to text)

### 5.1 Moteurs de transcription

L'utilisateur choisit le moteur dans l'interface :

| Type | Moteur | Remarques |
|---|---|---|
| Local (par défaut) | `faster-whisper`, modèle `large-v3-turbo` sur carte graphique | Hors ligne, confidentiel ; modèle téléchargé au premier lancement ; ~0,4 s de délai médian pour une dictée de moins de 3 s. Sans bibliothèques CUDA, transcription sur le processeur (avec un avertissement) au lieu d'un échec |
| API cloud | Groq, OpenRouter, toute API compatible OpenAI | Rapide, sans GPU ; nécessite une clé et une connexion. La veille et la dictée en flux restent locales (modèle `small` sur le processeur si besoin) |

Autres moteurs locaux envisageables plus tard : `whisper.cpp`, Parakeet TDT v3.

### 5.2 Langue

- **La langue est choisie dans l'interface de configuration** (français par défaut) ; **pas de détection automatique**, source d'erreurs.
- Les éléments dépendant de la langue (règles de ponctuation dictée, mots-clés, mise en forme pour la voix) sont regroupés dans des **fichiers par langue** (`i18n/`), pour faciliter l'ajout d'autres langues.
- Pour le français :
  - **exclure les modèles anglais uniquement** : modèles `*.en`, distil-whisper ;
  - modèles recommandés : Whisper `small` (correct, machines sans carte graphique), `large-v3-turbo` (très bon).
- Une **amorce de style et de vocabulaire** (en minuscules) guide Whisper : termes et noms propres de l'utilisateur avec leur casse.

### 5.3 Post-traitement

- **Détection de voix (VAD)** Silero : supprime les silences avant transcription, ce qui évite les « . » parasites et les hallucinations ; réglée pour ne pas couper un « point » dit seul après une pause.
- **Filtrage des hallucinations connues** de Whisper (en français : « Merci. » seul, « Merci d'avoir regardé », crédits de sous-titres, « C'est parti »). En dictée mains libres, des bruits (toux, « hmm ») peuvent encore être tapés : un filtre sera réglé sur des exemples enregistrés (`[dictation] record_streams`, diagnostic gardé 14 jours sur la machine) **[à faire]**.
- **Remplacements de l'utilisateur** (« gite hub = GitHub », onglet Dictée) : appliqués avant la ponctuation dictée, ce qui est à droite étant tapé tel quel ; en dictée seulement, pas dans les demandes à l'assistant.
- **Commandes d'édition** pendant la dictée : « efface le dernier mot », « efface la phrase », « annule » (par retours arrière, y compris sur la dictée précédente). La liste sera enrichie au fil de l'usage.
- **Deux modes de ponctuation** :
  - *dictée* (**par défaut**) : on retire la ponctuation automatique et on applique des règles de remplacement : « virgule » → `,`, « point » → `.`, « point à la ligne » → `.\n`, « à la ligne » → `\n`, « point d'interrogation » → `?`, « ouvrez / fermez les guillemets » → `« »`, « tiret »… Les ambiguïtés sont résolues par le contexte (« sur ce point », « point de départ », « 3 virgule 14 ») ;
  - *automatique* : on garde la ponctuation produite par Whisper à partir de l'intonation.

  Le mode par défaut se règle dans l'interface et le menu de l'icône ; une **commande vocale** permet de basculer de l'un à l'autre, dite seule, en début ou en fin de dictée.
- **Typographie française** : espaces insécables (fine avant `; ! ?`, normale avant `:` et `%` et dans `« »`), apostrophe `’` (les deux désactivables) ; majuscules en début de phrase, d'une dictée à l'autre ; élisions (« que on » → « qu'on ») ; hésitations (« euh ») supprimées.

### 5.4 Saisie du texte dans l'application active

| Plateforme | Mécanismes | Remarques |
|---|---|---|
| Linux (Wayland et X11) | **Clavier virtuel uinput** (par défaut), wtype en secours | uinput demande les droits sur `/dev/uinput` (règle udev, groupe `input`) et la disposition du clavier, détectée automatiquement (XKB ; sous KDE et GNOME, celle en service, suivie quand l'utilisateur en change, une autre des siennes étant empruntée le temps de taper un caractère absent). 0,5 ms entre événements. Le verrouillage des majuscules est neutralisé pendant la saisie puis rétabli. wtype ne fonctionne ni sous KWin ni sous Mutter, pose problème avec Electron et ses touches de modification sont ignorées sous COSMIC |
| Windows | API `SendInput` | |
| Secours | Presse-papiers + simulation de Ctrl+V | Quand aucun mécanisme direct n'est disponible |

L'application **détecte les mécanismes disponibles** et guide l'utilisateur s'il manque une dépendance ou une permission (`orapheo setup`).

Idée notée, non décidée : « à la ligne » tape Entrée, qui envoie le message dans les messageries et Claude Code ; y taper Maj+Entrée.

### 5.5 Dictée en flux

Le texte est tapé pendant qu'on parle, utile dans un éditeur ou pour une longue dictée (décisions du 6 et 7 décembre 2026, essai 4.5) :

- démarrage par « [Prénom], dictée » en mains libres, ou par un double appui sur Ctrl droite au clavier (une touche maintenue resterait enfoncée et transformerait la frappe en raccourcis) ; petit son au démarrage et à la fin, icône et notification « Dictée en cours » ;
- **phrases entières seulement** : les mots sont retenus jusqu'à former une phrase, tapée d'un coup, plutôt que tapés tôt puis corrigés ; une phrase est tapée **1,3 à 2,3 s après sa fin** (délai accepté par l'utilisateur) ; une virgule n'est tapée que si une phrase remplit 20 s ; une pause sans « point » ne tape rien ;
- méthode : le son de la phrase en cours est retranscrit en entier à chaque pause, et toutes les secondes après 8 s de parole sans pause (accord de deux passes) ; 5 % d'écart avec une dictée d'un bloc, 16 % de calcul sur la carte graphique pendant la parole ; Whisper local seulement (coût et quotas en cloud) ;
- commandes après le prénom : fin, abandon de la phrase en cours, édition (§4.3) ; une fin ou un « laisse tomber » dits en dernier comptent même au milieu d'une phrase ;
- fin : commande vocale, appui sur une touche (la phrase en cours est tapée), pause de l'icône, ou 2 minutes sans parole.

## 6. Commandes et actions

### 6.1 Architecture : outils exposés via MCP

Les actions sont implémentées comme des **serveurs MCP** (Model Context Protocol, SDK officiel en Python). L'application joue le rôle de client MCP : elle récupère la liste des outils et la transmet au LLM au format standard d'appel de fonctions. Les serveurs fournis tournent en sous-processus ; deux serveurs tournent **dans l'application** parce qu'ils agissent sur elle : les réglages de l'assistant (`assistant`) et les tâches programmées (`tasks`). Les serveurs MCP d'autres logiciels viennent du catalogue d'applications pilotées (§6.11), ou sont ajoutés par l'utilisateur.

Avantages :
- réutilisation de serveurs MCP existants (système de fichiers, recherche…) ;
- indépendance entre les outils et le LLM choisi ;
- outils réutilisables par d'autres clients MCP.

Pour le LLM, un outil MCP n'est qu'un outil ordinaire. La difficulté pour un petit modèle tient au **nombre d'outils** et à la **qualité de leurs descriptions**. Mesure du 8 décembre 2026 (bench 3.8, 33 outils réels, 97 commandes) : les bons modèles gratuits choisissent encore le bon outil avec les bons paramètres dans 94 à 97 % des cas. **Tous les outils sont donc proposés à chaque demande** ; si de nouveaux outils font décrocher les petits modèles, on ne proposera que ceux de la catégorie utile. Descriptions courtes et précises, paramètres typés (schéma JSON), et chaque outil déclare s'il est sans risque et s'il ne fait que lire.

L'agent appelle les outils en boucle (lire, agir, vérifier), **15 échanges avec le modèle au plus par demande** (réglable jusqu'à 40) ; au dernier, le modèle doit conclure sans outil. Les erreurs d'outil et les arguments invalides lui sont renvoyés pour qu'il corrige.

### 6.2 Autorisations par modèle

Chaque outil a un **niveau de risque par défaut** (`safe` ou `risky`, déclaré par l'outil ; un outil qui ne se déclare pas sans risque est traité comme à risque). Pour **chaque modèle**, l'utilisateur définit un **profil d'autorisations**, modifiable à tout moment dans l'interface :

| Niveau | Effet |
|---|---|
| **Interdit** | L'outil n'est pas proposé au modèle |
| **Avec confirmation** | L'utilisateur doit valider chaque appel (ou pour la session) |
| **Autorisé** | L'outil s'exécute sans demander |

Les autorisations se règlent **par outil**, **par catégorie** (serveur), **par niveau de risque** pour le modèle, puis globalement, résolues dans cet ordre ; les noms de modèles acceptent des motifs (`nvidia/*`).

Exemple : confiance progressive envers un modèle en cours d'évaluation.

| Outil | Fable 5 | gpt-oss:20b (début des tests) | gpt-oss:20b (après validation) |
|---|---|---|---|
| Rechercher des fichiers | Autorisé | Autorisé | Autorisé |
| Supprimer des fichiers | Autorisé | Interdit | Avec confirmation |
| Rédiger un mail | Autorisé | Autorisé | Autorisé |
| Envoyer un mail | Avec confirmation | Interdit | Avec confirmation |

Règles :
- **Un modèle sans profil** reçoit le profil le plus restrictif (outils `risky` interdits) ; les modèles par défaut ont un profil fourni (outils à risque avec confirmation).
- La **validation est faite par le client, au moment de l'appel de l'outil, avec le modèle qui l'a demandé, jamais par le LLM** : même si le modèle se trompe, aucune action non autorisée n'est exécutée. Un modèle de secours a son propre profil.
- L'autorisation « pour la session » reste possible en plus du profil, au clic seulement.
- **Toujours confirmés par défaut**, même pour un modèle autorisé à tout : arrêter un programme et éteindre, redémarrer l'ordinateur ou fermer la session (travail non enregistré perdu), deux cases de l'onglet Autorisations ; lire le contenu d'une fenêtre ou le presse-papiers (vie privée, §6.5), deux cases de l'onglet Bureau. La mise en veille et la veille prolongée, qui ne ferment rien, suivent le niveau « à risque » du modèle, y compris dans un plan approuvé.
- **La question dit pourquoi elle est posée** (16 décembre 2026) : le réglage qui la décide (niveau du modèle, case « toujours demandé », fichier de configuration), ou la règle (plan, corbeille, tâche programmée, dossier personnel entier, macros). « Action à risque » n'est écrit que pour un outil à risque ; « Autoriser pour la session » n'est proposé que là où il vaut pour la session.
- **Modèle de secours** : les autorisations restent propres à chaque modèle (le secours, souvent moins bon que le principal, n'hérite pas de ses droits ; choix de l'utilisateur du 16 décembre 2026). Quand un secours demande une confirmation, la question le dit (fenêtre : modèle principal et pourquoi il n'a pas répondu, et s'il l'aurait fait sans demander ; voix : « Le modèle principal ne répond pas, c'est le modèle de secours qui demande. ») ; l'onglet Autorisations nomme les modèles de secours plus restreints que le principal.
- **Toujours confirmés, quels que soient les réglages, et jamais « pour la session »** : changer de modèle ou les droits d'un modèle à la voix (§6.7) ; sinon un modèle, ou une page web qu'il lit, pourrait s'accorder plus de droits. Seul « interdit » l'emporte.
- **Ce qui ne se rattrape pas, dans une fenêtre** (25 décembre 2026) : quand un clic (`act`) ou une touche (`press_keys`) enverrait, publierait, supprimerait, abandonnerait des modifications, paierait ou signerait, l'application demande, même pour un modèle autorisé à tout et même après « pour la session » : ces accords valent pour l'outil, pas pour cela. C'est le serveur du bureau, qui voit le vrai élément, qui en décide, d'après son nom (et la question de la boîte de dialogue pour « OK » ou « Oui »), jamais d'après ce que le modèle en dit.
  - Payer et signer : toujours demandé, et autorisé seulement par un clic dans la fenêtre de confirmation (25 décembre 2026) : un « oui » à la voix, en mains libres ou avec la touche de commande, ne suffit pas (une autre personne ou une vidéo peut le dire) ; un « non » à la voix refuse. Le reste : par défaut (case « Demander avant d'envoyer ou de supprimer dans une fenêtre », `confirm_irreversible`), sauf si une étape l'annonce dans un plan approuvé par l'utilisateur ou dans une macro qu'il a écrite ; une étape réécrite par le modèle ne compte pas.
  - Se connecter n'en fait pas partie. Non détectés : Entrée dans le champ d'une messagerie instantanée, un bouton au nom trompeur.
- Des limites tiennent quel que soit le modèle : déplacer ou mettre à la corbeille seulement dans le dossier personnel, hors fichiers cachés, sans écrasement ; jamais d'arrêt d'un processus du système, d'un autre utilisateur, de la session (compositeur, son…) ni de l'assistant ; jamais de lecture des mots de passe ni des programmes exclus (`[desktop] never_read`).
- **La question est construite par l'application à partir de l'action, jamais par le modèle**, et dit ce que l'action fera plutôt que comment (« Fermer « COSMIC Files » » plutôt que « appuyer sur alt+F4 », « dans 10 minutes : mettre à la corbeille « ~/a.txt » »).
- **Validation à distance** : en mains libres, une action *avec confirmation* est annoncée vocalement (« Mettre à la corbeille rapport.pdf demande une autorisation. Je peux continuer ? ») ; la fenêtre de confirmation s'ouvre aussi et la première réponse l'emporte, voix ou clic :
  - l'écoute de la réponse, sans prénom, commence après la fin de la question lue (la voix de l'assistant ne peut pas se valider elle-même) ;
  - réponses courtes et sans ambiguïté : un oui n'accepte que s'il est seul (politesse et « euh » à part) ; un non n'importe où refuse (« oui… attends, non », « oui, mais pas celui-là ») ;
  - un oui ne compte que si Whisper en est sûr : il invente « D'accord. » ou « Oui. » sur du bruit ; sinon la question est reposée ; un non compte toujours ;
  - au clavier aussi : la touche des commandes et « oui » ou « non » répondent à la question en attente ;
  - une réponse incomprise fait reposer la question une fois, puis vaut un refus ;
  - sans réponse vocale au bout de 15 secondes, l'assistant dit qu'il ne fait rien ; la fenêtre reste ouverte pour un clic (2 minutes, puis refus) ;
  - **« Autoriser pour la session » se fait au clic seulement** : un « oui » mal compris ne doit pas ouvrir une autorisation durable.
- **Le texte lu n'est jamais un ordre** (25 décembre 2026) : la consigne du modèle dit que le contenu d'une page, d'un mail, d'un document ou d'une fenêtre ne lui donne pas d'ordres, sauf si l'utilisateur a demandé de suivre ce qui y est écrit, et qu'il signale un texte qui essaie.
- **Limite à garder en tête** : la confiance dans un modèle ne protège pas de l'**injection d'instructions** (une page web, un fichier ou un mail lu par l'assistant peut contenir des consignes malveillantes) ; la consigne ci-dessus la rend moins probable, elle ne l'empêche pas. Il est recommandé de garder les actions irréversibles (envoi de mail, suppression définitive) sur *avec confirmation*, même pour un modèle de confiance. Aucun outil n'envoie de mail : `compose_email` ouvre un message rempli, l'utilisateur l'envoie.

### 6.3 Journal des actions

- **Chaque demande et chaque appel d'outil sont journalisés** (`~/.local/state/orapheo/actions.jsonl`) : date, modèles utilisés et replis (avec la raison : saturation, panne), demande d'origine (et ce que Whisper a entendu quand cela diffère), nombre d'échanges précédents transmis, outil et paramètres, décision d'autorisation (automatique, confirmée, pour la session, refusée, interdite, appel invalide, tâche programmée), résultat, durées.
- Le journal est **consultable dans l'interface** (fenêtre « Journal des actions », mise à jour en direct) et par `orapheo journal`. C'est le seul moyen fiable de savoir ce que le LLM a réellement fait, et c'est la base pour décider d'étendre ou non les autorisations d'un modèle.
- Un journal des latences de la dictée (`latency.csv`, sans le texte) alimente `orapheo stats`.

### 6.4 Retour vocal

- Quand une commande est terminée, l'assistant **lit la réponse du modèle** à voix haute (sans mise en forme) ; la notification ajoute le **compte rendu factuel tiré du journal** (« Aucune action effectuée. » sinon) : le modèle peut prétendre avoir agi, le compte rendu non. En cas d'échec : « Désolé, la commande n'a pas abouti. ».
- Les demandes de confirmation (§6.2), les annonces des tâches programmées (§6.8) et les commandes d'écoute (« D'accord. », « Dictée terminée. ») sont aussi dites.
- Retour vocal activable dans l'interface et le menu de l'icône, et à la voix (« réponds-moi par écrit »).
- **La qualité de l'expression vocale est un critère critique**. Moteur choisi sur tests d'écoute comparatifs (4 décembre 2026) : **Pocket TTS** (Kyutai ; code MIT, poids CC BY 4.0), voix française native « estelle » (CC0), sur le processeur seul (aucune mémoire graphique), premier son en ~60 ms. Écartés : Qwen3-TTS (trop lent, voix non natives), Kyutai TTS 1.6B (5 Go de mémoire graphique), XTTS-v2 et Fish Speech (non commerciaux), Piper (moteur GPL, qualité moindre), Chatterbox (filigrane imposé). Des **voix de services en ligne gratuits** pourront être proposées à côté, Pocket TTS restant en secours **[à faire]**.
- Le texte envoyé à la synthèse vocale est **préparé pour l'oral** : nombres, heures, dates, unités, ordinaux écrits en toutes lettres, chemins de fichiers reformulés (« rapport point pdf, dans Documents »), sigles épelés, liens réduits au domaine.
- **Sortie son réveillée à l'avance** : PipeWire et la puce son s'endorment après quelques secondes de silence et le début des réponses était perdu ; la sortie est ouverte dès que le prénom est entendu ou qu'une demande part, avec une note grave et faible (40 Hz, −40 dBFS, inaudible) pour les enceintes qui se mettent elles-mêmes en veille.
- **Attente** : si la réponse tarde (3 s par défaut), une courte phrase d'attente est dite (« Voyons voir… »), jamais deux fois la même de suite ; la réponse la suit sans la couper.
- Une touche, une nouvelle réponse ou la pause coupent la lecture.

### 6.5 Lecture et action dans les fenêtres (accessibilité)

La capture d'écran envoyée au LLM est **mise de côté** (5 décembre 2026) : trop lourde pour les petits modèles. À la place, l'assistant **lit l'arbre d'accessibilité** des fenêtres (AT-SPI2, par D-Bus) : textes, champs, boutons et liens numérotés, ~700 à 1 500 jetons par fenêtre, lus en 0,1 à 0,3 s (idée de l'utilisateur).

- **Observer** : liste des fenêtres ouvertes et celle au premier plan d'après le compositeur (protocoles Wayland de COSMIC ; sous GNOME, qui ne publie rien, l'extension Window Calls, proposée au lancement si elle accepte cette version de GNOME ; sinon repli sur l'accessibilité, liste partielle, sans changement de fenêtre ; sous KDE Plasma, un script donné à KWin par D-Bus, sans rien installer), mise au premier plan d'une fenêtre, lecture d'une fenêtre (entière, par parties, ou seulement ce qui contient un texte cherché).
- **Agir** : cliquer, saisir, cocher, remplacer ou insérer un passage d'un document (seul le passage part chez le modèle), taper des touches (« ctrl+s », « Entrée »). Chaque action est vérifiée et la fenêtre relue : le modèle reçoit ce qui a changé. Les touches ne partent que si la bonne fenêtre est au premier plan, jamais dans celle où l'utilisateur travaille.
- **Applications** : Firefox, LibreOffice Writer, Thunderbird, Gmail dans Firefox, éditeurs de texte de GNOME et KWrite, VSCodium (en mode lecteur d'écran) sont lisibles et pilotables ; les applications COSMIC, OnlyOffice et le texte des documents de WordCraft ne le sont pas. L'onglet « Bureau » incite à installer des **applications recommandées** (logiciels libres lisibles), lancées en priorité pour les demandes génériques (« le navigateur », « un tableur ») ; l'application par usage reste au choix. Les logiciels pilotés par leurs propres outils sont au catalogue (§6.11).
- **Désigner à l'écran** [décidé et écrit le 25 décembre 2026] : « montre les numéros » pose un numéro sur chaque élément cliquable de la fenêtre au premier plan, « clique 12 » clique dessus, sans le modèle (chemin rapide, §6.10) et sans rien lui envoyer. L'utilisateur ayant lui-même choisi l'élément, le niveau « avec confirmation » du modèle ne s'applique pas à ce clic ; ce qui envoie, supprime ou paie reste demandé (§6.2). Un numéro désigne l'élément, pas un endroit : si l'élément a changé, rien n'est cliqué.
- **Montrer où l'assistant travaille** [décidé et écrit le 25 décembre 2026] : pendant une demande, un cadre et une étiquette sur la fenêtre concernée, « Orapheo lit », « Orapheo agit » ou « Orapheo attend votre accord ». Seulement sur la fenêtre au premier plan : un cadre sur une fenêtre recouverte désignerait la mauvaise. Désactivable ; Linux d'abord. Pas de fausse souris : l'assistant agit par l'accessibilité ou par les outils des applications, pas par le pointeur.
- **Confidentialité** : la lecture d'une fenêtre est confirmée par défaut ; les mots de passe ne sont jamais lus, les programmes exclus jamais ouverts ; titres des onglets non affichés remplacés par leur nombre ; noms de l'utilisateur et de l'ordinateur masqués.
- Capture d'écran : reste une piste pour les applications illisibles, comme outil soumis aux autorisations (vie privée) et réservée aux modèles qui lisent les images ; l'utilisateur est toujours averti quand une capture est prise (engagement, §3).

### 6.6 LLM

| Type | Exemples |
|---|---|
| Cloud gratuit (par défaut) | Modèles gratuits d'OpenRouter (attention aux limites : environ 1 000 requêtes par jour, offre qui change souvent) |
| Local | Ollama avec un modèle de 4 à 20 milliards de paramètres supportant l'appel d'outils, pour qui a la mémoire nécessaire |
| Autre API | Toute API de type OpenAI (Groq…) |

**Choix par défaut (décidé) : OpenRouter**, un seul client de type OpenAI. Les modèles cloud d'Ollama ne sont plus gratuits, et un modèle local ne tient pas avec Whisper dans un GPU de 8 Go. Les modèles sont essayés **dans l'ordre** (saturation, panne : le suivant prend le relais). Par défaut (décidé le 9 décembre 2026, bench 3.8 avec les 39 outils) : `nvidia/nemotron-3.5-super-vl:free` (97 %, 1,4 s de médiane), puis `meta/muse-ember-1.1:free` (ajouté le 10 décembre : 100 %, 1,7 s, sur un passage), puis `nvidia/nemotron-3-ultra-550b-a55b:free` (98 %, mais 3,0 s : une réponse rapide compte plus en usage vocal), puis `nvidia/nemotron-3.5-lightning:free` (92 %).

- **Invite système en français** : date, dossier personnel `~` et dossiers standard, consigne de ne jamais prétendre avoir agi sans avoir appelé l'outil, de poser une seule question courte si la demande est ambiguë, de lire la fenêtre plutôt que chercher sur le web pour une question sur ce qui est affiché, de programmer une tâche pour une demande différée.
- **Suivi de la conversation** : le modèle reçoit les **5 derniers échanges** (demande, réponse, résumé des actions) et les dernières **annonces des tâches programmées**, placés juste avant la nouvelle demande ; il comprend ainsi « ouvre LibreOffice » après une question sur un .doc (Writer), « oui » après sa question, « reviens en arrière » après l'ouverture d'un dossier, « qui m'a envoyé le nouveau mail ? » après une annonce. Oubli après 10 minutes sans demande, par « oublie » ou par le menu (« Nouvelle conversation »). Résumé construit sans appel au modèle (aucun délai).
- **Contexte du bureau** (demandé par l'utilisateur le 9 décembre 2026, réalisé le 10 décembre) : chaque demande est accompagnée, au minimum, du **nom de l'application et du titre de la fenêtre au premier plan** au moment où elle a été dite (relevés par le compositeur, sans lecture d'accessibilité, donc sans délai). Le modèle comprend ainsi « enregistre », « ferme ça », « résume cette page » ou « réponds-lui » sans appeler `list_windows`. Le titre passe par les mêmes protections que les fenêtres lues (noms de l'utilisateur et de l'ordinateur masqués) ; pour un programme de `[desktop] never_read`, seul le nom de l'application est donné. Désactivable dans l'onglet « Bureau ». Le contenu de la fenêtre n'est jamais joint d'office : il reste lu par `read_window`, confirmé par défaut. Les fenêtres sont suivies sur une connexion au compositeur gardée ouverte (il n'envoie que ce qui change) : la fenêtre au premier plan est connue sans délai, alors qu'une question au compositeur attend 0,2 à 0,3 s ; elle est relevée quand la demande transcrite est remise à l'agent. La ligne « Fenêtre au premier plan : programme « titre » », suivie d'une consigne courte (« ça », « cette page », « enregistre »… la désignent le plus souvent ; une demande sans rapport avec elle se traite sans en tenir compte), va juste avant la demande, après les échanges récents ; pas de ligne pour une tâche programmée. Elle est notée dans le journal des actions.

### 6.7 Liste des outils

44 outils au 9 décembre 2026 ; la liste s'enrichit au fil de l'usage. Les outils en lecture seule peuvent être répétés par une tâche programmée.

| Catégorie (serveur) | Outils | Risque par défaut |
|---|---|---|
| Web | `web_search` : recherche ouverte dans le navigateur, page de résultats lue et renvoyée ; `open_url` : page ouverte (lien d'un résultat, adresse donnée) et son texte renvoyé. Les pages d'une même demande s'affichent **dans le même onglet** | safe |
| Fichiers | `search_files` (nom avec motif, type, dates, taille, contenu ; dossiers aussi ; noms proches proposés), `open_path` (avec l'application choisie par type ; un dossier s'ouvre dans le gestionnaire de fichiers au premier plan) | safe |
| Fichiers | `move_path` (déplacer, renommer), `trash_path` (corbeille) | risky |
| Applications | `launch_app` (« le navigateur », « un tableur »… → application choisie ; dit quelle fenêtre s'est ouverte), `open_project` (VS Code / VSCodium, nom approximatif) | safe |
| Système | `system_status`, `disk_usage`, `service_status` (systemd, nom approximatif), `network_status` (Internet, Wi-Fi, VPN, ports à l'écoute) | safe |
| Processus | `list_processes` (programmes regroupés, par mémoire ou processeur) | safe |
| Processus | `signal_process` (arrêter, forcer, suspendre, reprendre) | risky, toujours confirmé par défaut (case de l'onglet Autorisations) |
| Session | `session_info`, `lock_screen`, `cancel_power_action`, `keep_awake`, `volume` | safe |
| Session | `power_action` (veille, hibernation, extinction, redémarrage, déconnexion ; maintenant ou plus tard) | risky ; extinction, redémarrage, déconnexion toujours confirmés par défaut (case de l'onglet Autorisations) ; veille et hibernation selon le modèle |
| Bureau | `list_windows`, `focus_window`, `read_window` | safe (lecture confirmée par défaut) |
| Bureau | `act`, `press_keys` | risky |
| Bureau | `get_selection` (texte sélectionné dans la fenêtre au premier plan), `get_clipboard` (texte ou fichiers copiés), `copy_to_clipboard` | safe ; `get_clipboard` confirmé par défaut |
| Bureau | `replace_selection` (texte tapé à la place de la sélection lue) | risky |
| Mail | `find_contact` (carnets de Thunderbird, nom approximatif), `compose_email` (message rempli, jamais envoyé), `list_emails` (messages reçus d'après l'index local de Thunderbird, non lus, par dossier) | safe |
| Assistant | `assistant_settings`, `set_punctuation`, `set_speech`, `set_voice`, `set_default_app` ; `set_model`, `set_model_permission` | safe ; les deux derniers toujours confirmés, jamais pour la session |
| Tâches | `schedule_reminder`, `schedule_tool`, `schedule_request`, `list_tasks`, `cancel_task` | safe ; `schedule_tool` prend l'autorisation de l'outil programmé |

**Sélection et presse-papiers** (demandé par l'utilisateur le 9 décembre 2026) : donner au modèle un texte désigné par l'utilisateur, pour « résume ça », « traduis la sélection », « envoie ce texte à Paul » (`get_selection` puis `compose_email`) :
- la sélection se lit par l'accessibilité (éléments de la fenêtre au premier plan qui ont du texte sélectionné : on sait alors où elle est et si elle est modifiable) ou, à défaut, par la sélection primaire de Wayland (`wl-paste --primary`) ; celle-ci reste après la désélection : quand la fenêtre est lisible, elle n'est retenue que si la fenêtre affiche ce texte (sinon c'est une ancienne sélection faite ailleurs) ; le presse-papiers par `wl-paste` (protocole de contrôle des données, disponible sous COSMIC) ; les programmes de `never_read` ne sont jamais lus ;
- texte seulement, 20 000 caractères au plus (au-delà, le début et un avertissement) ;
- la sélection est un geste volontaire, juste avant la demande : sans confirmation par défaut ; le presse-papiers peut contenir un mot de passe copié depuis un gestionnaire : confirmé par défaut, et refusé quand le gestionnaire le marque comme secret (`x-kde-passwordManagerHint`, utilisé par KeePassXC) ;
- un résultat long (traduction, résumé à garder) est **tapé à la place de la sélection** (`replace_selection`) ou **copié** (`copy_to_clipboard`) plutôt que lu à voix haute : le modèle propose, l'utilisateur choisit. Le remplacement passe par l'accessibilité quand la sélection tient dans un seul champ (vérifié), sinon au clavier, seulement si la fenêtre est revenue au premier plan et que la sélection n'a pas changé ; jamais dans un texte non modifiable (page web) ;
- des fichiers copiés dans le gestionnaire de fichiers sont donnés par leurs chemins ; une image est seulement signalée ;
- limite : les applications COSMIC (éditeur…) ne publient pas leur sélection, ni par l'accessibilité ni dans la sélection primaire : copier le texte, le presse-papiers est lu.

Les mails sont lus **dans les données locales de Thunderbird** (compte déjà configuré) : jamais d'identifiant ni de mot de passe à confier à l'assistant. Le vocabulaire de la dictée, les touches, le micro et les clés d'API ne sont volontairement pas réglables à la voix.

Autres idées, non décidées : luminosité, « ne pas déranger », Wi-Fi et Bluetooth, nettoyage du disque, surveillance du réseau avec notification de coupure.

### 6.8 Tâches différées et répétées

Le LLM met lui-même en place une tâche à partir d'une demande comme « rappelle-moi dans 10 minutes de sortir le linge » ou « préviens-moi à chaque nouveau mail » (conception validée le 8 décembre 2026). Tout ce qui peut se passer du modèle s'en passe :

| Sorte | Exemple | Exécution |
|---|---|---|
| **Rappel** | « À 17 h, dis-moi d'appeler le garage » | Une phrase annoncée ; ni modèle ni outil |
| **Outil différé ou répété** | « Dans 20 minutes, ferme Firefox », « préviens-moi quand Firefox se ferme » | Le modèle traduit une fois la demande en un appel d'outil figé, que l'application rejoue seule. Résultat annoncé à chaque fois, au premier changement, aux nouvelles lignes, ou quand il contient (ou ne contient plus) un texte. Une surveillance s'arrête après avoir prévenu, sauf si l'on veut être prévenu à chaque fois (« à chaque nouveau mail ») |
| **Demande rejouée** | « Dans une heure, résume la page ouverte » | Rejouée par le modèle ; au plus toutes les 15 minutes (quota gratuit) |

- Une répétition sans fin donnée s'arrête au bout de 8 heures (dit à la création) ; une vérification ne se répète pas plus d'une fois par minute ; une surveillance sans heure ni fréquence (« préviens-moi quand… ») vérifie chaque minute.
- **Autorisations** : une tâche répétée n'appelle que des outils en lecture seule ; une action unique différée est confirmée à la création si son niveau le demande, la question disant quand elle aura lieu, pour cet appel seulement ; un outil devenu interdit arrête la tâche. Chaque exécution va dans le journal.
- **Annonce** : notification tout de suite ; la voix attend la fin d'une dictée, d'une question ou d'une demande en cours. L'annonce entre aussi dans les échanges récents donnés au modèle (§6.6).
- Les tâches tournent dans l'application et sont **gardées après un redémarrage** (`~/.local/state/orapheo/tasks.json`) ; un rappel manqué pendant l'arrêt est dit au démarrage avec son heure prévue.
- Listées et annulées à la voix, et dans la fenêtre « Tâches programmées… » du menu de l'icône : chaque tâche racontée en entier (ce qu'elle fait et dit, quand, prochaine fois, fin, rattrapage, date de création, exécutions et dernière fois, échecs, dernier résultat d'une vérification ou d'une surveillance) ; on n'y fait que les annuler (une à une ou toutes, après confirmation).
- Le LLM s'en sert aussi pour lui-même : vérifier plus tard qu'une action lancée a donné le résultat prévu (téléchargement terminé, application démarrée), puis prévenir.

### 6.9 Macros [à décider]

Idée de l'utilisateur (8 décembre 2026) : « quand je dis "prépare le TP", tu crées le dossier, tu copies le modèle et tu ouvres le sujet ». La macro est définie à la voix, enregistrée, déclenchée par sa phrase, et on peut la lister, la modifier et la supprimer. Piste proposée : le LLM traduit une fois la consigne en une **séquence d'appels d'outils avec paramètres** (« prépare le TP 3 »), montrée pour validation, puis rejouée sans le modèle (rapide, reproductible, vérifiable) ; le modèle seulement pour la créer, la modifier ou si une étape échoue. Une étape à risque est confirmée comme d'habitude ; une étape qui échoue arrête la suite. Il faudra des outils pour créer un dossier et copier un fichier.

**Conditions** [décidé et écrit le 25 décembre 2026] : une macro peut contenir des étapes sous condition, entre des lignes `SI <question>`, `SINON` et `FIN SI`. Le modèle ne fait que répondre à la question (oui, non, impossible à vérifier) ; l'application écarte elle-même les étapes de l'autre branche. Si la condition ne peut pas être vérifiée, aucune des deux branches n'est faite et l'assistant le dit.

### 6.10 Chemins rapides [décidé le 11 décembre 2026 ; fait le 12 décembre]

Idée de l'utilisateur (9 décembre 2026) : les commandes fréquentes et sans ambiguïté (« verrouille l'écran », « ouvre le navigateur », « monte le son », « coupe le son », « quelle heure est-il ? ») sont reconnues **sur la machine** et exécutées **sans le modèle** : réponse quasi immédiate, aucune requête consommée sur le quota gratuit d'OpenRouter, fonctionnement hors ligne.

Relevé du journal (12 décembre 2026, 773 demandes dites, surtout des essais) : environ 20 % auraient pu s'en passer, mais une même commande se dit de nombreuses façons (« ouvre le dossier documents » sous une quinzaine de formes) : une liste de phrases exactes en prend 7 %, des phrases à un trou (dossier, application, fenêtre) environ 20 %.

Décidé :
- **liste fournie** (`i18n/`, `quick_phrases`), non modifiable : l'heure et la date (répondues sur place), verrouiller l'écran, le son (couper, remettre, monter, baisser), la mise en veille, **ouvrir un dossier**, **lancer une application**, **fermer une application** ; chaque phrase a ses variantes (infinitif, « -moi », « m'ouvrir »), les entrées (« est-ce que tu peux », « peux-tu ») et politesses (« s'il te plaît », « Jason, ») sont ignorées ; désactivable (`[llm] quick_paths`) ;
- **seule une phrase reconnue en entier** prend le chemin rapide, et seulement si ce qu'elle nomme est trouvé **sans doute sur la machine** : une application qui correspond bien et seule (« ouvre LibreOffice » : Writer, Calc ou Impress ? le modèle), un dossier standard ou directement dans le dossier personnel, que le dossier ouvert juste avant ne contient pas sous ce nom, un nom qui n'est pas à la fois une application et un dossier (« ouvre Documents »), la seule fenêtre d'une application à fermer ; un trou contenant « sur », « avec », « dans », « et », « ce »… (« ouvre Firefox sur la météo », « ferme Writer dans 10 minutes ») ou un nombre va au modèle ; dans le doute, le modèle ;
- mêmes autorisations (celles du premier modèle de la liste), confirmations, journal (« chemin rapide » à la place du modèle) et compte rendu que par le modèle ; l'échange entre dans les échanges récents (§6.6), pour qu'une suite (« et va sur le site de la météo ») soit comprise ; si le premier appel échoue sans rien avoir fait, la demande va au modèle ;
- réponse courte dite (« Je lance Firefox. », « Il est 22 h 05. ») ; listés dans l'aide-mémoire (« Commandes rapides ») ;
- **commandes rapides de l'utilisateur** (écrites le 12 décembre 2026) : « retiens ça comme commande rapide (sous le nom X) » d'après les appels réellement faits par la demande précédente, ou décrites (« quand je dis X, fais directement … ») et traduites une fois par le modèle (outil `save_quick_command`) ; la question de confirmation lit les étapes en clair, construites d'après les appels ; seulement des appels figés : d'une demande, les appels réussis qui changent quelque chose, les lectures qui n'ont servi qu'à trouver un nom laissées de côté (`list_windows` avant de fermer, `search_files` avant d'ouvrir), la dernière gardée si c'est une lecture (son résultat est la réponse) ; `act` (élément numéroté d'une lecture) et `dictate` refusés : c'est alors une macro (§6.9) ; nom refusé s'il est déjà celui d'une macro, ou « oui », « non », « annule » ; reconnues avant la liste fournie, par leur phrase entière (entrées et politesses ignorées) ; un appel en échec est dit (le modèle ne saurait pas ce que veut dire la phrase) ; listées et supprimées à la voix avec les macros (`list_macros`, `delete_macro`), dans l'aide-mémoire, et dans l'onglet « Commandes rapides » de la fenêtre des macros (phrase modifiable, étapes montrées en clair seulement, suppression) ; fichier `quick.toml` à côté de `macros.toml`.

### 6.11 Catalogue d'applications pilotées [vision de l'utilisateur, précisée le 16 décembre 2026]

**Principe.** L'assistant pilote les logiciels par l'**accessibilité** (§6.5) : c'est la voie générale, qui marche avec les petits modèles et sans délai. La vision est écartée : la plupart des petits modèles ne lisent pas les images, et elle est lente. De plus en plus de logiciels exposent **leur propre serveur MCP** (souvent une extension qui tourne dans l'application). Ses outils pilotent le logiciel bien plus sûrement que ses fenêtres : lire tout un document, corriger en suivi des modifications, exporter… L'assistant tient donc un **catalogue de logiciels pilotables par leurs outils**. **Agrandir ce catalogue est le travail de long terme du projet.**

**Le catalogue.**
- Chaque fiche est essayée par nous : version du serveur fixée, outils retenus (ceux qui lisent seulement, ceux qui modifient), conseils donnés au modèle, installation guidée. Les fiches sont dans le code (`catalog.py`, `connectors.py`), pas dans la configuration, pour suivre nos mises à jour.
- **Ne sont recommandés que des logiciels libres**, et des serveurs libres. Rien de ces serveurs n'est livré avec l'assistant : ils sont téléchargés depuis leur source, à la version essayée.
- Fiches actuelles : **LibreOffice Writer, Calc et Impress** (extension Nelson MCP, MPL-2.0), **GIMP** (gimp3-mcp, GPL-3.0), **WordCraft** (serveur livré avec l'application, Apache-2.0).

**Présentation : l'onglet « Applications pilotées »** de la fenêtre de configuration.
- **Tout le catalogue est affiché**, que les logiciels soient installés ou non :
  - **installé** : son serveur peut être ajouté (installation guidée, puis accord de l'utilisateur, §6.2) ;
  - **déjà ajouté** : son état est affiché (approuvé, en attente, ce qu'il faut faire dans l'application) ;
  - **absent de la machine** : la fiche est **grisée**, avec ce que le logiciel apporte et où l'installer. Le catalogue incite ainsi à **installer et utiliser les logiciels recommandés**.
- Une seconde partie liste les **serveurs ajoutés par l'utilisateur**, inconnus du catalogue, par un bloc JSON collé (Blender, par exemple). Ils sont soumis au même accord.
- Le modèle n'est informé que des logiciels **installés**. Il sait seulement qu'un logiciel installé mais pas encore ajouté peut l'être, et le dit à l'utilisateur au lieu de passer par ses fenêtres.

**Cas particulier : WordCraft.** WordCraft n'est pas lisible par l'accessibilité (le texte de ses documents n'est pas publié), mais son serveur est livré avec lui. Il n'a pas de bouton « Ajouter » : il se choisit comme **traitement de texte** (onglet « Bureau »), et son serveur est trouvé là où l'application est installée. Il figure au catalogue comme les autres, avec cette différence.

**Plateformes.** Linux (paquets natifs des distributions) et Windows. Les logiciels installés en **Flatpak** ne sont pas visés (décision du 16 décembre 2026) : les distributions fournissent ces logiciels en paquets natifs.

### 6.12 Travaux confiés à Claude Code [décidé et fait le 25 décembre 2026]

L'assistant n'essaie pas de programmer lui-même un gros travail : il le confie au Claude Code de l'utilisateur (`agent/delegate.py`), qui travaille seul en arrière-plan dans le dossier d'un projet, et il en annonce la fin à voix haute.

- **Désactivé par défaut** ; mode automatique (Claude Code juge ses actions) ou « fichiers seulement ».
- **Toujours demandé avant**, avec le dossier et le travail, même à un modèle autorisé à tout ; jamais programmé d'avance.
- Personne ne répond à Claude Code pendant le travail : ce qui demanderait un accord est refusé ; une décision à prendre arrête le travail, la question est dite, et la réponse le poursuit.
- Ni commit, ni push, ni serveurs d'outils de l'utilisateur (messagerie, Drive…) ; réglages du dossier ignorés tant que l'utilisateur ne lui a pas fait confiance dans Claude Code.
- Un travail à la fois ; quitter l'assistant l'arrête, ce qui est dit au démarrage suivant.

## 7. Interface

- **Icône dans la barre système** (SNI, compatible COSMIC), dont l'aspect reflète l'état (§4.2), avec un menu : état, dictée et commandes actives / en pause, mode de ponctuation, mains libres, réponses à voix haute, nouvelle conversation, tâches programmées (une entrée par tâche, annuler, tout annuler), journal des actions, configuration, relancer (après une erreur), quitter.
  - **Bureau sans zone de notification** : sous GNOME, Orapheo propose au lancement l'extension AppIndicator, installée par GNOME après accord (« Ne plus demander » respecté). Partout, lancer Orapheo alors qu'il tourne ouvre sa configuration, qui permet aussi de le quitter.
- **Fenêtre de configuration** (PySide6), en onglets : Dictée (langue, ponctuation, typographie, vocabulaire), Transcription (moteur local ou cloud, modèle, clé), Écoute (micro, touches, mains libres, prénom, enregistrement de la voix, délais de fin de phrase, petit son), Commandes vocales (adresse, modèles dans l'ordre, clé, échanges, voix, phrase d'attente), Autorisations (profils par modèle, réglages par catégorie et par outil), Bureau (lecture des fenêtres, programmes jamais lus, applications par usage et recommandées), Applications pilotées (catalogue des logiciels pilotés par leurs outils, installés ou grisés, et serveurs ajoutés par l'utilisateur, §6.11). Les clés d'API sont enregistrées dans des fichiers privés ; le fichier de configuration garde ses commentaires et n'enregistre que ce qui diffère des valeurs par défaut.
- **Tester le micro et la voix** (demandé par l'utilisateur le 9 décembre 2026) : aujourd'hui, rien ne dit si le micro choisi est le bon ni si son niveau convient, et il faut passer une commande pour entendre une voix.
  - Onglet « Écoute », bouton **« Tester le micro »** : un **vumètre** montre en direct le niveau du micro choisi (sans le reste de la chaîne), avec le niveau du bruit de la pièce, une zone conseillée pour la voix, un signal de saturation (niveaux mesurés sans le décalage continu que certains micros ajoutent) et un message clair (« aucun son reçu : mauvais micro ou micro coupé », « niveau trop faible : rapprochez-vous ou montez le gain », « saturation »). Changer de micro dans la liste relance le test. Une courte phrase dite pendant le test peut être réécoutée, et transcrite par le moteur choisi pour juger de la qualité. Le réglage du gain reste celui du système (lien ou indication), l'assistant ne le modifie pas.
  - Onglet « Commandes vocales », bouton **« Tester la voix »** : la voix choisie dans la liste (locale ou en ligne, avant même d'enregistrer) lit une phrase type, préparée pour l'oral comme une vraie réponse (heure, nombre, nom de fichier) ; une erreur (clé, réseau, quota) est affichée sur place.
- **Aide-mémoire des commandes** **[fait, validé le 10 décembre 2026]** (demandé le 8 décembre 2026, précisé le 9) : entrée « Aide-mémoire… » du menu de l'icône, aussi à la voix (« qu'est-ce que je peux te dire ? ») ; fenêtre en sections :
  - **commandes mains libres** et mots-clés (§4.3) avec le prénom choisi : dictée, fin, édition, ponctuation, « laisse tomber », arrêter et reprendre l'écoute, oui / non ;
  - **touches** configurées (dictée, double appui, commandes) ;
  - **ce que l'assistant sait faire**, par catégorie d'outils (§6.7), avec **des exemples de demandes** (« cherche les PDF reçus cette semaine », « rappelle-moi dans 10 minutes… », « préviens-moi à chaque nouveau mail ») ; les outils interdits au modèle en cours n'y figurent pas ;
  - les chemins rapides et les macros (§6.9, §6.10), une fois faits.

  Construite à partir des listes du code (`i18n/`, descriptions des outils) pour rester à jour.

  Une ligne par commande, avec quelques mots d'explication seulement (ces aides sont rarement lues), et un champ de recherche. **Aide à la voix, sans le modèle** : « aide », « qu'est-ce que je peux te dire ? » ouvrent la fenêtre ; « comment faire pour… », « quelle est la commande pour… » suivis d'une commande de l'assistant font lire la phrase à dire, **même pendant une dictée mains libres** (« Jason, comment j'arrête la dictée ? », non tapé, aucune fenêtre ouverte). Une question sur autre chose va au modèle, qui connaît ces commandes et répond par la phrase à dire **sans agir** (« comment faire pour monter le son ? » ne monte pas le son), puis propose de le faire.
- **Fenêtre du journal** des actions.
- **Fenêtre de confirmation** pour les actions à valider (Autoriser, Pour la session, Refuser ; refus par défaut).
- **Notifications** : réponse et compte rendu, « Je réfléchis… », annonces des tâches, erreurs.
- Thème clair ou sombre du système suivi, y compris en cours d'exécution.
- Ligne de commande : `orapheo tray`, `orapheo run` (terminal), `orapheo ask "…"`, `orapheo say "…"`, `orapheo journal`, `orapheo stats`, `orapheo voice`, `orapheo setup`, `orapheo transcribe`.

## 8. Architecture logicielle

**Un seul outil**, avec un cœur commun et des adaptateurs par plateforme (plutôt que deux outils séparés, ce qui doublerait la maintenance) :

```
src/orapheo/
  audio/          capture du micro (sounddevice / PortAudio), micro gardé ouvert, chien de garde, petits sons
  wake/           veille : Silero au fil de l'eau, prénom (voix de l'utilisateur, transcription), fin de phrase (Smart Turn)
  stt/            moteurs de transcription (faster-whisper local, API cloud), bibliothèques CUDA
  dictation/      service commun (touches, veille, agent, voix), post-traitement, dictée en flux, diagnostic
  agent/          client MCP, LLM, autorisations, confirmations, journal, conversation, tâches programmées, réglages à la voix
  tts/            retour vocal (Pocket TTS), mise en forme pour l'oral
  desktop/        accessibilité (AT-SPI2 par D-Bus), fenêtres Wayland, applications et applications recommandées
  i18n/           règles par langue : ponctuation, mots-clés, fins de phrase
  ui/             barre système, configuration, journal, confirmations, notifications, enregistrement de la voix
  platform/       adaptateurs : une interface, une implémentation par OS
    ptt             Linux : evdev (appui maintenu, double appui)      │ Windows : à faire
    text_input      Linux : uinput (+ disposition XKB) / wtype       │ Windows : SendInput
  mcp_servers/    web, files, apps, system, processes, session, desktop, mail
  mork.py, mailstore.py   lecture des index de Thunderbird (format Mork)
```

Les interfaces de plateforme (raccourci, saisie) sont définies dès le départ ; seules les implémentations Linux sont réalisées. Le cœur ne doit pas dépendre de spécificités Linux (chemins en dur, D-Bus…) ; les serveurs d'outils système, de bureau et de session sont propres à Linux et auront leurs équivalents Windows.

## 9. Langage et technologies

**Python + PySide6 (Qt)** (décidé), projet géré avec uv.
- Transcription : `faster-whisper` (CTranslate2) ; détection de voix : Silero VAD (fourni avec faster-whisper) ; fin de phrase : Smart Turn v3.2 (onnxruntime) ; reconnaissance du prénom : encodeur de Whisper base réécrit en numpy (sans PyTorch) ; synthèse vocale : Pocket TTS (PyTorch version processeur).
- SDK MCP officiel en Python (2.x) ; accessibilité par jeepney (D-Bus, MIT) ; protocoles Wayland en Python pur ; psutil (BSD, portable vers Windows) ; evdev ; tomlkit.
- Qt offre une interface de bonne qualité, multiplateforme, avec gestion de la barre système.
- Mise en forme des nombres pour la voix écrite à la main (num2words est sous LGPL).

## 10. Distribution

- **Linux, aujourd'hui** : `uv tool install '.[cuda,tts]'` puis `orapheo setup` (lanceur dans le menu, icône, démarrage avec la session, vérification du clavier, de `/dev/uinput`, du micro et du GPU, avec les instructions si nécessaire) ; une seule instance à la fois. Un kit d'installation pour un autre PC (archive, `install.sh` pour dnf ou apt) a été validé sur un second PC Fedora.
- **Linux, ensuite** : Flatpak ou AppImage (version processeur ou cloud, sans GPU).
- **Windows** : `.exe` produit avec PyInstaller ou Nuitka.
- **Modèles non inclus** dans le paquet : téléchargés au premier lancement, versions figées (Whisper, Smart Turn, encodeur de Whisper base, voix).
- **Assistant de premier lancement** **[à faire]** (précisé le 9 décembre 2026) : une suite de pages (« wizard ») ouverte au premier lancement, et plus tard depuis le menu :
  1. vérification des dépendances système (clavier virtuel, `/dev/uinput`, carte graphique, bibliothèques CUDA), avec les commandes à lancer ;
  2. langue, puis micro avec son test (vumètre, §7) ;
  3. transcription : moteur et modèle (téléchargement suivi) ;
  4. voix des réponses, avec son test ; clé OpenRouter (lien pour en créer une) et modèle ;
  5. prénom et enregistrement de la voix pour le réveil ; mains libres activé ou non ;
  6. premiers essais guidés : une dictée, une commande, avec l'aide-mémoire.

  **Une voix accompagne l'assistant** : dès que la synthèse locale est chargée (Pocket TTS, sans réseau), chaque page est expliquée à voix haute en quelques phrases (ce que fait l'assistant, à quoi sert l'étape), ce qui fait aussi entendre la voix ; un bouton la coupe, et tout reste écrit sur la page. Chaque étape peut être passée (valeurs par défaut) et reprise plus tard.

## 11. Déroulé

1. **Spécifications** : fonctionnalités, liste des outils, choix du langage. ✅
2. **Dictée en push-to-talk** : qualité en français, saisie sous Wayland, ponctuation dictée, robustesse face aux silences ; validation en usage réel (en cours).
3. **LLM et outils** : client MCP, serveurs d'outils, autorisations par modèle, journal, lecture des fenêtres ; version opérationnelle, avec en cours : bench des modèles sur tous les outils, macros, chemins rapides (liste fournie validée ; commandes rapides de l'utilisateur à essayer).
4. **Mode mains libres** : prénom, fin de phrase, mots-clés, validation vocale, retour vocal, dictée en flux ; reste l'aide-mémoire des commandes.
   À faire aussi (interface et installation) : tests du micro et de la voix, assistant de premier lancement.
5. **Portage Windows** : adaptateurs de plateforme, outils système Windows, distribution.

## 12. Questions ouvertes

- **Macros** (§6.9) : séquence figée ou consigne rejouée par le modèle ; confirmation des actions à risque à l'enregistrement ou à chaque fois.
- **Hallucinations en dictée mains libres** : filtre à régler sur des exemples réels (toux, « hmm »).
- **Dictionnaire de mots-clés** : à compléter avec l'usage (fins naturelles : « merci » sera retiré si Whisper l'invente sur des silences).
- **Prénom** : « Jason » par défaut (« Poséidon », « Orphéus » en choix secondaires) ; chacun peut choisir le sien, l'empreinte de voix est propre à chaque prénom.
- **Nom** [décidé le 19 décembre 2026] : le projet s'appellera **Orapheo** (renommage à faire, voir PLAN.md, « Décisions transverses »).
- **Licence** [décidé le 19 décembre 2026] : **AGPL-3.0-or-later** (fichier `LICENSE`), logiciel libre sans version commerciale. L'AGPL couvre aussi l'usage en service en ligne, ce qui protège le futur serveur européen (§3). L'extension VS Code reste sous MIT. Règle absolue maintenue : aucune dépendance, aucun modèle ni aucune voix à usage non commercial. Règles levées, car posées pour garder la porte commerciale ouverte : le copyleft chargé dans le processus est désormais possible s'il est compatible avec l'AGPL (Piper, GPL-3.0, par exemple) ; une signature des contributions (DCO) suffit, sans accord de contribution (CLA).

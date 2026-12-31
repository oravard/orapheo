# Assistant de premier lancement — plan détaillé

Plan écrit et validé par l'utilisateur le 26 décembre 2026. Avancement : §8. Suivi général : PLAN.md, étape 4.

Pour éviter la confusion, ce document appelle **guide** la fenêtre de premier lancement, et **Orapheo** l'assistant vocal.

## 1. L'idée

Le guide **parle**. L'utilisateur lit rarement ce qui est écrit ; il écoute plus volontiers. Le guide explique donc chaque page à voix haute, et l'utilisateur configure Orapheo en l'écoutant.

Trois règles en découlent :

1. **Le son d'abord.** Tant que l'utilisateur n'entend rien, le guide ne peut rien expliquer.
2. **Chaque page ne s'appuie que sur ce qui a déjà été vérifié.** On ne teste pas une commande vocale avant le micro et la transcription.
3. **Du plus important au moins important.** On peut s'arrêter en route : ce qui est déjà réglé fonctionne.

Et une règle de fond, décidée par l'utilisateur : **à chaque fonction, le choix entre l'ordinateur et OpenRouter**, car Orapheo doit laisser l'utilisateur décider où vont ses données.

- Choix « sur cet ordinateur » : le guide vérifie que ça marche **et** que c'est assez rapide, et le dit.
- Choix « OpenRouter » : le guide dit ce que la clé apporte et ce qui est envoyé, sans insister.
- Tout modèle à télécharger a son indicateur d'avancement.

## 2. La succession des pages

| N° | Page | Ce que fait l'utilisateur | S'appuie sur | Ce qui marche ensuite |
|---|---|---|---|---|
| 1 | **Bienvenue et son** | confirme qu'il entend la voix, vérifie la langue | rien | le guide peut parler |
| 2 | **Voix de l'ordinateur** | écoute une phrase fabriquée sur son PC | 1 | le guide peut tout dire |
| 3 | **Choix de la voix** | garde cette voix, ou en essaie d'autres en ligne | 1, 2 | la voix d'Orapheo est choisie |
| 4 | **Micro** | parle, voit le niveau, se réécoute | 1 | Orapheo entend |
| 5 | **Transcription** | dit une phrase, la voit écrite | 4 | Orapheo comprend les mots |
| 6 | **Dictée** | tient une touche et dicte | 5 | **premier usage réel**, sans compte |
| 7 | **Commandes** | pose une question, puis demande une action | 3, 5 | Orapheo répond et agit |
| 8 | **Ce qu'Orapheo voit et fait** | choisit ce qu'il autorise | 7 | les fenêtres peuvent être lues |
| 9 | **Mains libres** | choisit un prénom, l'enregistre, l'essaie | 4, 5, 7 | plus besoin du clavier |
| 10 | **Petites questions et fin** | répond par oui ou par non, à la voix | tout | réglages de confort |

Les pages 1 à 6 forment l'**essentiel** : à la fin de la page 6, Orapheo sert déjà, sans compte ni clé. Le guide le dit et propose de continuer ou de s'arrêter là.

### Pourquoi cet ordre

- **La clé OpenRouter apparaît à la page 3, mais n'y est pas obligatoire.** Créer un compte est l'étape où l'on risque le plus d'abandonner, et l'utilisateur n'a encore rien vu fonctionner. « Garder cette voix » reste donc le bouton principal. Celui qui a passé la clé la retrouve à la page 7, où elle devient nécessaire.
- **La dictée passe avant les commandes** : elle marche sans compte et donne une première réussite.
- **Le mains libres vient tard** : il dépend des commandes, et l'enregistrement du prénom est l'étape la plus longue.
- **Les vérifications techniques n'ont pas de page à elles** (accès au clavier, carte graphique…). Le guide les fait en silence et n'en parle que si quelque chose manque, sur la page concernée. Exception : ce qui oblige à fermer la session est dit dès la page 1, pour ne pas interrompre l'utilisateur à mi-chemin.

## 3. Comment le guide parle

- **Pages 1 et 2 : des phrases enregistrées à l'avance**, livrées avec Orapheo. La voix de l'ordinateur doit d'abord être téléchargée (environ 230 Mo) ; sans enregistrement, le guide serait muet au moment où il demande « m'entendez-vous ? ». Elles sont lues par la même voix, Estelle, comme l'échantillon qui mesure déjà la vitesse de transcription.
- **À partir de la page 3 : la voix de l'ordinateur**, puis la voix choisie. Si une voix en ligne échoue, celle de l'ordinateur prend le relais (déjà le cas pour les réponses).
- **Deux à quatre phrases courtes par page** : à quoi sert l'étape, puis quoi faire. Les détails restent derrière un bouton « En savoir plus », lui aussi lu à voix haute.
- **Ce qui est dit est aussi affiché**, comme un sous-titre : pour qui n'entend pas, a coupé le son ou se trouve dans un lieu public.
- **Boutons toujours présents** : « Répéter », « Couper la voix », « Passer », « Retour », « Suivant ». Avancer coupe la phrase en cours.
- **Le guide réagit** au lieu de réciter : « Je vous entends bien », « C'est un peu faible, rapprochez-vous du micro ».
- **Le guide se tait quand le micro enregistre**, sinon il s'entendrait lui-même.

## 4. Les pages en détail

Les phrases ci-dessous sont des brouillons, à relire à l'oreille.

### Page 1 — Bienvenue et son

- **Avant l'affichage** : langue du système (français, sinon anglais). Les téléchargements (§5) commencent après les premières phrases, le temps de changer de langue.
- **Dit** (enregistré) : « Bonjour, je suis Orapheo. Je vais vous guider à voix haute. Si vous m'entendez, cliquez sur "Oui, j'entends". »
- **À l'écran** : « Oui, j'entends », « Je n'entends rien », le choix de la langue, la taille totale des téléchargements.
- **Si rien ne s'entend** : liste des sorties audio ; en choisir une rejoue la phrase aussitôt. Conseils courts (volume, casque branché). Toujours rien : « Continuer sans la voix », et le guide reste écrit.
- **Changer de langue** relance la page dans l'autre langue.
- **Enregistre** : langue, sortie audio.

### Page 2 — Voix de l'ordinateur

- **Dit pendant le téléchargement** (enregistré) : une présentation d'une trentaine de secondes. « Je sais faire trois choses : écrire ce que vous dictez, répondre à vos questions, et agir dans vos applications. » L'attente devient utile.
- **Dit à la fin de la présentation** : « Ce que vous entendez là, ce sont des phrases enregistrées à l'avance, comme sur un disque. Pendant ce temps, votre ordinateur se prépare à parler lui-même. »
- **Puis** la voix de l'ordinateur prend la parole : « Maintenant, ce n'est plus un enregistrement : votre ordinateur lit un texte à voix haute. Il peut donc dire n'importe quelle phrase, et c'est ainsi que je vous répondrai. »
- **Une case pour l'essayer** (idée de l'utilisateur, 27 décembre 2026) : on y tape une phrase, « Lire ma phrase » ou Entrée, et l'ordinateur la dit. C'est ce qui montre la différence avec un enregistrement ; « vraie voix » ne se comprenait pas.
- **À l'écran** : progression, puis la case, « Continuer », « J'entends mal ».
- **En cas d'échec** : la raison en une phrase, « Réessayer », ou continuer par écrit. Une voix en ligne reste possible à la page 3.

### Page 3 — Choix de la voix

- **Dit** : « Vous pouvez garder cette voix. D'autres, plus naturelles, existent en ligne : gratuites, mais elles demandent un compte OpenRouter, et mes réponses leur sont envoyées pour être lues. »
- **À l'écran** : « Garder cette voix » (bouton principal) et « Essayer les voix en ligne ».
- **Voix en ligne** :
  1. « Se connecter à OpenRouter » ouvre le navigateur ; l'utilisateur accepte, et Orapheo reçoit la clé tout seul. Coller une clé existante reste possible.
  2. Liste des voix, chacune avec un bouton d'écoute.
  3. Le guide continue avec la voix choisie.
- **Vitesse** : la page 2 a déjà mesuré la voix de l'ordinateur ; si elle est trop lente, la page 3 le rappelle et conseille une voix en ligne.
- **Dit après la connexion** : « Cette même clé me servira aussi à comprendre vos commandes. »
- **Azure** : derrière « Autre service », avec sa région et sa clé. À réserver à ceux qui ont déjà un compte Azure.
- **Langues** : en français, Estelle est la seule voix de l'ordinateur sans accent anglais. Le choix local ne sert donc guère qu'en anglais.
- **Enregistre** : voix, clé éventuelle.

### Page 4 — Micro

- **Dit** : « Maintenant, à vous de parler. Dites quelques mots, et regardez la barre bouger. »
- **À l'écran** : liste des micros, barre de niveau avec sa zone verte (déjà écrite), puis « Enregistrer une phrase » et réécoute.
- **Choix du micro** : celui du système. S'il ne reçoit rien, le guide propose d'écouter les autres et montre celui qui réagit.
- **Réactions dites** : aucun son, trop faible, trop fort, pièce bruyante, « Je vous entends bien ».
- **Enregistre** : micro.

### Page 5 — Transcription

- **Choix automatique**, l'utilisateur n'a rien à savoir des modèles :
  - carte NVIDIA utilisable : grand modèle (1,6 Go) ;
  - carte trop petite, ou pas de carte : petit modèle (490 Mo) ;
  - la vitesse est mesurée et dite ; un service en ligne est toujours proposé à côté, et conseillé si l'ordinateur est trop lent, en disant que le son des dictées lui est alors envoyé.
- **Dit** : « Dites une phrase, comme : demain, je dois appeler le dentiste à dix heures. Je vais l'écrire. »
- **À l'écran** : le texte compris, « C'est bien ça », « Ce n'est pas ça », « Dire une autre phrase ».
- **Une phrase à soi** : la première est donnée par le guide, la relire ne prouve donc pas grand-chose ; il propose ensuite d'en dire une autre, « que je ne connais pas », autant de fois qu'on veut.
- **Si le résultat est mauvais** : le guide renvoie d'abord au micro (page 4), cause la plus fréquente, puis propose un autre modèle.
- **Enregistre** : moteur et modèle.

### Page 6 — Dictée

- **Vérifié avant** : lecture du clavier et clavier virtuel. S'il manque quelque chose, le guide donne la commande à lancer, avec un bouton « Copier ».
- **Dit** : « Tenez la touche Contrôle de droite, parlez, puis relâchez. »
- **À l'écran** : un clavier dessiné avec la touche en couleur, qui s'allume à l'appui, et une zone de texte où la phrase s'écrit. Si l'appui n'est pas vu, ou si la touche manque : « Choisir une autre touche ».
- **Une question ici, car elle change la première dictée** : la ponctuation. « Dites-vous "virgule" et "point", ou dois-je les mettre seul ? »
- **Ensuite** : « Essayez dans une vraie application. » Un bouton ouvre l'éditeur de texte.
- **Fin de l'essentiel** : « Vous pouvez déjà dicter partout. On continue avec les commandes ? » Boutons « Continuer » et « Plus tard ».
- **Enregistre** : touche, ponctuation.

### Page 7 — Commandes

- **Si la clé manque** : même connexion OpenRouter qu'à la page 3. Sans clé, la page se passe, et le guide saute les pages 8 et 9.
- **Sur cet ordinateur ?** Possible avec Ollama, jamais essayé avec Orapheo : il faut un modèle capable d'appeler des outils, et il ne tient pas à côté de la transcription sur une carte de 8 Go. À mesurer avant de le proposer ici ; en attendant, le guide dit franchement que cette fonction passe par un service en ligne.
- **Dit avant le premier essai** : « Vos demandes, et ce qu'il faut pour y répondre, sont envoyés à un modèle en ligne. Vos dictées, elles, n'y vont pas. » À adapter si la transcription ou la traduction en ligne est choisie.
- **Dit aussi la limite** : avec les modèles gratuits, 50 appels par jour, ou 1 000 après 10 dollars de crédit acheté (chiffres du 26 décembre 2026). Une demande peut prendre plusieurs appels.
- **Trois essais, du plus simple au plus parlant** :
  1. tenir Majuscule de droite et demander « Quelle heure est-il ? » : réponse immédiate, sans le modèle ;
  2. une question qui passe par le modèle, pour vérifier la clé ;
  3. une action visible : « Ouvre le dossier Documents. »
- **En cas d'erreur** : clé refusée, quota atteint ou réseau absent sont distingués et dits simplement.
- **Enregistre** : clé, touche des commandes.

### Page 8 — Ce qu'Orapheo voit et fait

- **Dit** : « Pour agir dans une fenêtre, je dois pouvoir la lire. Son contenu est alors envoyé au modèle. À vous de décider. »
- **Choix** :
  - lire les fenêtres : non ; oui, en demandant chaque fois (conseillé, réglage actuel) ;
  - programmes jamais lus : les gestionnaires de mots de passe le sont déjà.
- **Démonstration sans risque, dans une fenêtre du guide** : Orapheo la lit, le cadre « Orapheo lit » apparaît, puis une question de confirmation. L'utilisateur apprend à répondre « oui » ou « non », et voit à quoi ressemble une demande d'accord.
- **GNOME** : les deux extensions déjà proposées aujourd'hui (icône, fenêtres ouvertes) le sont ici, et ne surgissent plus pendant le guide.
- **Enregistre** : lecture des fenêtres, confirmations.

### Page 9 — Mains libres

- **Dit** : « Vous pouvez aussi m'appeler par un prénom, sans toucher au clavier. Mon micro reste alors ouvert, mais la recherche du prénom se fait sur votre ordinateur. »
- **Étapes** : choisir le prénom ; l'enregistrer (parcours existant : près, à sa place, de loin, puis une phrase sans le prénom) ; l'essayer : « Appelez-moi, puis demandez l'heure. »
- **Consignes dites** au début de chaque prise, puis silence pendant l'enregistrement.
- **Facultatif** : « Pas maintenant » est aussi visible que « Essayer ».
- **Enregistre** : prénom, empreinte de la voix, mains libres activé ou non.

### Page 10 — Petites questions et fin

Tout fonctionne : le guide devient une **conversation**. Il pose une question courte, l'utilisateur répond « oui » ou « non » à la voix (ou clique). « Ça suffit » arrête tout.

1. Dois-je démarrer avec votre session ?
2. Vos mails : Gmail dans le navigateur, ou Thunderbird ?
3. Quel navigateur utiliser ? (seulement s'il y en a plusieurs)
4. J'ai trouvé LibreOffice, GIMP… Voulez-vous que je les pilote ? (seulement ce qui est installé)
5. Dois-je refermer ce que j'ouvre pour une recherche ?
6. Dois-je chercher les nouvelles versions ?

**Fin** : résumé de ce qui est réglé et de ce qui a été passé, trois exemples à essayer, et « Pour tout le reste, demandez-moi : qu'est-ce que je peux te dire ? ».

## 5. Les téléchargements, pendant que le guide parle

Aujourd'hui, environ 2 Go arrivent au premier lancement sans que rien ne l'explique. Le guide les commence dès la page 1, dans l'ordre où ils servent (pour l'instant la voix, puis la transcription, l'une après l'autre) :

| Ordre | Élément | Taille | Nécessaire à la page |
|---|---|---|---|
| 1 | Voix de l'ordinateur | 230 Mo | 2 |
| 2 | Transcription (selon la carte graphique) | 1,6 Go ou 490 Mo | 5 |
| 3 | Fin de phrase | 9 Mo | 9 |
| 4 | Reconnaissance du prénom | 290 Mo | 9 |

- Une petite barre en bas du guide montre l'avancement sans gêner.
- Si l'utilisateur va plus vite que le téléchargement, la page 5 dit combien il reste et propose de régler les pages 3 et 4 en attendant.
- ⬜ La page 1 affiche la taille totale et permet de reporter (connexion par téléphone) : pas encore écrit, les téléchargements partent sans demander.
- Un téléchargement interrompu recommence au lancement suivant ; les fichiers déjà complets sont gardés (vérifié : un fichier coupé repart de zéro).

## 6. Les parcours particuliers

| Situation | Ce que fait le guide |
|---|---|
| Aucun son | reste écrit, passe les pages 2 et 3 |
| Pas d'Internet | le dit à la page 1 ; rien ne peut être téléchargé, il propose de reprendre plus tard |
| Aucun micro | le dit à la page 4 et s'arrête là : tout le reste en dépend |
| Pas de carte NVIDIA | petit modèle, vitesse mesurée, service en ligne proposé si c'est trop lent |
| Pas de compte OpenRouter | pages 1 à 6, puis fin ; la page 7 attend dans le menu |
| Session à rouvrir (accès au clavier) | le dit à la page 1, et reprend ensuite au même endroit |
| Fenêtre fermée en cours de route | ce qui est réglé est gardé ; reprise proposée au lancement suivant |

**Quand s'ouvre-t-il ?** Au premier lancement seulement, jamais après une mise à jour chez un utilisateur existant. Ensuite, depuis le menu de l'icône : « Guide de démarrage… », en entier ou à une page choisie.

## 7. Ce qui existe et ce qui manque

| Déjà écrit, à réutiliser | À écrire |
|---|---|
| test du micro : niveau, réécoute, transcription | la fenêtre du guide et l'enchaînement des pages |
| test d'une voix, locale ou en ligne | les phrases, en français et en anglais, et le script qui enregistre celles des pages 1 et 2 |
| relais par la voix locale | le choix de la sortie audio (aujourd'hui dans le fichier de réglages seulement) |
| détection de la carte graphique et mesure de vitesse | le suivi des téléchargements |
| enregistrement du prénom | la connexion à OpenRouter en un clic |
| vérification du système | la reprise à la page où l'on s'est arrêté |
| réponses « oui » / « non » à la voix | les petites questions de la page 10 |
| extensions GNOME | la démonstration de la page 8 |

Deux points techniques à respecter :

- Le guide s'ouvre **avant** le démarrage normal d'Orapheo, qui n'est lancé qu'à la page 6 avec les réglages déjà faits. Sinon, les deux se disputeraient le micro et les téléchargements.
- Le modèle de voix et celui de transcription, chargés par le guide, sont **repris** par Orapheo et non chargés deux fois.

## 8. Ordre de développement

Chaque étape s'essaie seule, avec un dossier de réglages à part : les vrais réglages ne sont pas touchés.

1. ✅ **Le guide parle** : pages 1 et 2 écrites le 26 décembre 2026, premier essai par l'utilisateur le 27 décembre 2026, deux corrections demandées, écrites et **validées par l'utilisateur** le même jour :
   - différence entre phrases enregistrées et voix fabriquée incompréhensible → textes réécrits, et une case où taper une phrase à faire lire ;
   - voix anglaise « Javert » bien trop rocailleuse → « Anna » (corpus VCTK, CC BY 4.0, crédit dans `wizard/sounds/LICENSES.txt`) ;
   - code : `ui/wizard.py` (fenêtre), `wizard/` (textes, voix, téléchargement, reprise), commande `orapheo wizard` ;
   - 14 phrases enregistrées par langue : `scripts/record_wizard.py` fait jusqu'à trois prises et garde celle que Whisper comprend le mieux ; un test signale une phrase changée sans être réenregistrée ;
   - **essai sur un environnement neuf** : `uv run python scripts/try_wizard.py` (dossier `~/orapheo-essai-guide`, Python, réglages et modèles à part ; `--first`, `--again`, `--no-voice`, `--no-cache`, `--remove`) ;
   - sortie audio choisie par son nom : elle refusait la voix sous PipeWire (24 kHz, elle n'accepte que 48) ; corrigé pour toutes les réponses d'Orapheo, et une sortie débranchée ne rend plus muet (retour à celle du système) ;
   - vérifié en silence, avec le vrai téléchargement (227 Mo) dans un environnement neuf, sans Internet, et fermé en plein téléchargement ; pas essayé sous Windows ;
2. ✅ **Micro et transcription** : pages 4 et 5 écrites, essayées et **validées par l'utilisateur** le 27 décembre 2026 ; à sa demande, bouton « Dire une autre phrase » ajouté ensuite, validé aussi ; essai complet refait avec `--no-gpu` (petit modèle, sans carte graphique), validé :
   - code : `ui/wizard_hearing.py` (les deux pages), `ui/wizard_parts.py` (ce que toutes les pages partagent), `wizard/ear.py` (écoute, verdict, fin de phrase), `wizard/hearing.py` (choix du modèle, téléchargement, chargement, mesure) ;
   - le guide n'écoute que lorsqu'il s'est tu, et cesse d'écouter dès qu'il reparle ;
   - **micro** : un avis à la première pause après quelques mots ; chaque remarque dite une seule fois, puis seulement affichée ; micro muet ou personne d'entendu → tous les micros sont écoutés ensemble et celui qui entend le mieux est choisi ; les sorties audio, que PipeWire présente aussi comme des micros, sont écartées ;
   - **transcription** : grand modèle sur une carte NVIDIA récente d'au moins 3 Go, sinon petit modèle ; si la carte est trop pleine, modèle plus léger puis processeur ; « Ce n'est pas ça » propose de recommencer, de vérifier le micro, ou un modèle plus précis quand l'ordinateur est assez rapide ;
   - « c'est lent » se juge sur la phrase de l'utilisateur, pas sur la mesure faite pendant que l'ordinateur est occupé ;
   - le service en ligne est annoncé (« pourra être choisi plus tard ») mais pas encore proposé : il viendra avec la connexion à OpenRouter (étape 4) ;
   - vérifié en silence avec un faux micro et les vrais modèles, sur le processeur, en français et en anglais (téléchargement réel de 486 Mo) ; essayé par l'utilisateur avec un vrai micro ; **pas encore essayé** : Windows ;
   - `scripts/try_wizard.py --again` reprend le code du jour sans rien retélécharger (guide fermé d'abord).
3. 🔄 **Dictée** : ✅ page 6 écrite le 27 décembre 2026, essayée sur Jarvis et **validée par l'utilisateur** le 30 décembre 2026 :
   - code : `ui/wizard_dictation.py` (page, clavier dessiné, suivi du service), `wizard/dictation.py` (service réduit à la dictée, éditeur de texte) ;
   - le guide démarre la **vraie dictée d'Orapheo** (`DictationService`, sans commandes ni mains libres) avec le modèle qu'il a déjà chargé ; il se tait dès que la touche est tenue ;
   - ponctuation demandée d'abord, puis touche en couleur sur un clavier dessiné, qui s'allume à l'appui ; touche pas vue au bout de 20 s → liste des touches ; deux appuis trop courts → « gardez la touche enfoncée » ; texte compris mais pas arrivé dans la case → dit ;
   - accès au clavier manquant : commandes à copier, puis vérifiées par « C'est fait » ; autre Orapheo déjà lancé : le guide demande de le quitter, sinon tout s'écrirait deux fois ;
   - **relais** : une fois le guide fermé, Orapheo continue dans la zone de notification avec le même modèle de transcription (`tray.serve`), si une dictée a réussi ; sa voix est rechargée (reprise de celle du guide : plus tard) ;
   - la dictée en continu (double appui) est coupée dans le guide ;
   - l'essai (`try_wizard.py`) ne déplace plus que les dossiers d'Orapheo (`ORAPHEO_HOME`) : la disposition du clavier du bureau est lue au bon endroit ;
   - vérifié en silence avec un faux micro, un faux clavier et le vrai modèle, en français et en anglais ; essayé ensuite par l'utilisateur avec un vrai micro et la vraie touche ; **pas encore essayé** : Windows ;
   - ✅ **ouverture au premier lancement et depuis le menu**, écrite, essayée et **validée par l'utilisateur** le 31 décembre 2026 :
     - Orapheo ouvre le guide avant de démarrer quand il n'a jamais servi ici (aucun journal, aucune dictée ; le fichier de réglages ne compte pas, l'installateur Windows en écrit un) ; jamais après une mise à jour ;
     - fermé en cours de route : « Continuer le guide », « Démarrer Orapheo » (sans lui, il reste dans le menu) ou « Quitter » (reprise proposée au lancement suivant) ; aucune question après une dictée réussie ;
     - fermé pour rouvrir la session : reprend seul, à la même page ;
     - menu de l'icône : « Guide de démarrage… », refusé pendant une demande ; il part du début, une liste mène à l'étape voulue ; Orapheo s'arrête pendant ce temps et redémarre ensuite ; une transcription en ligne déjà choisie est gardée ;
     - un guide qui échoue n'empêche pas Orapheo de démarrer ;
     - essai : `uv run python scripts/try_wizard.py` lance maintenant Orapheo lui-même ; `--first` refait un premier lancement sans rien retélécharger, `--again` est le lancement suivant ; Orapheo doit être quitté avant ;
   - reste pour compléter l'essentiel : page « Plus tard / Continuer » quand la page 7 existera.
4. 🔄 **Compte et voix en ligne** : page 3 et connexion à OpenRouter écrites le 31 décembre 2026, ⬜ à essayer par l'utilisateur (accord réel dans le navigateur) :
   - code : `openrouter_account.py` (connexion, demandes gratuites restantes), `ui/wizard_voices.py` (page 3), `ui/openrouter.py` (bouton « Se connecter à OpenRouter… » de la configuration) ;
   - connexion en un clic : la page d'OpenRouter s'ouvre, l'accord revient à un petit serveur qui n'écoute que cet ordinateur, et la clé est échangée contre un secret qui n'a jamais quitté Orapheo ; ni le code ni la clé ne sont écrits dans les journaux ; coller une clé existante reste possible ;
   - **le guide garde la voix de l'ordinateur pour ses propres phrases**, même si une voix en ligne est choisie, sauf si l'ordinateur n'en a pas ou la fabrique trop lentement (écart avec le §4) : sans crédit, OpenRouter accorde 50 demandes gratuites par jour en tout, dont les commandes auront besoin ;
   - ⬜ à vérifier pendant l'essai : une phrase lue compte-t-elle dans ces 50 demandes ? La page affiche ce qui reste, et le recompte après chaque écoute ;
   - en anglais, « Garder cette voix » enregistre Anna, ajoutée à la liste des voix ; la voix de secours est celle que le guide a téléchargée ;
   - Azure : la page renvoie à la fenêtre de configuration, au lieu du bouton « Autre service » prévu ;
   - ⬜ reste : la transcription en ligne, annoncée à la page 5.
5. ⬜ **Commandes et autorisations** : pages 7 et 8.
6. ⬜ **Mains libres, petites questions, fin** : pages 9 et 10.
7. ⬜ **Essais larges** : KDE, GNOME, COSMIC, Windows ; sans carte graphique ; en anglais ; et surtout **une personne qui ne connaît pas Orapheo**, observée sans l'aider.

L'ordre de développement diffère un peu de l'ordre des pages : la page 3 vient plus tard, car le guide est utilisable sans elle.

## 9. Décisions

Décidé par l'utilisateur le 26 décembre 2026 :

1. **Compte OpenRouter** : proposé dès la page 3 sans insister, en disant ce que la clé apporte, puis à la page 7.
2. **Avancer à la voix** (« suivant », « répète ») : deuxième version. Idée de l'utilisateur : faire apprendre à l'assistant le mot « suivant » dit par l'utilisateur, un bon exercice (comme les commandes sans prénom, déjà apprises par le son).
3. **Petites questions** (page 10) : liste acceptée.

Décidé par l'utilisateur le 27 décembre 2026 :

4. **Voix anglaises** : « Anna » pour le guide ; « Cosette » reste la voix anglaise par défaut d'Orapheo. Sa licence (Expresso, CC BY-NC, usage non commercial) n'est pas un obstacle pour l'utilisateur : Orapheo restera gratuit et libre, seul un compte facilitant l'obtention des clés deviendra un abonnement payant.

À prévoir à la page 3 : en anglais, « Garder cette voix » doit enregistrer la voix entendue dans le guide (Anna, à ajouter à la liste des voix), sinon Orapheo répondrait ensuite avec une autre.

## 10. À vérifier pendant le développement

- Connexion à OpenRouter en un clic : écrite, pas encore essayée avec un vrai compte.
- Durée réelle des téléchargements et du chargement de la voix sur un PC modeste.
- Vitesse à partir de laquelle proposer la transcription en ligne.
- Dictée dans la fenêtre du guide elle-même, sous Linux et sous Windows.

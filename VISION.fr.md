# La vision d'AIVoiceControl

[English](VISION.md) · **Français**

> Un assistant vocal libre pour l'ordinateur, qui agit sur le bureau à la voix, en français comme en anglais, sans que l'utilisateur perde la maîtrise de ses données.

## Le constat

Les assistants capables d'agir sur l'ordinateur à la voix arrivent chez les grands éditeurs. Mais, fin 2026 :

- ils sont **payants**, ou réservés à des abonnements qui vont jusqu'à plusieurs centaines de dollars par mois ;
- ils fonctionnent **sur les serveurs de leur éditeur, hors d'Europe**, et certains regardent l'écran pour agir ;
- ils sont **liés à un système**, macOS ou Windows. Le plus avancé n'est même pas proposé en Europe, et le mot d'éveil d'un autre ne comprend que l'anglais ;
- **sous Linux**, il n'existe guère que des prototypes.

AIVoiceControl veut offrir l'autre voie : un assistant libre, qui respecte ses utilisateurs, et qui fonctionne d'abord là où les autres ne vont pas.

## Pour qui

L'assistant s'adresse au **grand public**, et en particulier aux **personnes qui ne peuvent pas utiliser le clavier et la souris**. Le mode mains libres en est la première étape : l'assistant se réveille à son prénom et agit sans qu'on touche à rien. L'objectif est qu'à terme tout puisse se faire à la voix.

Ses premiers utilisateurs seront ceux de Linux, souvent avancés. Le grand public et beaucoup de personnes en situation de handicap travaillent sous Windows : c'est pourquoi Windows n'est pas écarté, même si Linux reste la cible prioritaire.

## Les piliers

**Un logiciel libre.** AIVoiceControl est publié sous licence AGPL-3.0. Le code est ouvert : chacun peut vérifier ce que fait l'assistant, et les promesses sur les données se contrôlent au lieu de se croire sur parole. La licence garantit aussi que l'assistant et ses versions modifiées resteront libres, y compris lorsqu'ils sont proposés comme service en ligne.

**On sait quand et où partent les données.** C'est le principe qui guide toute la conception. Pour chacun des trois étages, la transcription de la voix, le modèle de langage et la voix qui répond, l'utilisateur choisit où il s'exécute : sur sa machine ou chez un fournisseur, selon ses exigences de confidentialité. Rien ne part avant la fin de la demande, et rien ne part sans que l'utilisateur le sache. Pour comprendre une fenêtre, l'assistant lit son contenu par l'accessibilité du bureau et pilote les applications par leurs propres outils, plutôt que de filmer l'écran : moins de données sortent, et l'action est plus précise.

**L'utilisateur garde la main.** La sécurité est assurée par l'application, jamais par le modèle d'IA. Les autorisations se règlent pour chaque modèle, les actions à risque sont confirmées, et un journal garde la trace de ce qui a réellement été fait.

**Linux et le libre d'abord.** L'assistant est conçu pour Linux, où rien d'équivalent n'existe, et il fonctionne aussi sous Windows.

**Le français à égalité avec l'anglais.** La dictée, les commandes et les réponses fonctionnent aussi bien en français qu'en anglais. L'assistant n'est pas un produit anglophone traduit après coup.

## Ce qui le distingue

- **Aucun fournisseur imposé.** L'utilisateur choisit son modèle : sur sa machine, chez un fournisseur en ligne, ou demain sur un serveur européen. Les outils reposent sur MCP, un standard ouvert.
- **Accessible à tous les budgets.** L'assistant fonctionne avec des modèles gratuits, et sur des ordinateurs modestes.
- **Ouvert aux applications.** Toute application peut se brancher sur l'assistant par MCP. LibreOffice, GIMP, VSCodium et d'autres sont déjà pilotés à la voix, et le développeur d'une application participe déjà aux essais.

## Nos engagements

- **Aucun compte obligatoire.** Fonctionner sur sa machine, ou avec le fournisseur de son choix, restera toujours possible sans compte.
- **Aucune télémétrie.** L'assistant ne renvoie rien sur son usage, à personne.
- **Les captures d'écran évitées.** L'assistant s'en passe tant que c'est possible. S'il doit un jour en prendre une pour une application illisible autrement, l'utilisateur en est toujours averti.

## À long terme : un serveur européen

L'objectif lointain, qui n'est pas une promesse, est d'offrir un **serveur auto-hébergé en Europe**, avec les données stockées en Europe. Il fournirait les trois étages, transcription, modèle de langage et voix, pour ceux qui ne peuvent pas ou ne veulent pas tout faire tourner sur leur machine.

Ce serveur sera financé par ses utilisateurs, quand la communauté sera assez grande pour le permettre. Un compte sera alors nécessaire pour l'utiliser, mais il ne sera jamais obligatoire pour utiliser l'assistant.

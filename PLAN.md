# Plan de développement

Suivi des étapes. Les spécifications sont dans [SPEC.md](SPEC.md) et les résultats des essais techniques dans [spikes/REPORT.md](spikes/REPORT.md).

Légende : ✅ fait · 🔄 en cours · ⬜ à faire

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
- ⬜ **2.3 Post-traitement du français**
  - ponctuation dictée : « virgule », « point », « à la ligne », « ouvrez les guillemets »… ;
  - ambiguïtés : « point » comme nom commun, « deux points »… ;
  - typographie française : espaces insécables avant `; : ! ?` et dans `« »`, apostrophe ;
  - majuscules en début de phrase et noms propres du vocabulaire ;
  - filtre des hallucinations (« Merci. » isolé…) ;
  - commandes d'édition : « efface le dernier mot », « annule »… ;
  - mode de ponctuation automatique ;
  - tests sur les résultats attendus du corpus (`tests/corpus/sentences.json`).
- ⬜ **2.4 Interface**
  - icône dans la barre système avec l'état (prêt, écoute, traitement, erreur) ;
  - fenêtre de configuration en PySide6 : micro, moteur, langue, raccourci, vocabulaire, ponctuation.
- ⬜ **2.5 Validation en usage réel**
  - usage quotidien ;
  - mesure des latences ;
  - corrections ;
  - verrouillage des majuscules pendant la saisie ;
  - paquet d'installation.

## Étape 3 — LLM et outils (MCP) ⬜

- ⬜ Client MCP et premiers serveurs d'outils (fichiers, applications, web)
- ⬜ Autorisations par modèle (interdit / avec confirmation / autorisé)
- ⬜ Journal des actions

## Étape 4 — Mode mains libres ⬜

- ⬜ Mot d'activation (« Jarvis ») et mots-clés (« allez go ! », « laisse tomber », « mets-toi en veille », « oui, vas-y »)
- ⬜ Validation vocale des actions
- ⬜ Retour vocal (synthèse de qualité)
- ⬜ Capture d'écran envoyée au LLM

## Étape 5 — Portage Windows ⬜

- ⬜ Adaptateurs de plateforme : raccourci, saisie, capture d'écran
- ⬜ Outils système Windows et distribution (.exe)

## Décisions transverses

- **Licence** : encore à choisir, mais toutes les options restent ouvertes, y compris une future licence payante. Règle absolue : aucune dépendance, aucun modèle ni aucune voix à usage non commercial.
- Pas de contribution externe sans accord de contribution (CLA).

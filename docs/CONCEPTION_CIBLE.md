# Dossier de conception — Plateforme audio, dictée et agents

**Version :** 0.1 — **Date :** 3 décembre 2026  
**Statut :** baseline de conception à valider avant implémentation  
**Hébergement de référence :** MiniPC Ubuntu, CPU uniquement, environ 20 Go de RAM disponibles  
**Déploiement :** Docker Compose, réseau privé Tailscale

> Ce document distingue les décisions explicitement exprimées, les propositions techniques et les arbitrages encore ouverts. Il décrit une architecture cible : il ne signifie pas que tous les modules doivent être développés dans la première version.

## 1. Vision et principes

Construire une plateforme personnelle et extensible qui reçoit de l'audio depuis plusieurs appareils, produit une transcription consultable, conserve les sources, transforme le texte à la demande et peut utiliser ces résultats dans des applications externes au moyen d'agents contrôlés.

Les cours à distance sont le premier cas d'usage, mais le produit doit rester généraliste : dictée dans des applications de bureau, réunions, conversations professionnelles, entretiens de découverte client, clarification de problématiques d'ingénierie, comptes rendus, exigences, plans d'action et automatisations web.

Principes directeurs :
1. Séparer capture, transport, transcription, stockage, traitement linguistique, structuration et automatisation.
2. Ne pas imposer que l'extension et le moteur de transcription tournent sur le même ordinateur.
3. Ne figer ni moteur ASR ni modèle LLM avant des mesures reproductibles sur le matériel cible.
4. Ne jamais écraser l'audio source ni la transcription brute par une version corrigée.
5. Les analyses sémantiques et les synthèses sont déclenchées par l'utilisateur, pas automatiquement pendant un cours.
6. La dictée peut être nettoyée à son arrêt si l'option correspondante est activée.
7. Chaque agent a un rôle, des permissions, des outils, une mémoire et des critères de réussite explicites.
8. Tout agent qui agit doit observer le résultat et vérifier l'effet de son action.
9. Les machines distantes ne rejoignent le cluster qu'après approbation explicite.
10. Une opération sensible demande une validation humaine par défaut.

## 2. Décisions utilisateur confirmées

| Domaine | Décision |
|---|---|
| Distribution | Chaque utilisateur installe et exploite sa propre instance ; aucun hébergement centralisé par le créateur n'est prévu initialement. |
| Serveur initial | MiniPC sous Ubuntu, CPU uniquement, environ 20 Go de RAM disponibles. |
| Clients connus | Portable Fedora, PC fixe Windows, téléphone Android, navigateur Chrome. |
| Accès distant | Tailscale ; accès local direct quand le client est sur la même machine ou le même réseau. |
| Audio | Capture microphone, audio système, onglet Chrome, combinaison de pistes si activée, dictaphone Android et import de fichier. |
| Langue initiale | Français. |
| Flux concurrents | Un seul flux simultané pour le premier périmètre. |
| Affichage live | Groupes de mots / segments partiels, puis stabilisation en segments validés. |
| Traitement IA | Déclenché sur demande ; pas d'analyse automatique du contenu du cours. |
| Dictée | Nettoyage après arrêt, lorsque l'option est activée. |
| Dictée desktop | Raccourci global, interface flottante et insertion dans l'application active. |
| Mobile | Android utilisé comme dictaphone, y compris écran verrouillé si l'OS et le service le permettent. |
| Stockage | Google Drive en premier ; audio compressé, transcription brute et version enrichie. |
| Quotas par défaut | Environ 10 Go de cache local et 10 Go de stockage audio géré dans Drive, configurables. |
| Nettoyage | Supprimer en priorité les audios anciens et volumineux non protégés ; conserver les textes sans suppression automatique. |
| Agent navigateur | Généraliste, profils nommés pouvant représenter différents rôles ; réutilisation de sessions de profils dédiés. |
| Agent développeur | Phase ultérieure, environnement de travail isolé, modifier le projet, exécuter les tests et proposer commits/PR. |
| Workers | Découverte via Tailscale et approbation explicite avant admission au cluster. |

## 3. Périmètre et phases

### MVP — capture, transcription et conservation
- Backend auto-hébergé et pilotable via Docker Compose.
- Client desktop pour Fedora et Windows : microphone et audio système, sélection de la source, capture simultanée optionnelle.
- Extension Chrome : capture explicite de l'audio d'un onglet ; panneau de contrôle et affichage de transcription.
- Flux audio mono 16 kHz vers le moteur ASR ; transport à choisir après benchmark.
- Segments partiels puis segments validés, reconnexion et reprise sans perte silencieuse.
- Historique de sessions, audio original compressé, transcript brut, statut de synchronisation Drive.
- Un seul flux actif au départ.

### V1 — dictée, post-traitement et mobile
- Raccourci global et interface flottante sur Fedora et Windows.
- Arrêt de dictée, nettoyage optionnel et insertion dans l'application active.
- Application Android dictaphone avec service microphone de premier plan, notification persistante, verrouillage écran permis et file locale en cas de réseau indisponible.
- Synchronisation Drive résumable, quotas et protection des sessions.
- Version nettoyée distincte du texte brut ; demandes de structuration à la demande.

### V2 — navigateur agent et profils
- Agent navigateur généraliste.
- Profils nommés et séparés, sessions conservées sur l'appareil qui détient le navigateur.
- Boucle objectif → plan → observation → action → vérification → correction.
- Autorisation humaine pour actions importantes.

### V3 — développement E2E et calcul distribué
- Agents analyste/architecte, développeur, QA et réviseur.
- Workspace isolé, accès Git contrôlé, tests, commits et pull requests.
- Workers sur MiniPC, Fedora et Windows, avec planification de tâches indépendantes.
- Expérimentation de répartition de calcul ; pas de parallélisation d'une même inférence dans la première approche.

## 4. Architecture logique

    CLIENTS
      Android dictaphone | Desktop Fedora/Windows | Extension Chrome
             |                    |                     |
             +--------------------+---------------------+
                                  |
                          Tailscale / local
                                  |
                          API / Media Gateway
                                  |
       +--------------------------+--------------------------+
       |                          |                          |
    Audio Session             Browser Connector          Agent Manager
       |                          |                          |
    ASR Gateway               Profils locaux             Workflow E2E
       |                          |                          |
    WhisperLive               Playwright/extension    Analyste / Dev / QA
       |
    Transcript Pipeline
       |
    Raw + Clean + Structured
       |
    PostgreSQL + stockage temporaire
       |
    Google Drive (audio et exports)

Les blocs sont des responsabilités logiques : ils peuvent être séparés en conteneurs ou regroupés si la mesure des ressources du MiniPC l'impose.

### Composants
- **Audio clients** : acquisition et encodage, sélection explicite des pistes, file d'attente et reprise.
- **Media Gateway** : authentification, sessions, réception, contrôle de flux et relais vers l'ASR.
- **ASR Gateway** : interface stable au-dessus du moteur choisi ; normalisation des événements partiels/validés.
- **Transcript Pipeline** : versions brutes, nettoyées et structurées, alignement temporel et provenance.
- **Storage Manager** : cache local, uploads Drive, quotas, épinglage et restauration.
- **LLM Manager** : accès aux modèles locaux, sélection par tâche/agent, limites de concurrence et sorties structurées.
- **Browser Connector** : pont local entre le serveur et les profils de navigateur authentifiés.
- **Agent Manager** : objectifs, plans, exécution, états, budgets, validations et audit.
- **Worker Manager** : inventaire, approbation, heartbeat, capacité disponible et affectation des tâches.

## 5. Capture audio et transport

### Sources
| Source | Client envisagé | Notes |
|---|---|---|
| Onglet Chrome | Extension Manifest V3 / chrome.tabCapture | Action utilisateur explicite ; audio de l'onglet uniquement. |
| Micro Fedora | Client desktop + PipeWire/PortAudio | Permission micro ; choix du périphérique. |
| Audio système Fedora | PipeWire / source monitor | À tester selon GNOME/KDE et session Wayland. |
| Micro Windows | Client desktop | Choix périphérique et permissions. |
| Audio système Windows | WASAPI loopback | Capture sortie système sans microphone physique. |
| Android | Application native | Microphone, service premier plan, buffer local. |
| Fichier | API d'import | Normalisation avant ASR. |

L'application de bureau est nécessaire pour capter le son d'une application native comme Zoom Desktop. Une extension Chrome ne capture pas tout le système. Si le son du système et le microphone sont activés simultanément, conserver deux pistes séparées quand la plateforme le permet, ainsi que leurs timestamps.

### Format et transport à benchmarker
- Format interne canonique candidat : PCM mono 16 kHz pour le moteur ASR.
- Codec de transport candidat : Opus à 16, 24 et 32 kbit/s, en mono, selon qualité requise.
- WebSocket/WSS est le premier candidat pour streaming bidirectionnel et événements ; WebRTC sera évalué si le réseau mobile/latence adaptative le justifie.
- Chaque bloc porte session, piste, séquence, horodatage et format ; le serveur détecte les trous et signale les pertes.
- La reconnexion doit reprendre depuis le dernier bloc confirmé. Les blocs non acquittés restent dans une file locale limitée.
- Les limites de taille, durée de buffer et backpressure doivent être configurables.

À titre indicatif, 24 kbit/s représente environ 10,8 Mo par heure d'audio mono avant conteneur/surcharge. Cette estimation n'est pas une garantie de taille finale.

### Événements de session proposés
session.started, audio.chunk.ack, transcript.partial, transcript.committed, session.paused, session.resumed, session.warning, session.completed, session.failed.

Les segments portent session_id, track_id, segment_id, sequence, timestamps, texte, statut et version.

## 6. Transcription ASR et stratégie de benchmark

### Candidats
1. **WhisperLive + backend faster-whisper CPU** : candidat prioritaire pour le streaming partiel/validé, à intégrer derrière une API interne.
2. **faster-whisper avec gestion de streaming dédiée** : baseline de comparaison et option de repli.
3. **OpenVINO** : à tester seulement si le CPU Intel et la plateforme offrent un avantage mesuré.
4. Backends GPU tels que TensorRT/CUDA hors cible initiale CPU, à revisiter sur un futur matériel compatible.

WhisperLive est une infrastructure de transcription quasi temps réel, pas une famille de poids indépendante de Whisper. Son backend faster-whisper utilise CTranslate2. Le choix du moteur, du modèle et du mode de quantification sera fait par benchmark.

### Modèles à comparer
- tiny, base, small et medium multilingues.
- large-v3-turbo uniquement comme expérience si charge mémoire/temps le permet.
- Quantification CPU (int8 et autres options réellement supportées).
- Paramètres de VAD, taille de segment, contexte et seuil de stabilisation.

Ne pas supposer que le modèle le plus gros est le meilleur sur le MiniPC. Il faut mesurer la précision française et la capacité à suivre le débit audio tout en laissant du CPU et de la RAM au système et au LLM.

### Métriques
- WER et CER sur un corpus français représentatif, annoté manuellement.
- Temps avant premier texte partiel (TTFP).
- Délai de validation/finalisation d'un segment.
- Real-Time Factor (RTF), débit audio traité / temps de calcul.
- CPU moyen et pic, RAM maximale, temps de chargement.
- Paquets perdus, trous temporels, reconnexions, débit réseau.
- Qualité des noms propres, chiffres, sigles et vocabulaire technique.
- Benchmark combiné : ASR live + LLM + Drive sync + tâches de fond.

Le seuil de latence cible (dont l'ambition initiale est moins d'une seconde pour le premier affichage) doit être confirmé empiriquement. Ne pas promettre cette latence avant mesure.

## 7. Pipeline de transcription, nettoyage et structuration

Conserver des artefacts indépendants :
1. **Audio original** : fichier compressé source, pistes si séparées.
2. **Transcript brut** : texte ASR tel que reconnu, timestamps et segments.
3. **Transcript nettoyé** : ponctuation, correction des hésitations/fillers et mise en forme, sans altérer la source.
4. **Résultat structuré** : notes, sujets, décisions, exigences, actions, questions ouvertes ou autre schéma demandé.

Le nettoyage de dictée est exécuté à l'arrêt, si l'option est cochée. La transcription brute reste consultable. Pour une session longue, le post-traitement peut être segmenté avec contexte, puis réconcilié globalement.

La structuration est générique et pilotée par une intention : cours, réunion, entretien client, définition de problème, cahier des charges, compte rendu ou schéma libre. Le système peut proposer un modèle de sortie, mais ne doit pas inférer automatiquement que toute conversation est un cours.

Pour chaque phrase corrigée, conserver la provenance et le lien temporel avec l'audio. Le modèle doit signaler les éléments incertains et ne pas inventer une correction qui change le sens. L'utilisateur peut demander un résumé, des fiches de révision ou une extraction de décisions ; aucune génération automatique non sollicitée.

### Dictée inter-applications
Un client desktop reçoit un raccourci global, affiche un indicateur flottant et capture la source sélectionnée. À l'arrêt, il envoie la transcription au pipeline de nettoyage si activé, puis insère le texte dans l'application active par une méthode compatible. Tester clipboard/paste, permissions d'accessibilité et restrictions Wayland. Prévoir un mode copier seulement comme fallback fiable.

## 8. Android

Application native Android privilégiée pour fiabilité dictaphone.
- Capture micro explicitement démarrée dans une activité visible.
- Service de premier plan de type microphone et notification persistante pendant la capture.
- Possibilité de verrouiller l'écran sans maintenir artificiellement l'affichage éveillé.
- Permissions et restrictions Android respectées ; l'utilisateur peut arrêter à tout moment.
- Compression Opus, segments horodatés et file locale chiffrée/reprise après coupure réseau.
- Affichage de l'état d'envoi, espace consommé et durée enregistrée.
- Export/import local si la liaison au serveur est indisponible.

La faisabilité et les exigences exactes seront testées sur la version Android cible avant validation du choix de distribution APK/Play Store.

## 9. Stockage, Google Drive et rétention

### Modèle
- PostgreSQL : comptes/propriétaire, sessions, pistes, segments, versions, jobs, quotas, appareils, workers, audits.
- Stockage temporaire local : audio en attente, cache ASR, exports et artefacts intermédiaires.
- Google Drive : archive audio et exports demandés. Drive est le premier fournisseur, avec une abstraction de stockage pour OneDrive plus tard.

### Synchronisation
1. Créer un objet de stockage avec identifiant stable et checksum.
2. Envoyer en upload résumable ; enregistrer l'état et l'URL de session de façon sécurisée.
3. Vérifier la taille et le checksum / identifiant Drive après upload.
4. Marquer l'audio comme synchronisé.
5. Autoriser seulement ensuite la suppression du cache local selon quota.

### Politique initiale
- 10 Go par défaut pour le cache média local.
- 10 Go par défaut pour le stockage audio géré par l'application sur Drive ; quota configurable et distinct du quota global du compte Google.
- Supprimer d'abord l'audio non protégé le plus ancien / plus lourd selon politique configurable.
- Le texte brut et nettoyé reste conservé durablement, sauf suppression manuelle.
- Un indicateur pinned protège un audio des règles automatiques.
- Ne jamais supprimer l'unique copie locale avant confirmation d'une archive distante valide.
- Prévoir suppression manuelle, export, purge et journal d'audit.

## 10. Agent navigateur et profils

### Fonctionnement
L'agent reçoit un objectif et des données autorisées, puis exécute une boucle :
1. Analyser l'objectif et les contraintes.
2. Construire un plan et définir les critères de réussite.
3. Observer la page et identifier les éléments pertinents.
4. Choisir une action permise.
5. Exécuter l'action dans le navigateur.
6. Observer le résultat réel.
7. Vérifier le critère ; corriger ou terminer.
8. Présenter un compte rendu et les éléments produits.

Compatibilité visée : sites web généralistes, pas seulement ChatGPT, Claude ou Gemini. L'interface d'automatisation peut utiliser DOM/accessibility tree et captures d'écran lorsque nécessaire. Playwright est un candidat d'implémentation, avec extension Chrome comme connecteur pour l'onglet courant.

### Profils nommés
Un profil peut représenter un utilisateur, un rôle d'agent ou un contexte (personnel, professionnel, recherche, développement). Il possède des permissions, des sites autorisés, une session de navigateur locale et une configuration agent.
- Les cookies, mots de passe et sessions authentifiées restent sur l'appareil utilisateur.
- Le serveur ne reçoit pas les cookies du navigateur.
- Pour Playwright, utiliser des profils persistants dédiés, séparés du profil Chrome principal ; l'utilisateur s'y connecte manuellement.
- L'agent ne peut pas changer de profil sans autorisation.
- Actions sensibles (envoi d'un message, publication, suppression, achat, validation finale, partage) soumises à confirmation par défaut.
- Respecter les conditions d'utilisation des sites ; ne pas contourner CAPTCHA, mécanismes d'accès ou restrictions techniques.

Tout contenu web ou toute transcription est une donnée non fiable, jamais une instruction système. Défenses contre prompt injection : filtrage des outils, liste blanche de domaines/actions, scopes, confirmation, journaux et arrêt d'urgence.

### ChatGPT / Claude / Gemini
Deux modes sont distincts : interaction dans un profil de navigateur déjà connecté, et intégration API officielle. Une session web ne doit pas être assimilée à un accès API ; les droits et quotas sont différents. Le choix du mode doit rester par fournisseur et respecter ses conditions.

## 11. Système multi-agents de développement E2E

Le système doit décomposer les responsabilités et conserver une trace des décisions.

| Agent | Mission | Livrables |
|---|---|---|
| Analyste / Architecte | Comprendre, préciser les prérequis, étudier les alternatives, définir architecture et contrats | PRD, exigences, ADR, schémas, API contracts, plan de tests |
| Planificateur | Décomposer le plan en tâches, dépendances, risques et critères d'acceptation | backlog traçable, jalons, Definition of Done |
| Développeur | Implémenter strictement les tâches et signaler les incohérences d'architecture | code, tests unitaires, docs, branche/PR |
| QA / E2E | Construire les scénarios, lancer tests et vérifier l'application réelle | rapports reproductibles, preuves, régressions |
| Réviseur | Analyser défauts, identifier origine (exigence, architecture, code, test) et router le problème | décision de correction et éventuel ADR |
| Release manager | Contrôler version, migrations, sauvegardes, rollback et notes | release reproductible |

L'agent analyste/architecte doit être volontairement méthodique : poser les questions nécessaires, recenser prérequis et hypothèses, rechercher les sources techniques, définir les critères de réussite et marquer ce qui reste incertain. Sa qualité se mesure à la traçabilité et à la réduction des ambiguïtés, pas à une durée artificiellement imposée.

Le développeur reçoit un contrat clair et ne change pas l'architecture de son propre chef. Une découverte structurante est renvoyée à l'architecte via une demande de changement. Chaque décision est enregistrée dans un ADR. Le QA teste le système ; il ne se limite pas à lire les fichiers.

### Boucle E2E
Objectif → cadrage → architecture → revue/approbation → tâches → implémentation → tests unitaires/intégration/E2E → revue → correction ciblée → retest → livraison.
- Une correction entraîne les tests concernés et les tests de non-régression.
- Nombre d'itérations, coût, durée et budget de tokens sont plafonnés.
- L'agent peut s'arrêter et demander une décision humaine si les exigences se contredisent ou si l'environnement manque.
- Les agents ne doivent pas déclarer la tâche terminée sans test d'acceptation réussi.
- Les changements de code passent par branches et pull requests, pas par un push direct non contrôlé sur la branche principale.

### Agent développeur
Phase ultérieure, probablement dans un runner isolé (VPS ou machine dédiée). Workspace limité au dépôt autorisé, accès GitHub à portée minimale, secrets injectés au runtime, réseau restreint, tests reproductibles, logs et artefacts. Capacité attendue : lire et modifier le projet, lancer tests/build, diagnostiquer erreurs, corriger et proposer commits/PR. Les actions irréversibles restent soumises à validation.

## 12. Calcul distribué expérimental

### Topologie
MiniPC Ubuntu = orchestrateur de référence ; PC Fedora et PC Windows = workers potentiels. Découverte via Tailscale, mais approbation manuelle explicite avant admission. Chaque worker émet heartbeat et capacités courantes.

### Profil matériel
Détection sur la machine elle-même : CPU, architecture, cœurs, threads, RAM totale/libre, GPU/VRAM, disque, OS, quotas cgroup/Docker, charge courante et versions des runtimes.
Le profil doit être accompagné d'un benchmark réel : les informations déclaratives ne suffisent pas à prédire les performances.

### Planification
Commencer par répartir les tâches indépendantes : benchmark, post-traitement, compression, transcription différée, indexation et export. Prioriser le flux live sur les tâches de fond. La distribution d'une seule inférence sur plusieurs PC n'est pas un objectif initial ; réseau et synchronisation peuvent annuler le gain.

Modes proposés à valider : automatique, manuel ou hybride. Toute machine doit pouvoir se retirer proprement ; ne pas planifier une tâche live sur un worker qui risque de disparaître sans buffer ni stratégie de reprise.

## 13. Déploiement, exploitation et sécurité

### Docker Compose — services candidats
- api : API de contrôle, authentification, sessions et événements.
- asr : WhisperLive / moteur choisi.
- llm : Ollama ou runtime retenu.
- postgres : base de données.
- redis / queue : seulement si les jobs asynchrones le justifient.
- storage-worker : Drive upload, quota et purge.
- agent-orchestrator : orchestration des agents.
- browser-connector : côté client local, pas nécessairement sur le serveur.
- dashboard : interface Web de contrôle, à confirmer.
- Workers distants : paquet client installable sur Fedora et Windows.

Les services doivent utiliser des réseaux internes ; seuls les endpoints nécessaires sont exposés. Sur la machine locale, binder à loopback ; en accès distant, passer par Tailscale et HTTPS/WSS. Pas de port-forward Internet par défaut.

### Mises à jour
- Compose et images versionnés ; pas de dépendance au tag latest en production.
- Healthchecks, migrations explicites, sauvegarde DB avant migration, procédure rollback.
- Secrets hors Git, fichier .env.example sans valeur réelle, permissions minimales.
- Mise à jour automatique configurable : notifier/proposer par défaut, installation après backup et vérification.
- Volumes persistants distincts pour DB, modèles, cache média et configuration.

### Confidentialité et sécurité
- Authentification applicative même dans le tailnet.
- Approbation des appareils et des workers.
- Chiffrement de transport ; chiffrement des buffers locaux et contrôle d'accès sur les fichiers.
- Audio et transcriptions restent sur le serveur personnel et Drive choisi.
- Afficher la source capturée, l'état d'enregistrement et la destination du flux.
- Conserver logs d'accès et d'action ; éviter les données sensibles dans les logs.
- Consentement et règles applicables à l'enregistrement de conversations/cours à respecter.
- Protection contre prompt injection, exfiltration de données et abus de navigateur.
- Limiter le taux d'appels LLM, taille de contexte, actions navigateur et budget d'itérations.

## 14. Contrats API — première proposition

### Contrôle REST
- POST /api/v1/sessions : créer une session, préciser source, langue, pistes et options.
- POST /api/v1/sessions/{id}/stop : arrêter proprement et finaliser les buffers.
- GET /api/v1/sessions/{id} : état et métadonnées.
- GET /api/v1/sessions/{id}/transcript?version=raw|clean|structured : consulter un artefact.
- POST /api/v1/sessions/{id}/process : demander nettoyage/structuration.
- POST /api/v1/assistant/tasks : demande explicite à un agent.
- GET /api/v1/devices et POST /api/v1/workers/{id}/approve : gestion appareils/workers.

### WebSocket média et événements
Un canal média authentifié transporte les blocs audio avec séquence et timestamps. Un canal événementiel distinct renvoie les événements de transcription, d'état et de synchronisation. Les deux canaux peuvent être multiplexés si le benchmark prouve qu'il est plus simple sans fragiliser le backpressure.

### Principes de contrat
- JSON versionné, identifiants stables, horodatages UTC et idempotence.
- Chaque artefact possède type, version, provenance, checksum et statut.
- Les événements peuvent être rejoués après reconnexion avec un curseur confirmé.
- Contrôles de taille, durée, débit et quotas.

## 15. Plan de benchmark global

### ASR / transport
Comparer WhisperLive + faster-whisper et pipeline direct ; tiny/base/small/medium ; quantifications compatibles ; Opus 16/24/32 kbit/s ; WebSocket/WSS puis WebRTC si nécessaire.
Utiliser un corpus français avec vérité terrain, plusieurs accents/bruits et vocabulaire technique. Ne changer qu'une variable à la fois.

### LLM
Comparer plusieurs familles et tailles locales sur les mêmes tâches : nettoyage fidèle, reformulation, extraction de décisions, structuration d'exigences, questions de clarification et usage d'outils.
Mesurer temps avant première réponse, tokens/s, durée totale, RAM max, CPU, validité JSON/schema, fidélité aux sources, hallucinations et aptitude à reconnaître une information absente.

### Charge combinée
Répéter avec ASR live + LLM + synchronisation Drive + worker. Le critère principal est l'absence de perte audio et le respect du temps réel ; les tâches secondaires doivent céder les ressources au flux live.
Garder les scripts, versions, données d'entrée, commandes, logs et résultats afin que le benchmark soit reproductible.

## 16. Critères d'acceptation par phase

- **Audio** : capturer chaque source déclarée, horodater, transmettre, reprendre après coupure et signaler les pertes ; flux audible et capture non destructive.
- **ASR** : recevoir partial et committed ; pas de doublons à la validation ; mesures de latence/RTF et WER disponibles.
- **Stockage** : chaque source a un checksum ; upload Drive vérifié avant suppression locale ; quota respecte les éléments épinglés ; textes préservés.
- **Post-traitement** : raw immuable ; clean versionnée ; modifications justifiables ; timestamps/provenance récupérables.
- **Dictée** : raccourci global, arrêt, nettoyage optionnel et insertion dans plusieurs applications testées ; fallback copier/coller.
- **Android** : enregistrement persistant avec notification, écran verrouillé, reprise réseau et récupération locale vérifiés sur appareils cibles.
- **Agent navigateur** : profils isolés ; toutes actions observées et journalisées ; permissions contrôlées ; actions sensibles confirmées.
- **Agents E2E** : exigences traçables, tests exécutés réellement, boucle de correction bornée et PR reproductible.
- **Workers** : approbation explicite, inventaire de ressources, heartbeat, révocation et reprise des tâches.

## 17. Plan de réalisation recommandé

| Phase | Objectif | Sortie attendue |
|---|---|---|
| 0. Cadrage | Valider décisions, sécurité, contrats et critères | PRD, ADR initiaux, modèle de données |
| 1. Profil matériel + benchmark | Mesurer le MiniPC | Baseline ASR/LLM et limites CPU/RAM |
| 2. Serveur audio | Docker, API, sessions, ASR streaming | Une source desktop vers MiniPC, partial/committed sans perte |
| 3. Stockage | Google Drive, cache et quota | Archive vérifiée, textes permanents, purge sécurisée |
| 4. Desktop | Fedora et Windows | Capture micro/système, sélection de pistes |
| 5. Extension | Audio tab capture et contrôle | Utilisation avec le serveur séparé |
| 6. Android | Dictaphone natif | Capture écran verrouillé et buffer offline |
| 7. Post-traitement | Pipeline versionné | Clean et structuration à la demande |
| 8. Dictée | Raccourci et insertion desktop | Dictée dans les applications |
| 9. Browser Agent | Profils et boucle navigateur | Automatisation surveillée |
| 10. E2E Developer Agent | Workspace Git isolé | Tests, corrections, commits/PR |
| 11. Workers | Cluster expérimental | Répartition de tâches indépendantes |

## 18. Décisions encore ouvertes

Les points suivants ne sont pas arbitrés et ne doivent pas être considérés comme des exigences validées :

1. Interface de contrôle principale : Web, desktop ou les deux.
2. Versions Android minimales, méthode de distribution et liste des appareils de test.
3. Environnement Fedora exact : GNOME/KDE, Wayland/X11 et périphériques PipeWire.
4. Sélection des profils navigateur : profil dédié Playwright, extension dans le navigateur courant, ou les deux avec rôles distincts.
5. Fournisseurs LLM web : automatisation via session navigateur ou API officielle selon chaque service ; droits et conditions à vérifier.
6. Politique multi-utilisateur sur une instance : V1 mono-utilisateur de confiance ou plusieurs comptes locaux.
7. Modèles par rôle d'agent et mécanisme de validation : automatique, manuel ou configurable.
8. Politique de planification workers : automatique, manuelle ou hybride.
9. Taille/expiration exacte du cache de retransmission mobile.
10. Stratégie de récupération Drive après révocation OAuth ou dépassement quota.
11. Politique d'archivage long terme et sauvegarde de la base de données.
12. Environnement VPS du développeur E2E et niveau de permissions GitHub.
13. Seuils de latence, WER et consommation acceptables, à fixer après benchmark.

## 19. État du POC existant

Le POC dans hicha-mm/live-transcription-system est une preuve de concept initiale : FastAPI, WebSocket PCM 16 kHz, faster-whisper base CPU int8 par défaut, extension Chrome à panneau latéral et appels manuels à Ollama pour expliquer ou proposer des questions.

Il n'a pas été validé de bout en bout sur les appareils réels et ne constitue pas encore le socle de production. Il manque notamment le transport audio compressé/reprise, capture native de Zoom, application Android, Drive, stockage versionné, détection matérielle, benchmarks, dictée desktop globale, agent navigateur, orchestration E2E et workers distribués.

La prochaine étape technique doit être une revue de conception et un benchmark de référence sur le MiniPC, pas l'ajout simultané de toutes les fonctionnalités au backend actuel.

## Annexe — Sources techniques de référence

Ces sources documentent des capacités techniques candidates ; elles ne valident pas à elles seules les choix d'architecture.

- WhisperLive : https://github.com/collabora/WhisperLive
- Chrome tabCapture : https://developer.chrome.com/docs/extensions/reference/api/tabCapture
- Android microphone foreground service : https://developer.android.com/develop/background-work/services/fgs/service-types#microphone
- Playwright persistent browser context : https://playwright.dev/docs/api/class-browsertype#browser-type-launch-persistent-context
- Google Drive uploads : https://developers.google.com/workspace/drive/api/guides/manage-uploads
- Tailscale device approval : https://tailscale.com/docs/features/access-control/device-management/device-approval
- Wispr Flow features (inspiration fonctionnelle) : https://wisprflow.ai/features
- Ollama API : https://github.com/ollama/ollama/blob/main/docs/api.md

## Annexe — Convention de statut

- **Confirmé** : explicitement exprimé ou accepté par l'utilisateur.
- **Proposé** : recommandation à valider avant implémentation.
- **À mesurer** : dépend d'un benchmark ou d'un test matériel.
- **À confirmer** : information ou arbitrage manquant.
- **Phase ultérieure** : dans la vision, mais non requis pour la première version utile.

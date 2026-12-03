# Live Transcription System — POC assistant pédagogique local

Ce dépôt contient un premier POC d'assistant pour les cours à distance. Il capture **l'audio de l'onglet Chrome actif**, le transcrit sur la machine avec **faster-whisper**, puis permet de demander à un **LLM local via Ollama** d'expliquer un passage ou de proposer des questions à poser à l'enseignant.

Le POC n'envoie ni l'audio ni les transcriptions à une API cloud. Les modèles doivent être téléchargés une première fois, puis ils sont exécutés localement.

## Architecture

```text
Onglet Chrome (cours / vidéo / visioconférence)
        |
        | chrome.tabCapture
        v
Extension Chrome MV3 (panneau latéral)
        |
        | WebSocket, PCM mono 16 kHz
        v
FastAPI sur 127.0.0.1:8000
        |
        +---- faster-whisper (local) ---> fragments de transcription
        |
        +---- Ollama (local) -----------> explication / questions
```

Le traitement de la transcription et du LLM reste local. L'extension permet aussi de copier la transcription pour la coller dans Google Docs ou de l'exporter en fichier texte.

## Fonctionnalités du POC

- Capture de l'audio de l'onglet Chrome actif depuis le panneau latéral, démarrée explicitement par l'utilisateur.
- Transcription française progressive par fenêtres audio avec faster-whisper.
- Affichage de fragments provisoires puis de segments finalisés après une courte pause.
- Bouton « Je n'ai pas compris » : reformulation, explication et exemple.
- Bouton « Proposer une question » : trois questions possibles à poser au professeur.
- Copie de la transcription pour Google Docs et export `.txt`.
- Traitement local ; aucun enregistrement audio n'est écrit sur disque.

## Lancement recommandé avec Docker (CPU, Linux)

Cette méthode n'exige ni Python ni Ollama installés sur Ubuntu. Le backend et Ollama tournent dans deux conteneurs séparés. Aucun accès GPU n'est demandé.

Depuis la racine du dépôt :

```bash
cp .env.docker.example .env
docker compose config
docker compose up -d --build
```

Télécharge ensuite le modèle LLM dans le volume persistant d'Ollama :

```bash
docker compose exec ollama ollama pull qwen2.5:3b
docker compose exec ollama ollama list
```

Vérifie le backend :

```bash
curl -fsS http://127.0.0.1:8000/health
docker compose ps
```

L'API du backend est publiée uniquement sur `127.0.0.1:8000`, pour rester accessible depuis l'extension Chrome locale sans être exposée au réseau. Le port Ollama 11434 n'est pas publié sur l'hôte : le backend le contacte via le réseau privé Docker.

L'extension Chrome reste à charger depuis le dossier `extension/` avec `chrome://extensions`, comme décrit plus bas.

### Changer le modèle Whisper

Édite `.env` à la racine du dépôt :

- `WHISPER_MODEL=tiny` pour le test léger ;
- `WHISPER_MODEL=base` pour la configuration de départ ;
- `WHISPER_MODEL=small` pour le test plus exigeant.

Puis recrée uniquement le backend :

```bash
docker compose up -d --build --force-recreate backend
```

Les modèles Whisper sont conservés dans le volume `whisper_cache` et les modèles Ollama dans `ollama_data`. Pour arrêter les conteneurs sans supprimer les modèles :

```bash
docker compose down
```

**Attention :** `docker compose down -v` supprime aussi les volumes et donc les modèles téléchargés.

Les sections suivantes décrivent le lancement manuel hors Docker, utile pour le développement. Ne lance pas simultanément ce backend manuel et le backend Docker sur le même port 8000.

## Prérequis

### Pour le déploiement Docker recommandé

- Docker Engine et le plugin Docker Compose.
- Google Chrome 116 ou supérieur pour utiliser l'extension.
- Une connexion Internet au premier lancement pour télécharger les images et les modèles.

Python et Ollama n'ont pas besoin d'être installés sur Ubuntu lorsque tu utilises Docker.

### Pour le lancement manuel (alternative)

- Python 3.10 ou supérieur.
- Ollama installé pour utiliser les fonctions d'assistance LLM.
- Google Chrome 116 ou supérieur.

Un ordinateur avec suffisamment de mémoire est nécessaire pour le modèle Whisper choisi. Le modèle `base` est le choix par défaut ; `tiny` est plus léger/rapide, `small` est généralement plus précis mais plus exigeant.

Le premier démarrage de faster-whisper télécharge le modèle sélectionné depuis Hugging Face. Ce téléchargement initial nécessite Internet. Ensuite, le modèle est mis en cache et l'inférence se fait localement. Les modèles Docker sont conservés dans les volumes nommés du projet.

## 1. Installer et lancer le backend

Depuis la racine du dépôt :

### macOS / Linux

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app:app --host 127.0.0.1 --port 8000
```

### Windows PowerShell

```powershell
cd backend
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn app:app --host 127.0.0.1 --port 8000
```

Le backend écoute volontairement uniquement sur `127.0.0.1`. Ne le publie pas sur un réseau externe et ne remplace pas l'adresse par `0.0.0.0`.

Vérification : ouvre [http://127.0.0.1:8000/health](http://127.0.0.1:8000/health). Le premier démarrage du moteur Whisper a lieu au lancement de la capture et peut prendre un peu de temps.

### Choisir le modèle Whisper

Le fichier `backend/.env` contient :

```env
WHISPER_MODEL=base
WHISPER_DEVICE=cpu
WHISPER_COMPUTE_TYPE=int8
WHISPER_LANGUAGE=fr
```

Pour tester un modèle plus léger, remplace `base` par `tiny`. Pour une machine avec GPU NVIDIA correctement configuré, tu peux essayer `WHISPER_DEVICE=cuda` et `WHISPER_COMPUTE_TYPE=float16`. La compatibilité CUDA/cuDNN dépend de l'environnement installé.

Pour détection automatique de la langue, laisse `WHISPER_LANGUAGE=` vide.

## 2. Installer le LLM local avec Ollama

Installe Ollama depuis [ollama.com](https://ollama.com/), puis télécharge le modèle :

```bash
ollama pull qwen2.5:3b
```

Vérifie qu'Ollama répond sur `http://127.0.0.1:11434`. Sur les installations où le service ne démarre pas automatiquement, lance `ollama serve` dans un terminal séparé.

Le modèle par défaut est `qwen2.5:3b`. Pour en utiliser un autre, ajuste `OLLAMA_MODEL` dans `backend/.env` puis redémarre le backend.

La transcription fonctionne sans Ollama ; seuls les boutons d'assistance ont besoin du LLM.

## 3. Charger l'extension Chrome

1. Ouvre `chrome://extensions`.
2. Active le **Mode développeur**.
3. Clique sur **Charger l'extension non empaquetée**.
4. Sélectionne le dossier `extension/` de ce dépôt.
5. Ouvre le cours dans un onglet Chrome et démarre la lecture audio.
6. Clique sur l'icône de l'extension pour ouvrir le panneau **Cours Copilote**.
7. Clique sur **Démarrer l'écoute** et laisse l'onglet du cours actif.

L'extension peut capturer le son de l'onglet, pas le son général de l'ordinateur ni le microphone. Pour une application de visioconférence indépendante (non ouverte dans Chrome), il faudra ajouter une capture audio système dans une évolution ultérieure.

## 4. Utiliser l'assistant pendant le cours

- La transcription apparaît dans le panneau latéral.
- Les fragments provisoires sont affichés en bleu ; les phrases finalisées sont ajoutées au texte.
- Clique sur **Je n'ai pas compris** pour obtenir une explication du dernier passage.
- Clique sur **Proposer une question** pour obtenir des formulations à poser à l'enseignant.
- Utilise **Copier pour Google Docs** puis colle le texte dans ton document, ou exporte un fichier `.txt`.

Les actions LLM sont déclenchées manuellement : le modèle ne reçoit pas chaque fragment audio en continu. C'est volontaire pour limiter la charge et éviter des appels répétés.

## Limites connues de cette première version

- Whisper n'est pas un moteur de streaming natif. Le backend retranscrit des fenêtres audio successives ; les fragments provisoires peuvent être corrigés avant la validation d'une phrase.
- La cible « moins d'une seconde » n'est pas garantie. La latence dépend du processeur/GPU et de la taille du modèle. La version actuelle privilégie une transcription exploitable plutôt qu'une promesse de temps réel strict.
- Les transcriptions sont conservées dans la mémoire du panneau tant qu'il reste ouvert. Exporte ou copie le texte avant de fermer le panneau.
- L'intégration Google Docs est limitée à la copie/au collage dans ce POC. L'écriture directe dans un document nécessitera ensuite OAuth et l'API Google Docs.
- La qualité dépend du volume de l'audio de l'onglet, du bruit, de la langue et de la qualité de la connexion audio.
- Respecte les règles de ton établissement et informe les participants lorsque la capture/transcription d'un cours est soumise à consentement.

## Dépannage

- **« Le serveur local ne répond pas »** : vérifie que le backend tourne sur `127.0.0.1:8000`.
- **Pas de transcription** : vérifie que l'onglet joue bien du son, que le volume n'est pas nul et que la bonne langue est configurée. Si le seuil vocal est trop élevé, diminue `VOICE_RMS_THRESHOLD` (par exemple à `100`) dans `.env`.
- **Le modèle est trop lent** : essaie `WHISPER_MODEL=tiny` ou utilise un GPU supporté.
- **Les boutons IA échouent** : démarre Ollama et vérifie que `qwen2.5:3b` est installé.
- **L'audio est coupé** : ferme puis rouvre l'onglet et redémarre la capture. L'extension route l'audio capturé vers la sortie pour garder le cours audible.

## API locale

- `GET /health` : état du backend.
- `WS /ws/transcribe` : reçoit des trames PCM16 mono 16 kHz et émet des événements JSON `status`, `partial`, `final`, `error` et `stopped`.
- `POST /api/assist` : `{"action":"explain"|"question","transcript":"...","selected_excerpt":"..."}`.


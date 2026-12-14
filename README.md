<div align="center">

# MaintiDoc

**Assistant documentaire de maintenance SAN — RAG multimodal (texte + images) avec réponses sourcées**

![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-backend-009688?logo=fastapi&logoColor=white)
![Streamlit](https://img.shields.io/badge/Streamlit-frontend-FF4B4B?logo=streamlit&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-workflow-1C3C3C)
![Qdrant](https://img.shields.io/badge/Qdrant-vector%20DB-DC244C)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

<img src="docs/screenshots/home.png" alt="Interface MaintiDoc" width="850">

</div>

---

## Le projet en bref

Un technicien pose une question sur un équipement (« Que signifie le voyant orange ? »).
MaintiDoc cherche dans les **manuels PDF indexés** (textes, tableaux **et** schémas), puis répond
**uniquement à partir de ces preuves**, avec les **citations** (document, page, figure).
S'il ne trouve pas de preuve, il le dit au lieu d'inventer.

Projet intégrateur — IA générative multimodale.

## Fonctionnalités

- 📄 **RAG multimodal** : texte et tableaux (BGE-M3) + schémas/images (CLIP), fusion **RRF**
- 🧭 **Workflow LangGraph** : validation → planification → recherche → génération → vérification des citations
- ✅ **Réponses JSON vérifiées** : chaque affirmation doit citer une preuve réellement retrouvée
- 🔐 **Comptes et rôles** : `reader`, `technician`, `admin` + accès par document
- 🛠️ **Historique de maintenance (MCP)** : équipements, interventions, tickets
- 🎫 **Tickets avec validation humaine** : l'IA propose, un humain approuve
- 🛡️ **Protection contre l'injection de prompt** dans les documents
- 🎙️ **Question vocale** (transcription locale)
- 📊 **Suivi des évaluations** avec MLflow (optionnel)
- 🧪 **Fine-tuning LoRA** de Qwen3-1.7B (pilote, notebooks Kaggle dans `finetuning/`)

## Architecture

```mermaid
flowchart LR
    U[👤 Utilisateur] --> F[Streamlit<br/>frontend :8501]
    F -->|HTTP + token| B[FastAPI<br/>backend :8000]

    subgraph Backend
        B --> W[Workflow LangGraph]
        W --> R[Recherche<br/>BGE-M3 + CLIP + RRF]
        W --> M[Serveur MCP<br/>historique & tickets]
        W --> G[Génération JSON<br/>+ vérification citations]
    end

    R --> Q[(Qdrant<br/>vecteurs)]
    M --> S[(SQLite<br/>maintenance)]
    G --> L{{LLM : Groq en ligne<br/>ou Ollama local}}
```

**Chemin d'une question**

```mermaid
flowchart LR
    A[Question] --> B[Validation] --> C[Plan] --> D[Recherche<br/>texte + images]
    D --> E{Preuves ?}
    E -- non --> X[« Pas de preuve »]
    E -- oui --> G[Génération] --> H[Vérification<br/>des citations] --> I[Réponse sourcée]
```

| Composant | Rôle |
|---|---|
| `app.py` | Interface Streamlit (chat, documents, tickets, admin) |
| `api.py` | API FastAPI, authentification, permissions |
| `workflow.py`, `planner.py` | Graphe LangGraph et planification |
| `ingest.py`, `extraction.py` | Extraction PDF (PyMuPDF, OCR) et indexation |
| `retrieval.py`, `reranker.py` | Recherche hybride texte + images, fusion RRF |
| `generation.py` | Appel LLM (Groq / Ollama), sortie JSON, validation |
| `mcp_server.py`, `maintenance_db.py` | Outils MCP : historique et tickets |
| `auth.py`, `doc_access.py` | Comptes, rôles, accès par document |

## Captures d'écran

| Connexion | Suivi des évaluations (MLflow) |
|---|---|
| <img src="docs/screenshots/login.png" width="420"> | <img src="docs/screenshots/mlflow.png" width="420"> |

## Démarrage rapide

**Prérequis** : Docker Desktop, ~8 Go de RAM libre, une clé API [Groq](https://console.groq.com)
(ou [Ollama](https://ollama.com) avec `qwen3:1.7b` pour un mode 100 % local).

```bash
git clone https://github.com/nfcr7/maintidoc.git
cd maintidoc
cp .env.example .env          # puis renseigner GROQ_API_KEY

docker compose build
docker compose --profile setup run --rm models-init --allow-download   # télécharge BGE-M3 et CLIP (une fois)
docker compose up -d

# Initialisation (une seule fois)
docker compose exec backend python maintenance_db.py init --seed-demo
docker compose exec backend python doc_access.py init
docker compose exec backend python auth.py create-user admin --role admin   # mot de passe demandé
```

Ouvrir **http://127.0.0.1:8501**, se connecter, puis importer un manuel PDF
(par exemple `Manuel_Maintenance_SAN_Projet_Integrateur.pdf`) depuis l'onglet d'administration.

> Sous Windows, `start_maintidoc.bat` démarre tout en un double-clic.
> Arrêt : `docker compose stop` (ne jamais utiliser `down -v`, qui efface les données).

Détails de déploiement, sauvegarde et restauration : [DEPLOYMENT.md](DEPLOYMENT.md).

## Stack

Python 3.11 · FastAPI · Streamlit · LangGraph · LlamaIndex · Qdrant · BGE-M3 · CLIP · PyMuPDF · Tesseract ·
Groq (`openai/gpt-oss-20b`) · Ollama (`qwen3:1.7b`) · MCP · SQLite · Docker Compose · MLflow

## Limites

Prototype pédagogique : il ne pilote aucun équipement. Avec Ollama sur CPU, une réponse prend environ 2 minutes.
Les manuels constructeurs utilisés pendant le projet ne sont pas inclus (droits d'auteur).

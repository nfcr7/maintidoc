# MaintiDoc — images de déploiement local (tâche 7.1). Deux cibles :
#   backend  : FastAPI (1 worker) + serveur MCP en sous-processus ; seul à charger les modèles, à lire la clé Groq
#              et à accéder aux bases.
#   frontend : Streamlit, client HTTP du backend uniquement (aucune base, aucune clé, aucun modèle).
# Python 3.11.9 = version du .venv fonctionnel. Aucune donnée, aucun compte, aucun cache de modèle, aucun secret dans
# l'image ; aucun argument de build secret.
ARG PYTHON_IMAGE=python:3.11.9-slim-bookworm

FROM ${PYTHON_IMAGE} AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN groupadd --system --gid 10001 maintidoc && useradd --system --uid 10001 --gid maintidoc --home /app maintidoc
WORKDIR /app

FROM base AS backend
COPY docker/requirements-backend.txt docker/constraints-linux.txt /tmp/req/
# torch CPU : même version que le poste Windows (2.14.1+cpu), depuis l'index PyTorch CPU ; puis le reste, figé.
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch==2.14.1+cpu \
 && pip install -r /tmp/req/requirements-backend.txt -c /tmp/req/constraints-linux.txt \
 && rm -rf /tmp/req
COPY api.py auth.py deterministic.py doc_access.py extraction.py generation.py ingest.py maintenance_db.py \
     maintidoc_tools.py mcp_client.py mcp_server.py ops_metrics.py planner.py qdrant_store.py reranker.py retrieval.py screening.py voice.py \
     versions.py workflow.py ./
COPY docker/entrypoint.sh docker/prepare_models.py docker/import_working_data.py docker/backup.py docker/restore.py \
     docker/healthcheck.py ./docker/
# Points de montage (volumes nommés) créés avec le bon propriétaire : un volume vide hérite de ces droits.
RUN chmod 0755 docker/entrypoint.sh \
 && mkdir -p /app/data/documents /app/data/auth /app/data/maintenance /app/data/uploads/tmp /models/huggingface /backups \
             /app/ops \
 && chown -R maintidoc:maintidoc /app/data /models /backups /app/ops
# llama-index transmet SON dossier de cache à sentence-transformers pour BGE-M3 : il pointe vers le même cache
# préparé (même révision BGE-M3 que le poste Windows). Caches annexes des bibliothèques : dossier temporaire inscriptible.
ENV HF_HOME=/models/huggingface LLAMA_INDEX_CACHE_DIR=/models/huggingface/hub XDG_CACHE_HOME=/tmp/maintidoc-cache \
    QDRANT_URL=http://qdrant:6333 MAINTIDOC_TESSDATA=/opt/tessdata MAINTIDOC_OPS_LOG_DIR=/app/ops
USER maintidoc
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 CMD ["python", "docker/healthcheck.py"]
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["python", "-m", "uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]

FROM base AS frontend
COPY docker/requirements-frontend.txt docker/constraints-linux.txt /tmp/req/
RUN pip install -r /tmp/req/requirements-frontend.txt -c /tmp/req/constraints-linux.txt && rm -rf /tmp/req
COPY app.py voice_ui.py ./
COPY docker/healthcheck.py ./docker/
ENV MAINTIDOC_API_URL=http://backend:8000
USER maintidoc
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python", "docker/healthcheck.py", "http://127.0.0.1:8501/_stcore/health"]
CMD ["python", "-m", "streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501", \
     "--server.headless=true", "--browser.gatherUsageStats=false"]

# Tâche 7.2 — suivi d'expériences FACULTATIF (profil Compose « tracking ») : image séparée du backend (aucune
# dépendance MLflow dans le service, aucun code applicatif, aucune base de comptes ni document).
FROM base AS mlflow
COPY docker/mlflow/requirements.txt docker/mlflow/constraints.txt /tmp/req/
RUN pip install -r /tmp/req/requirements.txt -c /tmp/req/constraints.txt && rm -rf /tmp/req
COPY docker/mlflow/import_evaluations.py docker/mlflow/backup_tracking.py docker/healthcheck.py ./docker/
RUN mkdir -p /mlflow/artifacts /backups && chown -R maintidoc:maintidoc /mlflow /backups
# Aucune télémétrie sortante ; aucun traçage automatique ni autologging (rien n'instrumente l'application).
# Exécuteur de tâches serveur (évaluateurs GenAI, 8 consommateurs huey, ~1,9 Go) désactivé : inutile ici et tué par
# la limite mémoire (mesuré : ~400 Mo sans, ~1,9 Go avec).
ENV MLFLOW_DISABLE_TELEMETRY=true DO_NOT_TRACK=true MLFLOW_SERVER_ENABLE_JOB_EXECUTION=false
USER maintidoc
EXPOSE 5000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD ["python", "docker/healthcheck.py", "http://127.0.0.1:5000/health"]
CMD ["mlflow", "server", "--host", "0.0.0.0", "--port", "5000", "--workers", "1", \
     "--backend-store-uri", "sqlite:////mlflow/mlflow.db", "--artifacts-destination", "/mlflow/artifacts", \
     "--serve-artifacts", "--allowed-hosts", "localhost:5000,127.0.0.1:5000,mlflow:5000,localhost,127.0.0.1,mlflow"]

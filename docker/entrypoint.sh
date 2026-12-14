#!/bin/sh
# MaintiDoc backend (tâche 7.1). Mode hors ligne Hugging Face activé SEULEMENT si le cache préparé est complet
# (marqueur écrit par docker/prepare_models.py après vérification) ; sinon laissé tel que configuré.
set -e
if [ -z "${HF_HUB_OFFLINE:-}" ]; then
  if [ -f "${HF_HOME:-/models/huggingface}/.maintidoc_models_ready" ]; then
    export HF_HUB_OFFLINE=1
  else
    echo "MaintiDoc : cache de modèles non préparé (docker/prepare_models.py) — mode hors ligne NON activé." >&2
  fi
fi
exec "$@"

"""Vérification de santé légère (tâche 7.1) : une requête HTTP locale, aucun modèle chargé, aucun appel Groq."""
import sys
import urllib.request

url = sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8000/health'
try:
    with urllib.request.urlopen(url, timeout=4) as r:
        sys.exit(0 if r.status == 200 else 1)
except Exception:
    sys.exit(1)

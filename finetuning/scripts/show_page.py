"""Affiche une page extraite (texte en colonnes + tableaux détectés) pour la vérification manuelle.
Usage : python finetuning/scripts/show_page.py <doc_key> <page> [--sorted]"""
import json, sys
from pathlib import Path
D = Path(__file__).resolve().parents[1] / 'extracted' / sys.argv[1]
n = int(sys.argv[2])
if '--sorted' in sys.argv:
    print(next(json.loads(l) for l in open(D / 'pages.jsonl', encoding='utf-8') if json.loads(l)['page'] == n)['text'])
else:
    c = next(json.loads(l) for l in open(D / 'pages_columns.jsonl', encoding='utf-8') if json.loads(l)['page'] == n)
    for k in ('full_width', 'left', 'right'):
        print(f'----- {k}\n{c[k]}')
for l in open(D / 'tables.jsonl', encoding='utf-8'):
    t = json.loads(l)
    if t['page'] == n:
        print(f"===== TABLE {t['id']} header={t['header']}")
        for r in t['data_rows']:
            print('   ', r)

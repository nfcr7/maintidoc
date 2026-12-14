"""Affiche des exemples du pilote (unités transmises + cible) pour la relecture humaine.
Usage : python finetuning/scripts/show_examples.py M08 M09 ... [--max-unit 400]"""
import json, sys
from pathlib import Path
ids = [a for a in sys.argv[1:] if not a.startswith('--')]
mx = int(sys.argv[sys.argv.index('--max-unit') + 1]) if '--max-unit' in sys.argv else 10**6
P = Path(__file__).resolve().parents[1] / 'pilot' / 'build_v3' / 'pilot_examples.jsonl'
for l in open(P, encoding='utf-8'):
    r = json.loads(l)
    if r['id'] not in ids:
        continue
    print('=' * 20, r['id'], r['split'], r['kind'], '|', r['question'])
    for u in r['evidence_units']:
        h = ('HDR{' + ' '.join(u['table_header'].split()) + '} ') if u['table_header'] else ''
        print(f"  [{u['unit_id']} p{u['page']}] {h}{' '.join(u['text'].split())[:mx]}")
    print('  TARGET', r['target']['status'])
    for c in r['target']['claims']:
        print('   -', c['text'], c['sources'])
    for k in ('clarification_question', 'missing_information'):
        if r['target'][k]:
            print('   ', k, ':', r['target'][k])

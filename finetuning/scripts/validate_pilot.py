"""MaintiDoc — tâches 8.1/8.1b : validation légère du jeu pilote SFT v3 (aucun réseau, aucun modèle chargé).

Vérifie :
  1. schéma : champs requis, rôles system/user/assistant, prompt système = generation.SYSTEM_PROMPT actuel,
     réponse assistant = JSON conforme à generation.output_schema(ID transmis) (jsonschema) ET generation.validate ;
  2. références : chaque ID cité existe parmi les unités transmises ET dans le message utilisateur ;
  3. provenance : SHA-256 des PDF originaux recalculé, chaque extrait texte retrouvé dans le texte extrait de sa page
     (texte ré-extrait par extraction.extract_pdf de PRODUCTION, sans nettoyage), chaque ligne de tableau identique à l'extraction, unités présentes dans
     le message utilisateur ;
  4. doublons exacts (ID, question, couple question+preuves, réponse) et questions quasi identiques (Jaccard) ;
  5. partitions : un groupe = une partition ; aucun passage source (page/intervalle de caractères, tableau) partagé
     entre partitions ; fichiers SFT = enregistrements ; empreinte du test gelé inchangée ;
  6. séparation avec l'évaluation existante (SAN-MAN-001) : aucune question identique ni proche ;
  7. budget de contexte (tokens comptés à la construction) ; absence de secrets / données de compte.
Ne vérifie PAS que la réponse est correcte : voir la relecture humaine (task_8_1_report.md).

Usage : .venv\\Scripts\\python finetuning\\scripts\\validate_pilot.py   (code 0 = tout passe)
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import jsonschema

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'finetuning' / 'scripts'))
import generation  # noqa: E402
import extraction  # noqa: E402
import ingest  # noqa: E402
import pymupdf  # noqa: E402
from build_pilot import V1, V2, load_doc, norm, source_text  # noqa: E402

BUILD = ROOT / 'finetuning' / 'pilot' / 'build_v3'
V1_TEST_SHA = '396b8f3ec7999c7a816194b3ec59cc42ceebca4a58610c1d905c7a7a5d39e9ba'   # test gelé v1 (tâche 8.1)
V2_SHA = {'train': '9876d27b4a9826971eecd79617418088d40da9eb29c7a13f61e7bc845defbac6',
          'validation': '4fc9a0789a09f7ce9b020dcbf9fe6991f00aa70004cb8a3004f7e314565316ae',
          'test': '13f81196f7685c65dc52a0c6a2f88ae830648b3f92c9d61be1e87c62f050aeae'}
RAW = ROOT / 'finetuning' / 'manuals_raw'
REQUIRED = ('id', 'family', 'document_id', 'document_sha256', 'group', 'kind', 'question', 'evidence_units',
            'target', 'messages', 'provenance', 'split', 'auto_checks')
SECRET = re.compile(r'gsk_[A-Za-z0-9]{8,}|Bearer\s+[A-Za-z0-9._-]{12,}|[\w.+-]+@[\w-]+\.[\w.]+|password|mot de passe|'
                    r'session_token|api[_-]?key', re.IGNORECASE)
results = []


def check(name, ok, detail=''):
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def words(s):
    return set(re.findall(r'\w+', s.lower()))


def jaccard(a, b):
    a, b = words(a), words(b)
    return len(a & b) / max(1, len(a | b))


def main() -> int:
    recs = [json.loads(l) for l in open(BUILD / 'pilot_examples.jsonl', encoding='utf-8')]
    manifest = json.loads((BUILD / 'split_manifest.json').read_text(encoding='utf-8'))
    check('Taille du pilote dans la cible 20–30', 20 <= len(recs) <= 30, len(recs))

    # 1. schéma
    bad = [r.get('id') for r in recs if any(k not in r for k in REQUIRED)]
    check('Champs requis présents', not bad, bad)
    roles = [r['id'] for r in recs if [m['role'] for m in r['messages']] != ['system', 'user', 'assistant']]
    check('Rôles system → user → assistant', not roles, roles)
    sysp = [r['id'] for r in recs if r['messages'][0]['content'] != generation.SYSTEM_PROMPT]
    check('Prompt système identique au prompt de production actuel (generation.SYSTEM_PROMPT)', not sysp, sysp)
    schema_err, val_err, tgt_err = [], [], []
    for r in recs:
        ids = [u['unit_id'] for u in r['evidence_units']]
        out = json.loads(r['messages'][2]['content'])
        try:
            jsonschema.validate(out, generation.output_schema(ids))
        except jsonschema.ValidationError as exc:
            schema_err.append((r['id'], exc.message[:80]))
        units = [{'unit_id': u['unit_id'], 'page': u['page'], 'document_id': r['document_id'],
                  'document_sha256': r['document_sha256'], 'extraction_method': 'native'} for u in r['evidence_units']]
        _, errors = generation.validate(r['messages'][2]['content'], units, r['document_id'], r['document_sha256'])
        if errors:
            val_err.append((r['id'], errors))
        if out != r['target']:
            tgt_err.append(r['id'])
    check('Réponse assistant conforme au schéma strict de génération (jsonschema, enum des ID transmis)',
          not schema_err, schema_err)
    check('Réponse assistant acceptée par generation.validate (production)', not val_err, val_err)
    check('Réponse assistant = cible enregistrée', not tgt_err, tgt_err)
    status_rules = [r['id'] for r in recs if
                    (r['target']['status'] == 'needs_clarification') != bool(r['target']['clarification_question'])
                    or (r['target']['status'] == 'insufficient_evidence' and not r['target']['missing_information'])]
    check('Cohérence statut / question de clarification / information manquante', not status_rules, status_rules)

    # 2. références
    missing = []
    for r in recs:
        user = r['messages'][1]['content']
        ids = {u['unit_id'] for u in r['evidence_units']}
        for c in r['target']['claims']:
            for s in c['sources']:
                if s not in ids or f'"id": "{s}"' not in user:
                    missing.append((r['id'], s))
    check('Chaque ID cité existe dans les unités transmises et dans le message utilisateur', not missing, missing)

    # 3. provenance
    inv = json.loads((ROOT / 'finetuning' / 'extracted_v2' / 'inventory.json').read_text(encoding='utf-8'))
    pdf_sha = {d['doc_key']: hashlib.sha256((RAW / d['file']).read_bytes()).hexdigest() for d in inv['documents']}
    check('PDF originaux inchangés (SHA-256 recalculé = inventaire)',
          all(pdf_sha[d['doc_key']] == d['sha256'] for d in inv['documents']), pdf_sha)
    check('SHA-256 des exemples = PDF source', all(r['document_sha256'] == pdf_sha[r['document_id']] for r in recs))
    docs = {k: load_doc(k) for k in pdf_sha}
    # 3b. alignement entraînement / production : pages utilisées ré-extraites par le code d'ingestion actuel
    diff, used = [], {(r['document_id'], p['page']) for r in recs for p in r['provenance']}
    for d in inv['documents']:
        with pymupdf.open(RAW / d['file']) as doc:
            for n in sorted(n for k, n in used if k == d['doc_key']):
                boxes = [t.bbox for t in doc[n - 1].find_tables().tables]
                if extraction.page_text(doc[n - 1], boxes)[0] != docs[d['doc_key']]['pages'][n]['text']:
                    diff.append((d['doc_key'], n))
    check(f'Texte des {len(used)} pages utilisées = extraction de production actuelle ({ingest.ingest_config()["extractor"]})',
          not diff and all(d['extractor'] == ingest.ingest_config()['extractor'] for d in inv['documents']), diff)
    prov_err = []
    for r in recs:
        d = docs[r['document_id']]
        user = r['messages'][1]['content']
        for p in r['provenance']:
            if p['kind'] == 'text':
                src = source_text(d, p['page'])
                evs = [e for e in r['evidence_units'] if e['unit_id'].startswith(p['chunk_id'] + '/')]
                # toutes les unités du passage, bout à bout, redonnent exactement l'extrait (rien d'omis ni d'ajouté)
                if not evs or norm(src[p['char_start']:p['char_end']]) != norm(' '.join(e['text'] for e in evs)):
                    prov_err.append((r['id'], p['chunk_id'], 'texte absent de la page extraite'))
            else:
                t = d['tables'][p['table_id']]
                rows = [u for u in r['evidence_units'] if u['unit_id'].startswith(p['chunk_id'] + '/R')]
                expected = [' | '.join(t['data_rows'][i]) for i in p['row_indices']]
                if [u['text'] for u in rows] != expected or any(u['table_header'] != ' | '.join(t['header'])
                                                                for u in rows):
                    prov_err.append((r['id'], p['table_id'], 'lignes de tableau différentes de l’extraction'))
        for u in r['evidence_units']:
            if json.dumps(generation._flat(u['text']), ensure_ascii=False)[1:-1] not in user:
                prov_err.append((r['id'], u['unit_id'], 'unité absente du message utilisateur'))
    check('Provenance : extraits = texte extrait de la page / lignes = tableau extrait ; unités dans le message',
          not prov_err, prov_err[:5])
    pages_ok = all(1 <= p['page'] <= docs[r['document_id']]['summary']['pages'] for r in recs for p in r['provenance'])
    check('Pages de provenance dans le document', pages_ok)

    # 4. doublons
    dup_ids = [k for k, v in Counter(r['id'] for r in recs).items() if v > 1]
    dup_q = [k for k, v in Counter(norm(r['question']).lower() for r in recs).items() if v > 1]
    dup_qe = [k for k, v in Counter((norm(r['question']), tuple(u['unit_id'] for u in r['evidence_units']))
                                    for r in recs).items() if v > 1]
    dup_a = [k for k, v in Counter(r['messages'][2]['content'] for r in recs).items() if v > 1]
    check('Aucun doublon exact (ID, question, question+preuves, réponse)', not (dup_ids or dup_q or dup_qe or dup_a),
          [dup_ids, dup_q, dup_qe, dup_a])
    near = [(a['id'], b['id'], round(jaccard(a['question'], b['question']), 2), a['split'] == b['split'])
            for i, a in enumerate(recs) for b in recs[i + 1:] if jaccard(a['question'], b['question']) >= 0.6]
    check('Aucune question quasi identique (Jaccard des mots ≥ 0,6) entre partitions différentes',
          not [n for n in near if not n[3]], [n for n in near if not n[3]])
    print(f'[INFO] Questions proches dans la même partition (même groupe ; relues : faits ou statuts différents) : '
          f'{[n[:3] for n in near if n[3]]}')

    # 5. partitions
    split_of_group = defaultdict(set)
    for r in recs:
        split_of_group[r['group']].add(r['split'])
    multi = {g: s for g, s in split_of_group.items() if len(s) > 1}
    check('Chaque groupe dans une seule partition', not multi, multi)
    spans = defaultdict(list)   # (doc, ressource) → [(split, début, fin, id)]
    for r in recs:
        for p in r['provenance']:
            if p['kind'] == 'text':
                spans[(r['document_id'], p['page'])].append((r['split'], p['char_start'], p['char_end'],
                                                                         r['id']))
            else:
                spans[(r['document_id'], p['table_id'])].append((r['split'], 0, 1, r['id']))
    leaks = []
    for key, lst in spans.items():
        for i, a in enumerate(lst):
            for b in lst[i + 1:]:
                if a[0] != b[0] and a[1] < b[2] and b[1] < a[2]:
                    leaks.append((key, a[3], b[3]))
    # contrôle complémentaire par contenu des unités
    texts = defaultdict(list)
    for r in recs:
        for u in r['evidence_units']:
            texts[norm(u['text'])].append((r['split'], r['id']))
    shared = [(t[:50], v) for t, v in texts.items() if len({s for s, _ in v}) > 1 and len(t) > 20]
    check('Aucun passage source ni tableau partagé entre partitions (intervalles et contenu des unités)',
          not leaks and not shared, (leaks + shared)[:5])
    fams = {s: {r['family'] for r in recs if r['split'] == s} for s in ('train', 'validation', 'test')}
    check('Les deux familles présentes dans chaque partition', all(len(v) == 2 for v in fams.values()), fams)
    v1 = json.loads((V1 / 'split_manifest.json').read_text(encoding='utf-8'))['splits']
    check('Partitions identiques à la version 1 (groupes et ID)',
          all(v1[s]['groups'] == m['groups'] and v1[s]['ids'] == m['ids'] for s, m in manifest['splits'].items()))
    v1_sha = hashlib.sha256((V1 / 'sft' / 'test.jsonl').read_bytes()).hexdigest()
    check('Test gelé v1 conservé intact et référencé par la version 2',
          v1_sha == V1_TEST_SHA == v1['test']['file_sha256'] == manifest['splits']['test']['supersedes']['file_sha256'],
          v1_sha[:16])
    sha = lambda folder, s: hashlib.sha256((folder / 'sft' / f'{s}.jsonl').read_bytes()).hexdigest()
    check('Version 2 conservée intacte', all(sha(V2, s) == h for s, h in V2_SHA.items()))
    check('Validation et test identiques à la version 2 (octet par octet)',
          all(sha(BUILD, s) == V2_SHA[s] for s in ('validation', 'test')))
    old = {r['id']: r for r in map(json.loads, open(V2 / 'pilot_examples.jsonl', encoding='utf-8'))}
    changed = [r['id'] for r in recs if r != old[r['id']]]
    texts_of = lambda r: [c['text'] for c in r['target']['claims']]
    m02 = next(r for r in recs if r['id'] == 'M02')
    check('Seul M02 change depuis la version 2, et seulement ses sources', changed == ['M02']
          and texts_of(m02) == texts_of(old['M02']) and m02['messages'][:2] == old['M02']['messages'][:2]
          and [n for n, (a, b) in enumerate(zip(m02['target']['claims'], old['M02']['target']['claims'])) if a != b] == [0, 3],
          [changed, m02['target']['claims'][0]['sources'], m02['target']['claims'][3]['sources']])
    check('Jeu étiqueté PILOT', manifest.get('label') == 'PILOT', manifest.get('version'))
    for split, m in manifest['splits'].items():
        data = (BUILD / 'sft' / f'{split}.jsonl').read_bytes()
        rows = [json.loads(l) for l in data.decode('utf-8').splitlines()]
        same = [x['id'] for x in rows] == m['ids'] == [r['id'] for r in recs if r['split'] == split]
        msgs = all(x['messages'] == next(r['messages'] for r in recs if r['id'] == x['id']) for x in rows)
        check(f'Fichier SFT {split}.jsonl = enregistrements ({len(rows)})', same and msgs)
        if m.get('frozen'):
            check('Test gelé : empreinte SHA-256 du fichier = manifeste',
                  hashlib.sha256(data).hexdigest() == m['file_sha256'], m['file_sha256'][:16])

    # 6. séparation avec l'évaluation existante
    eval_q = [c['question'] for c in json.loads((ROOT / 'eval' / 'task_6_1' / 'cases_v1.json')
                                                .read_text(encoding='utf-8'))['cases']]
    q21 = json.loads((ROOT / 'eval' / 'questions_task_2_1.json').read_text(encoding='utf-8'))
    eval_q += [q['question'] for q in (q21 if isinstance(q21, list) else q21.get('questions', [])) if 'question' in q]
    close = [(r['id'], round(jaccard(r['question'], q), 2)) for r in recs for q in eval_q
             if jaccard(r['question'], q) >= 0.5 or norm(q).lower() == norm(r['question']).lower()]
    check(f'Aucune question d’évaluation existante copiée ({len(eval_q)} questions SAN comparées)', not close, close)
    san = [r['id'] for r in recs if 'SAN-MAN-001' in json.dumps(r, ensure_ascii=False)]
    check('Aucune preuve ni réponse issue du manuel d’évaluation SAN-MAN-001', not san, san)

    # 7. budget, secrets
    over = [(r['id'], r['auto_checks']['prompt_tokens']) for r in recs
            if r['auto_checks']['prompt_tokens'] > r['auto_checks']['prompt_budget']
            or r['auto_checks']['target_tokens'] > r['auto_checks']['num_predict']]
    check('Prompt ≤ budget de production (num_ctx − num_predict − marge) et cible ≤ num_predict', not over, over)
    leaks_s = [(r['id'], m.group(0)) for r in recs for m in [SECRET.search(json.dumps(r, ensure_ascii=False))] if m]
    check('Aucun secret, jeton, adresse e-mail ni donnée de compte/session', not leaks_s, leaks_s)

    print(f'\n{sum(results)}/{len(results)} vérifications réussies')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())

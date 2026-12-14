"""Task 8.3: focused checks of the two manuals in the DEPLOYED backend (run inside the container through stdin).

  Get-Content docker\\test\\check_task_8_3.py | docker compose exec -T -e HF_HUB_OFFLINE=1 backend python - search
  Get-Content docker\\test\\check_task_8_3.py | docker compose exec -T -e HF_HUB_OFFLINE=1 backend python - answer LS-4850-FR

search : every document is current with the running ingest configuration; one search per manual (and SAN) returns
         hits whose provenance (document, version, page, file name, configuration) is correct; access decisions.
answer : one question through the real workflow, provider = local Ollama (no Groq call, no excerpt leaves the
         machine), model qwen3:1.7b (the default). Prints the validated claims with their sources.
Read only: nothing is written to the data volume.
"""
import functools
import json
import sys

import doc_access
import ingest
import retrieval
from qdrant_store import get_client

DOCS = {'LS-4850-FR': ('4850i_fr.pdf', "Quelle valeur minimale de résistance d'isolement faut-il mesurer avant la mise "
                                       'en service du moteur ?'),
        'KSB-ETANORM-FR': ('Notice-de-service-Etanorm.pdf', 'Quelle température maximale des paliers est admise en '
                                                            'fonctionnement sur la pompe ?'),
        'SAN-MAN-001': ('Manuel_Maintenance_SAN_Projet_Integrateur.pdf', 'Comment remplacer un disque défectueux ?')}
results = []


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(('PASS ' if ok else 'FAIL ') + name + (f'  ({detail})' if detail else ''))


def search():
    client = get_client()
    encoder = retrieval.load_text_encoder()
    for doc, (filename, question) in DOCS.items():
        sha = retrieval.current_version(doc)
        cur = ingest.read_current(doc)
        check(f'{doc}: current version uses the running configuration', cur and cur['ingest_config'] == ingest.INGEST_CONFIG_ID,
              f"{cur and cur['ingest_config']} / code {ingest.INGEST_CONFIG_ID}")
        hits = retrieval.search_text(client, encoder, question, doc, sha, top_k=5)
        check(f'{doc}: searchable', len(hits) == 5, f'{len(hits)} hits')
        prov = all(h['document_id'] == doc and h['document_sha256'] == sha and h['source_filename'] == filename
                   and h['ingest_config'] == ingest.INGEST_CONFIG_ID and isinstance(h.get('page'), int) for h in hits)
        check(f'{doc}: provenance of every hit (document, version, file, configuration, page)', prov)
        for h in hits[:3]:
            print(f"     #{h['rank']} p.{h['page']} {h['id']} score {h['score']:.3f}  {h.get('text', '')[:90]!r}")
        other = [d for d in DOCS if d != doc]
        leak = any(retrieval.search_text(client, encoder, question, o, retrieval.current_version(o), top_k=3)[0]
                   ['document_id'] != o for o in other)
        check(f'{doc}: searches stay inside their own document', not leak)
    # Access decisions: the SINGLE decision function of the API.
    users = {r: {'role': r, 'active': True} for r in ('admin', 'technician', 'reader')}
    for doc in ('LS-4850-FR', 'KSB-ETANORM-FR'):
        check(f'{doc}: no policy yet, admin only', doc_access.get_roles(doc) is None
              and doc_access.can_access(users['admin'], doc)
              and not doc_access.can_access(users['technician'], doc) and not doc_access.can_access(users['reader'], doc))
    check('SAN-MAN-001: reader and technician still allowed', doc_access.can_access(users['reader'], 'SAN-MAN-001')
          and doc_access.can_access(users['technician'], 'SAN-MAN-001'))
    check('inactive admin refused', not doc_access.can_access({'role': 'admin', 'active': False}, 'LS-4850-FR'))


def answer(doc):
    import workflow
    filename, question = DOCS[doc]
    sha = retrieval.current_version(doc)
    out = workflow.run_workflow(question, document_id=doc, document_sha256=sha, client=get_client(),
                                text_encoder=functools.cache(retrieval.load_text_encoder), provider='ollama', ollama_model='qwen3:1.7b')
    res = out.get('result') or {}
    ans = res.get('answer') or {}
    print('question:', question)
    print('status:', out.get('status'), '| provider:', res.get('provider'), res.get('model'), '| errors:', res.get('errors'))
    segments = {e['id'] for e in out.get('evidence') or []}
    # Validated claims carry their sources as resolved unit records (unit_id, document, version, page, text).
    for c in ans.get('claims', []):
        print('  -', c['text'])
        for s in c['sources']:
            numbers = [w for w in c['text'].replace(',', ' ').split() if any(ch.isdigit() for ch in w)]
            found = [n for n in numbers if n.strip('.') in s.get('text', '')]
            print(f"      source {s['unit_id']} | {s['document_id']} p.{s['page']} v{s['document_sha256'][:12]} | "
                  f"numbers of the claim found in this unit: {found or 'none'} of {numbers}")
    sourced = out.get('status') == 'answered' and ans.get('claims') and all(
        c['sources'] and all(s['document_id'] == doc and s['document_sha256'] == sha and s['chunk_id'] in segments
                             for s in c['sources']) for c in ans['claims'])
    check(f'{doc}: answered; every claim cites retrieved units of the current version (production validation)', sourced)
    print('NOTE: a valid citation does not prove that the unit supports the claim; see the number hint above.')
    print('timings:', out.get('timings'))


if __name__ == '__main__':
    search() if sys.argv[1] == 'search' else answer(sys.argv[2])
    print(f'{sum(results)}/{len(results)} passed')
    sys.exit(0 if all(results) else 1)

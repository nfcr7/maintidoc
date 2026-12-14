"""MaintiDoc — tâche 3.1 : recherche via le graphe vs retrieval.retrieve() direct, mêmes entrées (vraie recherche).

Qdrant + BGE-M3 (+ CLIP pour la requête visuelle) locaux, reranker OFF. AUCUNE génération : la fonction de
génération est remplacée par un bouchon qui enregistre l'appel sans contacter de fournisseur.
Le document indexé est résolu depuis le PDF courant (aucune écriture).

Usage : $env:HF_HUB_OFFLINE = "1" ; .venv\\Scripts\\python compare_task_3_1.py
"""
from __future__ import annotations

import hashlib
import json
import sys
import time

import retrieval
import workflow
from extraction import parse_pdf
from ingest import PROJECT_DIR
from qdrant_store import get_client

PDF = PROJECT_DIR / 'Manuel_Maintenance_SAN_Projet_Integrateur.pdf'
CASES = [('b03', 'Le disque B03 a-t-il un antécédent ?', ''),
         ('figure', 'Que montre le schéma des chemins Fibre Channel et du zoning ?', 'SAN fibre channel fabric zoning diagram')]
PROV = ('id', 'page', 'type', 'element_id', 'document_id', 'document_sha256', 'text_rank', 'extraction_method',
        'table_has_header', 'cut')


def fingerprint(res):
    return {'evidence': [{**{k: e.get(k) for k in PROV}, 'content_sha': hashlib.sha256(e['content'].encode()).hexdigest()}
                         for e in res['evidence']],
            'pages': [p['page'] for p in res['pages']], 'visual_hits': [h['id'] for h in res['visual_hits']],
            'text_hits': [h['id'] for h in res['text_hits']], 'visual_branch': res['visual_branch'],
            'images': [i['element_id'] for i in res['images']], 'state': list(res['state'])}


def main() -> int:
    data = PDF.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    texts, tables, images = parse_pdf(data, PDF.name)
    client = get_client()
    doc = retrieval.resolve_document(client, sha, [d['id'] for d in [*texts, *tables]], [d['id'] for d in images])
    t = time.time()
    enc = retrieval.load_text_encoder()
    print(f'BGE-M3 chargé en {time.time() - t:.1f} s ; document {doc} sha256 {sha[:16]}…')
    clip_cache, clip_loads = {}, []

    def clip():
        if 'm' not in clip_cache:
            clip_loads.append(time.time())
            clip_cache['m'] = retrieval.load_image_encoder()
        return clip_cache['m']

    stub_calls = []

    def stub_answer(question, evidence, images, document_id, document_sha256, **kw):
        stub_calls.append(len(evidence))
        return {'status': 'insufficient_evidence', 'answer': None, 'errors': ['[BOUCHON] génération non appelée'],
                'calls': [], 'drafts': [], 'provider_requested': kw['provider'], 'provider': None, 'model': None,
                'fallback': None, 'units_sent': [], 'budget': None, 'evidence_ids': [], 'seconds': 0.0}

    ok_all, report = True, {}
    for name, question, vq in CASES:
        loads_before = len(clip_loads)
        t = time.time()
        direct = retrieval.retrieve(client, question, vq, doc, sha, text_encoder=enc, image_encoder=clip,
                                    top_pages=3, max_images=0, config={'rerank': False})
        t_direct = time.time() - t
        t = time.time()
        graph = workflow.run_workflow(question, vq, document_id=doc, document_sha256=sha, client=client,
                                      text_encoder=lambda: enc, image_encoder=clip, provider='groq',
                                      settings={'groq_key': '', 'groq_model': 'x', 'groq_configured': False},
                                      answer_fn=stub_answer)
        t_graph = time.time() - t
        a, b = fingerprint(direct), fingerprint(graph['retrieval'])
        same = a == b
        ok_all &= same and graph['selected_tool'] == ('multimodal_retrieval' if vq else 'text_retrieval')
        if not vq:
            ok_all &= len(clip_loads) == loads_before == 0
        report[name] = {'question': question, 'visual_query': vq, 'selected_tool': graph['selected_tool'],
                        'identical_evidence_and_provenance': same, 'evidence_ids': [e['id'] for e in a['evidence']],
                        'pages': a['pages'], 'visual_hits': a['visual_hits'], 'clip_loaded': bool(clip_loads),
                        'direct_s': round(t_direct, 2), 'graph_retrieval_s': graph['timings']['retrieval_s'],
                        'graph_total_s': round(t_graph, 2), 'trace': graph['trace']}
        print(f"[{'PASS' if same else 'FAIL'}] {name} : outil {graph['selected_tool']} · {len(a['evidence'])} preuves · "
              f"pages {a['pages']} · visuels {a['visual_hits'][:3]} · direct {t_direct:.2f} s / graphe "
              f"{graph['timings']['retrieval_s']} s · CLIP chargé : {bool(clip_loads)}")
        if not same:
            for k in a:
                if a[k] != b[k]:
                    print(f'   diffère : {k}')
    print(f'Appels du bouchon de génération : {len(stub_calls)} (aucun fournisseur contacté)')
    out = PROJECT_DIR / 'eval' / 'task_3_1_compare.json'
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    print(f"{'OK' if ok_all else 'ÉCHEC'} — détails : {out}")
    return 0 if ok_all else 1


if __name__ == '__main__':
    sys.exit(main())

"""MaintiDoc — tâche 3.2 : petite évaluation EN DIRECT (Groq) du graphe complet, séquentielle.

Vraie recherche (Qdrant + BGE-M3, CLIP si le plan choisit le multimodal), reranker OFF, fournisseur « groq »
explicite (une limite de débit s'affiche comme erreur : aucun repli local lourd, aucune relance). Une pause fixe
sépare les soumissions (limite de 8 000 tokens/minute du compte) : ce n'est pas une relance.
Aucune réponse attendue n'est codée : les sorties sont enregistrées pour une évaluation manuelle.

Usage : $env:HF_HUB_OFFLINE = "1" ; .venv\\Scripts\\python evaluate_task_3_2.py [--pause 65] [--case b03 ...]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time

import generation
import retrieval
import workflow
from extraction import parse_pdf
from ingest import PROJECT_DIR
from qdrant_store import get_client

PDF = PROJECT_DIR / 'Manuel_Maintenance_SAN_Projet_Integrateur.pdf'
CASES = {   # questions de la base 2.4b reprises à l'identique, plus une question de figure sans requête visuelle
    'b03': ('Le disque B03 a-t-il un antécédent ?', None),
    # réponse utilisée seulement SI une clarification est demandée (saisie de test, pas une réponse attendue)
    'orange': ('Que signifie le voyant orange sur le SAN-LAB 2000 ?', 'Le code d’alarme affiché est AL-02.'),
    'figure': ('Quel schéma du manuel montre les chemins entre les serveurs et la baie, et que représente-t-il ?', None),
    'absente': ('Quelle est la procédure de mise à jour du firmware des switches Brocade ?', None),
    'clarification': ('Que dois-je faire pour cette alerte ?', 'Il s’agit de l’alerte AL-01 affichée sur la baie.'),
    # ajouté après les deux premiers passages (aucune clarification obtenue avec « cette alerte ») :
    'clarification_code': ('Ce code est-il grave ?', 'Il s’agit du code AL-03.'),
}
OUT = PROJECT_DIR / 'eval' / 'task_3_2_live.json'


def summary(res):
    r = res.get('result') or {}
    ans = r.get('answer') or {}
    return {'status': res['status'], 'errors': res['errors'], 'plan': res.get('plan'), 'plan_info': res.get('plan_info'),
            'selected_tool': res.get('selected_tool'), 'rounds': res.get('rounds'), 'round_count': res.get('round'),
            'calls': res['calls'], 'call_count': len(res['calls']), 'budget_exhausted': res.get('budget_exhausted'),
            'evidence_ids': [e['id'] for e in res.get('evidence') or []],
            'visual_hits': [h['id'] for h in (res.get('retrieval') or {}).get('visual_hits', [])],
            'images_shown_not_sent': [d['element_id'] for d in (res.get('retrieval') or {}).get('page_images', [])],
            'claims': [{'text': c['text'], 'sources': [{'unit_id': s['unit_id'], 'text': s['text'], 'header': s['header']}
                                                       for c_s in [c['sources']] for s in c_s]}
                       for c in ans.get('claims', [])],
            'clarification_question': ans.get('clarification_question'),
            'missing_information': ans.get('missing_information'),
            'provider': r.get('provider'), 'model': r.get('model'), 'fallback': r.get('fallback'),
            'budget': r.get('budget'), 'timings': res['timings'], 'trace': res['trace']}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--case', nargs='*', choices=list(CASES), default=list(CASES))
    ap.add_argument('--pause', type=int, default=65)
    args = ap.parse_args()
    settings = generation.load_settings()
    if not settings['groq_configured']:
        print('GROQ_API_KEY absente : évaluation en direct impossible.')
        return 2
    data = PDF.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    texts, tables, images = parse_pdf(data, PDF.name)
    client = get_client()
    doc = retrieval.resolve_document(client, sha, [d['id'] for d in [*texts, *tables]], [d['id'] for d in images])
    cache = {}

    def lazy(name, loader):
        def get():
            if name not in cache:
                cache[name] = loader()
            return cache[name]
        return get
    text_enc, clip = lazy('bge', retrieval.load_text_encoder), lazy('clip', retrieval.load_image_encoder)
    report = json.loads(OUT.read_text(encoding='utf-8')) if OUT.exists() else {}
    first = True

    def submit(question, followup=False):
        nonlocal first
        if not first:
            print(f'   pause {args.pause} s (limite de tokens/minute)…', flush=True)
            time.sleep(args.pause)
        first = False
        res = workflow.run_workflow(question, '', document_id=doc, document_sha256=sha, client=client,
                                    text_encoder=text_enc, image_encoder=clip, provider='groq', settings=settings,
                                    followup=followup)
        s = summary(res)
        print(f"   {s['status']} · plan {s['plan_info'] and s['plan_info']['source']} · outil {s['selected_tool']} · "
              f"tours {s['round_count']} · appels {s['call_count']} · {s['timings']}", flush=True)
        return res, s

    for name in args.case:
        question, reply = CASES[name]
        print(f'== {name} : {question}', flush=True)
        res, s = submit(question)
        entry = {'question': question, 'submission': s}
        if reply is not None:
            pend = workflow.pending_clarification(res)
            entry['clarification_asked'] = bool(pend)
            if pend:
                follow = workflow.followup_question(pend, reply)
                print(f'   réponse de l’utilisateur : {reply}', flush=True)
                _, s2 = submit(follow, followup=True)
                entry.update(reply=reply, followup_question=follow, followup_submission=s2)
        report[name] = entry
        OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    print(f'Résultats : {OUT}')
    return 0


if __name__ == '__main__':
    sys.exit(main())

"""Tests sans clé de la tâche 2.4b : unités de preuve, validation des références, routage des fournisseurs.

Tout est simulé (MOCK) : aucune requête Groq ni Ollama, aucune donnée Qdrant. Seul le tokenizer Qwen3 local est
chargé. Ces tests ne valent PAS vérification d'un fournisseur réel.
Usage : .venv\\Scripts\\python verify_task_2_4b.py
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

import httpx

import generation as g

DOC, SHA = 'TEST-GEN', 'a' * 64
KEY = 'gsk_TEST_ONLY_NOT_A_REAL_KEY_123'
results = []


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def ev(id_, page, typ, content, rank, method='native', header=True, sha=SHA):
    return {'id': id_, 'page': page, 'type': typ, 'content': content, 'element_id': id_.rsplit('-C', 1)[0],
            'document_id': DOC, 'document_sha256': sha, 'text_rank': rank, 'extraction_method': method,
            'table_has_header': header if typ == 'tableau' else None}


TABLE = 'Ticket | Date | Unite | Suite\nT-001 | 2030-01-05 | Pompe P1 | Joint remplace\nT-002 | 2030-02-11 | Vanne V4 | 0'
TEXT = ('1. Pompes\n\n\n\nLa pompe P1 alimente le circuit secondaire. Elle est\n\n surveillee par le capteur PX-12.\n\n\n'
        'Le voyant bleu indique un mode test.\n\n\n\nPage 2')
EVIDENCE = [ev('P01-TAB01-C00', 1, 'tableau', TABLE, 1), ev('P02-TEXT-C00', 2, 'texte', TEXT, 2),
            ev('P03-TAB01-C00', 3, 'tableau', 'A | B\n1 | 2', 3, header=False)]
UNITS = g.build_units(EVIDENCE)
U = {u['unit_id']: u for u in UNITS}
SETTINGS = {'groq_key': KEY, 'groq_model': 'openai/gpt-oss-20b', 'groq_configured': True}
NO_KEY = {'groq_key': '', 'groq_model': 'openai/gpt-oss-20b', 'groq_configured': False}


def out(status='answered', claims=(), clar='', missing=''):
    return json.dumps({'status': status, 'claims': list(claims), 'clarification_question': clar,
                       'missing_information': missing})


GOOD = out(claims=[{'text': 'T-001 (2030-01-05) : joint de la pompe P1 remplacé.', 'sources': ['P01-TAB01-C00/R1']}])


def validate(raw, units=UNITS):
    return g.validate(raw, units, DOC, SHA)


def main() -> int:
    tok = g.load_tokenizer(g.DEFAULT_MODEL)

    # 1. Unités de preuve et correspondance avec la source.
    check('Unités = extraits originaux exacts, lignes entières, provenance des métadonnées',
          all(u['text'] in next(e['content'] for e in EVIDENCE if e['id'] == u['chunk_id']) for u in UNITS)
          and all(u['document_id'] == DOC and u['document_sha256'] == SHA and u['page'] for u in UNITS),
          str(list(U)))
    check('Tableau avec en-tête : une unité par ligne, en-tête stocké joint (valeur 0 conservée)',
          U['P01-TAB01-C00/R2']['text'] == 'T-002 | 2030-02-11 | Vanne V4 | 0'
          and U['P01-TAB01-C00/R1']['header'] == 'Ticket | Date | Unite | Suite')
    check('Tableau sans en-tête connu : segment gardé en une unité, aucun en-tête inventé',
          U['P03-TAB01-C00/T']['header'] is None and U['P03-TAB01-C00/T']['text'] == 'A | B\n1 | 2')
    check('Texte : titre court rattaché, passage multi-lignes non coupé, identifiants intacts',
          'PX-12' in U['P02-TEXT-C00/P1']['text'] and U['P02-TEXT-C00/P1']['text'].startswith('1. Pompes'),
          str([g._flat(u['text']) for u in UNITS if u['chunk_id'] == 'P02-TEXT-C00']))
    long_text = '\n\n'.join(f'Ligne {i} : code ZX-{i:03d} vérifié sans anomalie particulière.' for i in range(40))
    lu = g.build_units([ev('P09-TEXT-C00', 9, 'texte', long_text, 1)])
    check('Passage long découpé en fin de ligne seulement (≤ 600 caractères), aucun code coupé',
          len(lu) > 1 and all(len(g._flat(u['text'])) <= g.UNIT_MAX_CHARS for u in lu)
          and all(re.fullmatch(r'(Ligne \d+ : code ZX-\d{3} vérifié sans anomalie particulière\.\s*)+', u['text'])
                  for u in lu), f'{len(lu)} unités')
    msgs = g.build_messages('q', UNITS)
    check('Prompt : ID d’unités et en-tête du tableau présents (unité JSON dans le bloc de données non fiables)',
          '{"id": "P01-TAB01-C00/R1", "text": "T-001' in msgs[1]['content']
          and '"table_header": "Ticket | Date | Unite | Suite"' in msgs[1]['content'])
    schema = g.output_schema(list(U))

    def strict_ok(node):
        if isinstance(node, dict):
            if node.get('type') == 'object' and (node.get('additionalProperties') is not False
                                                  or set(node.get('required', [])) != set(node['properties'])):
                return False
            return all(strict_ok(v) for v in node.values())
        return all(strict_ok(v) for v in node) if isinstance(node, list) else True
    check('Schéma compatible mode strict (additionalProperties false, tous champs requis, ID en enum)',
          strict_ok(schema) and schema['properties']['claims']['items']['properties']['sources']['items']['enum'] == list(U))

    # 2. Validation des références.
    v, errs = validate(GOOD)
    s = v['claims'][0]['sources'][0] if v else {}
    check('Réponse valide : ID résolu vers extrait original, en-tête, page, document, version',
          v and s['text'] == 'T-001 | 2030-01-05 | Pompe P1 | Joint remplace' and s['header'].startswith('Ticket')
          and s['page'] == 1 and s['document_sha256'] == SHA, str(errs))
    v, errs = validate(out(claims=[{'text': 'Fait.', 'sources': ['P01-TAB01-C00/R9']}]))
    check('ID inconnu : rejeté', v is None and 'inconnu' in errs[0], errs[0] if errs else '')
    v, errs = validate(out(claims=[{'text': 'La pompe P1 a un incident.', 'sources': []}]))
    check('Affirmation factuelle sans source : rejetée', v is None and 'sans source' in errs[0], errs[0] if errs else '')
    v, errs = validate(out(claims=[{'text': 'Quelle pompe ?', 'sources': ['P01-TAB01-C00/R1']}]))
    check('Question placée dans claims : rejetée (une question n’est pas une affirmation)', v is None)
    v, _ = validate(out(status='needs_clarification', clar='Quelle unité : pompe P1 ou vanne V4 ?'))
    check('Clarification sans affirmation ni citation forcée : acceptée', v and v['status'] == 'needs_clarification'
          and v['claims'] == [])
    v, _ = validate(out(status='insufficient_evidence', missing='Aucun historique pour la vanne V9.'))
    check('Preuve insuffisante sans affirmation : acceptée', v and v['status'] == 'insufficient_evidence')
    bad = {'JSON tronqué': '{"status": "answered", "claims": [', 'texte libre': 'Oui.', 'liste': '[]',
           'statut inconnu': out(status='yes'), 'claims non-liste': json.dumps({'status': 'answered', 'claims': 'x'}),
           'answered vide': out(), 'clarification vide': out(status='needs_clarification'),
           'insuffisant vide': out(status='insufficient_evidence'),
           'sources non-liste': out(claims=[{'text': 'x', 'sources': 'P01-TAB01-C00/R1'}])}
    rejected = {k: validate(r)[0] is None for k, r in bad.items()}
    check('JSON / schéma mal formés : tous rejetés', all(rejected.values()), str(rejected))
    v, errs = validate(out(claims=[{'text': 'La pompe P1 a été remplacée en 2031.', 'sources': ['P02-TEXT-C00/P2']}]))
    check('LIMITE : ID valide mais extrait sans rapport → ACCEPTÉ (la validation ne juge pas le sens)',
          v is not None and not errs)
    other = g.build_units([ev('P01-TAB01-C00', 1, 'tableau', TABLE, 1, sha='b' * 64)])
    check('Unité d’une autre version : provenance rejetée', validate(GOOD, other)[0] is None)
    ocr = g.build_units([ev('P04-TEXT-C00', 4, 'texte', 'Incident INC-542 sur le disque CO7.', 1, method='ocr')])
    v, _ = g.validate(out(claims=[{'text': 'Incident INC-542 sur CO7.', 'sources': ['P04-TEXT-C00/P1']}]), ocr, DOC, SHA)
    check('OCR : avertissement conservé, extrait original non corrigé (CO7)', v and len(v['ocr_warnings']) == 1
          and 'CO7' in v['claims'][0]['sources'][0]['text'] and 'OCR' in g.build_messages('q', ocr)[1]['content'])
    v, _ = validate(out(claims=[{'text': 'Incident T‑001 du 2030‑01‑05.', 'sources': ['P01-TAB01-C00/R1']}]))
    check('Tirets typographiques du modèle normalisés dans le texte (T-001), extrait source inchangé',
          v and v['claims'][0]['text'] == 'Incident T-001 du 2030-01-05.'
          and v['claims'][0]['sources'][0]['text'] == U['P01-TAB01-C00/R1']['text'])
    extra = json.loads(GOOD)
    extra['answer'] = 'Texte libre contradictoire.'
    check('Rendu depuis les affirmations validées uniquement', 'contradictoire' not in g.render_text(validate(json.dumps(extra))[0]))

    # 3. Routage des fournisseurs (MOCK).
    log = []

    def ollama(*outputs):
        seq = list(outputs)

        def call(messages, model, schema, *, num_ctx, num_predict):
            log.append(('ollama', messages))
            o = seq.pop(0)
            if isinstance(o, Exception):
                raise o
            return o, {'seconds': 0, 'prompt_tokens': g.count_tokens(tok, messages), 'completion_tokens': 5, 'finish': 'stop'}
        return call

    def groq(*outputs):
        seq = list(outputs)

        def call(messages, model, schema, *, key):
            log.append(('groq', messages))
            o = seq.pop(0)
            if isinstance(o, Exception):
                raise o
            return o, {'seconds': 0, 'prompt_tokens': 100, 'completion_tokens': 5, 'finish': 'stop'}
        return call

    def model_ok(key, model):
        log.append(('check', model))

    def model_raises(kind):
        def f(key, model):
            log.append(('check', model))
            raise g.ProviderError(kind, f'simulé {kind}')
        return f

    def forbidden(*a, **k):
        raise AssertionError('Groq ne doit pas être appelé')

    def run(provider, settings=SETTINGS, o=None, q=None, check_model=model_ok, **kw):
        log.clear()
        return g.answer('Historique de la pompe P1 ?', EVIDENCE, [], DOC, SHA, provider=provider, settings=settings,
                        call_ollama=o or ollama(GOOD), call_groq=q or groq(GOOD), check_groq_model=check_model,
                        tokenizer=tok, **kw)

    r = run('ollama', q=forbidden, check_model=forbidden)
    check('[MOCK] Mode ollama (clé configurée) : aucune requête Groq, ni vérification de modèle',
          r['status'] == 'answered' and r['provider'] == 'ollama' and [x[0] for x in log] == ['ollama'])
    r = run('groq', settings=NO_KEY, o=forbidden)
    check('[MOCK] Mode groq sans clé : erreur de configuration, aucun appel, pas de repli',
          r['status'] == 'provider_error' and r['error_kind'] == 'config' and not log)
    for kind in ('auth', 'rate_limit', 'unavailable'):
        r = run('groq', q=groq(g.ProviderError(kind, f'simulé {kind}')), o=forbidden)
        check(f'[MOCK] Mode groq, erreur {kind} : affichée, aucun repli Ollama', r['status'] == 'provider_error'
              and r['error_kind'] == kind and r['fallback'] is None and len(r['calls']) == 1)
    r = run('groq', check_model=model_raises('config'), o=forbidden, q=forbidden)
    check('[MOCK] Modèle Groq indisponible pour le compte : erreur de configuration, aucun appel',
          r['status'] == 'provider_error' and r['error_kind'] == 'config' and not r['calls'])
    r = run('auto', settings=NO_KEY, q=forbidden)
    check('[MOCK] Auto sans clé : Ollama, repli étiqueté', r['provider'] == 'ollama' and 'non configuré' in r['fallback']
          and r['status'] == 'answered')
    r = run('auto', q=groq(g.ProviderError('unavailable', 'simulé réseau')))
    check('[MOCK] Auto, Groq injoignable : repli Ollama étiqueté, 2 appels au total',
          r['provider'] == 'ollama' and 'indisponible' in r['fallback'] and len(r['calls']) == 2
          and [c['provider'] for c in r['calls']] == ['groq', 'ollama'] and r['status'] == 'answered')
    r = run('auto', q=groq(g.ProviderError('rate_limit', 'simulé 429')))
    check('[MOCK] Auto, limite de débit Groq : repli Ollama étiqueté', r['provider'] == 'ollama' and r['fallback'])
    r = run('auto', check_model=model_raises('unavailable'), q=forbidden)
    check('[MOCK] Auto, vérification du modèle injoignable : repli Ollama, 1 appel', r['provider'] == 'ollama'
          and r['fallback'] and len(r['calls']) == 1)
    for kind in ('auth', 'config', 'request'):
        r = run('auto', q=groq(g.ProviderError(kind, f'simulé {kind}')), o=forbidden)
        check(f'[MOCK] Auto, erreur {kind} : pas de repli silencieux', r['status'] == 'provider_error'
              and r['error_kind'] == kind and r['fallback'] is None)
    bad_ref = out(claims=[{'text': 'Fait.', 'sources': []}])
    r = run('auto', q=groq(bad_ref, GOOD), o=forbidden)
    check('[MOCK] Auto, contenu Groq invalide : réparation Groq (pas de repli), 2 appels',
          r['status'] == 'answered' and [c['provider'] for c in r['calls']] == ['groq', 'groq']
          and r['calls'][1]['attempt'] == 'réparation' and 'REJETÉE' in log[-1][1][-1]['content'])
    r = run('groq', q=groq(bad_ref, bad_ref, GOOD))
    check('[MOCK] Invalide après réparation : validation_failed, aucun 3e appel, aucune réponse',
          r['status'] == 'validation_failed' and len(r['calls']) == 2 and r['answer'] is None)
    r = run('auto', q=groq(g.ProviderError('unavailable', 'x')), o=ollama(bad_ref, GOOD))
    check('[MOCK] Repli puis contenu invalide : arrêt à 2 tentatives (pas de réparation en plus)',
          r['status'] == 'validation_failed' and len(r['calls']) == 2)
    r = run('groq', q=groq(GOOD, GOOD))
    check('[MOCK] Réponse valide : 1 seul appel (aucune réparation de routine)', len(r['calls']) == 1)

    def no_tokenizer(*a, **k):
        raise AssertionError('tokenizer Qwen utilisé pour Groq')
    log.clear()
    r = g.answer('q', EVIDENCE, [], DOC, SHA, provider='groq', settings=SETTINGS, call_groq=groq(GOOD),
                 check_groq_model=model_ok, tokenizer=type('T', (), {'apply_chat_template': no_tokenizer})())
    check('[MOCK] Budget Groq : estimation majorée, pas le tokenizer Qwen', r['status'] == 'answered'
          and 'estimation' in r['budget']['counter'])
    big = [ev(f'P{i:02d}-TEXT-C00', i, 'texte', f'Segment {i} ' + 'mot ' * 150, i) for i in range(1, 7)]   # 5.x : invite système plus longue (règles données/autorité)
    r = g.answer('q', big, [], DOC, SHA, provider='ollama', settings=SETTINGS, tokenizer=tok, num_ctx=2048,
                 num_predict=512, call_ollama=ollama(out(claims=[{'text': 'Le segment 1 existe.',
                                                                   'sources': ['P01-TEXT-C00/P1']}])))
    om = r['budget']['omitted']
    check('[MOCK] Budget Ollama exact : segments entiers retirés du moins bien classé et signalés',
          r['status'] == 'answered' and om and om[0]['chunk_id'] == 'P06-TEXT-C00'
          and r['budget']['prompt_tokens'] <= r['budget']['limit'], str([o['chunk_id'] for o in om]))

    # 4. Couche HTTP Groq (MOCK httpx) : correspondance des erreurs, corps strict, une seule requête.
    seen = []

    def transport(status, body=None, headers=None, exc=None):
        def handler(request):
            seen.append(request)
            if exc:
                raise exc
            return httpx.Response(status, json=body or {}, headers=headers or {})
        return httpx.MockTransport(handler)
    ok_body = {'choices': [{'message': {'content': GOOD}, 'finish_reason': 'stop'}],
               'usage': {'prompt_tokens': 900, 'completion_tokens': 120}}
    seen.clear()
    raw, meta = g.call_groq([{'role': 'user', 'content': 'q'}], 'openai/gpt-oss-20b', schema, key=KEY,
                            transport=transport(200, ok_body))
    sent = json.loads(seen[0].content)
    check('[MOCK HTTP] Requête : json_schema strict, 1 requête, usage relevé',
          raw == GOOD and len(seen) == 1 and sent['response_format']['json_schema']['strict'] is True
          and sent['response_format']['type'] == 'json_schema' and meta['prompt_tokens'] == 900
          and seen[0].headers['authorization'] == f'Bearer {KEY}')
    mapping = {}
    for status, hdr in ((401, {}), (403, {}), (429, {'retry-after': '7'}), (503, {}), (500, {}), (400, {})):
        seen.clear()
        try:
            g.call_groq([{'role': 'user', 'content': 'q'}], 'm', schema, key=KEY,
                        transport=transport(status, {'error': {'message': 'détail'}}, hdr))
        except g.ProviderError as exc:
            mapping[status] = (exc.kind, len(seen), KEY not in str(exc))
    check('[MOCK HTTP] Erreurs : 401/403 auth, 429 rate_limit, 5xx unavailable, 400 request ; 1 requête ; clé jamais citée',
          {k: v[0] for k, v in mapping.items()} == {401: 'auth', 403: 'auth', 429: 'rate_limit', 503: 'unavailable',
                                                    500: 'unavailable', 400: 'request'}
          and all(v[1] == 1 and v[2] for v in mapping.values()), str(mapping))
    try:
        g.call_groq([{'role': 'user', 'content': 'q'}], 'm', schema, key=KEY,
                    transport=transport(0, exc=httpx.ConnectError('refusé')))
        kind = None
    except g.ProviderError as exc:
        kind = exc.kind
    check('[MOCK HTTP] Réseau coupé : unavailable', kind == 'unavailable')
    g._model_checks.clear()
    try:
        g.check_groq_model(KEY, 'openai/gpt-oss-20b', transport=transport(200, {'data': [{'id': 'autre/modele'}]}))
        kind = None
    except g.ProviderError as exc:
        kind = exc.kind
    g.check_groq_model(KEY, 'openai/gpt-oss-20b', transport=transport(200, {'data': [{'id': 'openai/gpt-oss-20b'}]}))
    check('[MOCK HTTP] Disponibilité du modèle : absent → config ; présent → accepté', kind == 'config')

    # 5. Configuration, cache, protections conservées.
    with tempfile.TemporaryDirectory() as d:
        env = Path(d) / '.env'
        env.write_text('AUTRE=1\nGROQ_API_KEY=\n', encoding='utf-8')
        empty = g.load_settings(env)
        env.write_text('AUTRE=1\nGROQ_API_KEY="abc"\nMAINTIDOC_GROQ_MODEL=x/y\n', encoding='utf-8')
        filled = g.load_settings(env)
    import os
    saved_env = os.environ.pop('GROQ_API_KEY', None)
    check('Configuration : clé vide = non configuré ; clé et modèle lus depuis .env',
          not empty['groq_configured'] and filled['groq_configured'] and filled['groq_key'] == 'abc'
          and filled['groq_model'] == 'x/y')
    if saved_env is not None:
        os.environ['GROQ_API_KEY'] = saved_env
    base = dict(provider='auto', groq_model='openai/gpt-oss-20b', ollama_model='qwen3:1.7b', num_ctx=4096,
                num_predict=1024, groq_configured=True)
    k0 = g.answer_key('q', EVIDENCE, [], ('s', 1, None), **base)
    variants = [dict(base, provider='groq'), dict(base, groq_model='openai/gpt-oss-120b'),
                dict(base, ollama_model='qwen3:4b'), dict(base, num_ctx=8192), dict(base, groq_configured=False)]
    check('Cache : la clé change avec fournisseur, modèles, réglages, configuration, question, preuves et révision',
          all(g.answer_key('q', EVIDENCE, [], ('s', 1, None), **v) != k0 for v in variants)
          and g.answer_key('q2', EVIDENCE, [], ('s', 1, None), **base) != k0
          and g.answer_key('q', EVIDENCE[:1], [], ('s', 1, None), **base) != k0
          and g.answer_key('q', EVIDENCE, [], ('s', 2, None), **base) != k0)
    # Tâche 3.1 : la génération est appelée par workflow.generate (graphe LangGraph), plus par app.py.
    wf = Path('workflow.py').read_text(encoding='utf-8')
    node = wf.index('def generate(')
    gen = wf.index('ctx.answer_fn(', node)
    check('Protections de version conservées (workflow.generate) : check_unchanged avant ET après la génération (statique)',
          node < wf.find('check_unchanged(', node) < gen and wf.find('check_unchanged(', gen) > gen
          and 'generation.answer(' not in Path('app.py').read_text(encoding='utf-8'))
    root = Path(g.__file__).parent
    check('.env ignoré par Git ; .env.example sans vraie clé',
          '.env' in (root / '.gitignore').read_text(encoding='utf-8').split()
          and 'your_groq_api_key_here' in (root / '.env.example').read_text(encoding='utf-8'))
    src = Path(g.__file__).read_text(encoding='utf-8')
    check('Aucun code, ID ou numéro de page du manuel SAN dans generation.py',
          not re.search(r'B03|INC-\d|SAN-LAB|P0\d-TAB|AL-0\d|FIG-0\d', src))

    print(f'\n{sum(results)} réussis, {len(results) - sum(results)} échoués')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())

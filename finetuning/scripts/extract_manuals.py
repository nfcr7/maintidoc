"""MaintiDoc — tâche 8.1 : inventaire et extraction des manuels de fine-tuning (aucune ingestion Qdrant).

Réutilise extraction.extract_pdf (texte natif, tableaux PyMuPDF, OCR Tesseract seulement sur page sans texte natif).
Les PDF originaux (finetuning/manuals_raw) sont lus en lecture seule ; leurs SHA-256 sont vérifiés avant/après.
Sorties : finetuning/extracted_v2/<doc_key>/{pages.jsonl, tables.jsonl, images.json, summary.json} et inventory.json
Tâche 8.1b : le texte vient UNIQUEMENT de l'extraction partagée (colonnes comprises) ; finetuning/extracted/ = version 1 conservée.

Usage : .venv\\Scripts\\python finetuning\\scripts\\extract_manuals.py
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import pymupdf  # noqa: E402
import extraction  # noqa: E402
import ingest  # noqa: E402  (configuration d'extraction enregistrée ; aucune ingestion)

RAW = ROOT / 'finetuning' / 'manuals_raw'
OUT = ROOT / 'finetuning' / 'extracted_v2'
# Métadonnées documentaires RELEVÉES dans les PDF (pages citées) ; vérifiées par inventory_checks ci-dessous.
DOCS = {
    '4850i_fr.pdf': {'doc_key': 'LS-4850-FR', 'family': 'moteur_electrique',
                     'manufacturer_evidence': 'Leroy-Somer', 'revision_evidence': '4850 fr - 2026.05 / i'},
    'Notice-de-service-Etanorm.pdf': {'doc_key': 'KSB-ETANORM-FR', 'family': 'pompe_centrifuge',
                                      'manufacturer_evidence': 'KSB', 'revision_evidence': '1311.8/06-FR'},
}
STOP = {'fr': {'le', 'la', 'les', 'des', 'du', 'et', 'est', 'pour', 'dans', 'une', 'sur', 'avec', 'doit', 'être'},
        'en': {'the', 'and', 'of', 'to', 'is', 'for', 'with', 'must', 'be', 'on', 'this', 'are'},
        'de': {'der', 'die', 'das', 'und', 'ist', 'für', 'mit', 'nicht', 'den', 'werden', 'oder'}}


def lang(text: str) -> str:
    words = Counter(re.findall(r"[a-zàâäçéèêëîïôöùûüß]+", text.lower()))
    scores = {k: sum(words[w] for w in v) for k, v in STOP.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] >= 3 else 'indéterminé'


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    found = sorted(RAW.glob('*.pdf'))
    before = {p.name: sha(p) for p in found}
    inventory = []
    for p in found:
        meta = DOCS.get(p.name)
        if meta is None:
            print(f'{p.name} : non décrit dans DOCS, ignoré (à inventorier)')
            continue
        data = p.read_bytes()
        res = extraction.extract_pdf(data, meta['doc_key'], ocr_mode='auto')
        doc = pymupdf.open(stream=data, filetype='pdf')
        full = '\n'.join(pg.get_text() for pg in doc)
        d = OUT / meta['doc_key']
        d.mkdir(exist_ok=True)
        text_by_page = {t['page']: t for t in res['texts']}
        page_rows = []
        for info in res['pages']:
            n = info['page']
            pg = doc[n - 1]
            txt = text_by_page.get(n, {}).get('text', '')
            page_rows.append({'page': n, 'extraction_method': info['extraction_method'],
                              'text_layout': info['text_layout'], 'language': lang(txt),
                              'chars': len(txt), 'vector_drawings': len(pg.get_drawings()),
                              'tables': sum(1 for t in res['tables'] if t['page'] == n),
                              'images': sum(1 for i in res['images'] if i['page'] == n), 'text': txt})
        with open(d / 'pages.jsonl', 'w', encoding='utf-8') as f:
            for r in page_rows:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
        with open(d / 'tables.jsonl', 'w', encoding='utf-8') as f:
            for t in res['tables']:
                f.write(json.dumps({k: t[k] for k in ('id', 'page', 'header', 'data_rows', 'extraction_method')},
                                   ensure_ascii=False) + '\n')
        (d / 'images.json').write_text(json.dumps(
            [{k: v for k, v in i.items() if k != 'bytes'} for i in res['images']], ensure_ascii=False, indent=1),
            encoding='utf-8')
        methods = Counter(r['extraction_method'] for r in page_rows)
        langs = Counter(r['language'] for r in page_rows)
        summary = {
            'file': p.name, **meta, 'sha256': before[p.name], 'bytes': len(data), 'pages': len(doc),
            'pdf_metadata': {k: doc.metadata.get(k) for k in ('title', 'creator', 'producer', 'creationDate',
                                                               'modDate')},
            'manufacturer_found_in_text': meta['manufacturer_evidence'] in full,
            'revision_found_in_text': meta['revision_evidence'] in full,
            'extractor': ingest.ingest_config()['extractor'], 'text_layout_rule': extraction.TEXT_LAYOUT_RULE,
            'two_column_pages': [r['page'] for r in page_rows if r['text_layout'] == 'two_column'],
            'page_methods': dict(methods), 'page_languages': dict(langs),
            'non_french_pages': [r['page'] for r in page_rows if r['language'] not in ('fr',)],
            'tables_detected': len(res['tables']),
            'tables_with_header': sum(1 for t in res['tables'] if t['header']),
            'raster_images': len(res['images']),
            'pages_with_vector_drawings': sum(1 for r in page_rows if r['vector_drawings'] > 20),
            'ocr': res['ocr'],
        }
        (d / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding='utf-8')
        inventory.append(summary)
        doc.close()
        print(json.dumps({k: summary[k] for k in ('doc_key', 'pages', 'page_methods', 'page_languages',
                                                  'non_french_pages', 'tables_detected', 'tables_with_header',
                                                  'raster_images', 'manufacturer_found_in_text',
                                                  'revision_found_in_text')}, ensure_ascii=False))
    after = {p.name: sha(p) for p in found}
    assert before == after, 'un PDF original a changé pendant l’extraction'
    (OUT / 'inventory.json').write_text(json.dumps({'originals_unchanged': before == after, 'documents': inventory},
                                                   ensure_ascii=False, indent=1), encoding='utf-8')
    print('originaux inchangés :', before == after)
    return 0


if __name__ == '__main__':
    sys.exit(main())

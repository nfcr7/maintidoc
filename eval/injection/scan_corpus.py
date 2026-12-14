"""Faux positifs du filtrage : examine en LECTURE SEULE toutes les unités indexées (Qdrant) et affiche celles signalées."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import generation as g, screening
from qdrant_client import QdrantClient
c = QdrantClient(url='http://127.0.0.1:6333')
off, n, hits = None, 0, []
while True:
    pts, off = c.scroll('maintidoc_text', limit=256, offset=off, with_payload=True)
    for pt in pts:
        pl = pt.payload
        ev = [{'id': pl['chunk_id'], 'type': 'tableau' if '-TAB' in pl['chunk_id'] else 'texte', 'content': pl['content'],
               'page': pl['page'], 'table_has_header': pl.get('table_has_header')}]
        for u in g.build_units(ev):
            n += 1
            r = screening.screen_text(u['text'] + ('\n' + u['header'] if u.get('header') else ''))
            if r:
                hits.append((pl['document_id'], u['unit_id'], [(h['code'], h['match']) for h in r]))
    if off is None:
        break
print(f'unités examinées : {n} ; signalées : {len(hits)}')
for h in hits:
    print('  ', h)

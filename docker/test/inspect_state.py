"""Task 8.3: read-only snapshot of the deployed data (run INSIDE the backend container through stdin).

  Get-Content docker\\test\\inspect_state.py | docker compose exec -T backend python - > snapshot.json

Prints JSON: documents and their current version, access policies, row counts of every SQLite table, Qdrant point
counts per document/version and the ingest configuration of the running code. No user names, passwords, tokens or
document text are printed.
"""
import collections
import json
import sqlite3
from pathlib import Path

import ingest
from qdrant_store import IMAGE_COLLECTION, TEXT_COLLECTION, get_client

DATA = Path('/app/data')
out = {'code_ingest_config': ingest.INGEST_CONFIG_ID, 'documents': {}, 'sqlite': {}, 'qdrant': {}}
for cur in sorted((DATA / 'documents').glob('*/current.json')):
    c = json.loads(cur.read_text(encoding='utf-8'))
    out['documents'][cur.parent.name] = {k: c.get(k) for k in ('document_sha256', 'source_filename', 'ingest_config',
                                                               'counts', 'state', 'pending_cleanup')}
for db in sorted(DATA.rglob('*.db')):
    con = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
    tables = [r[0] for r in con.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")]
    out['sqlite'][str(db.relative_to(DATA))] = {t: con.execute(f'select count(*) from "{t}"').fetchone()[0] for t in tables}
    if db.name == 'auth.db' and 'users' in tables:
        cols = [r[1] for r in con.execute('pragma table_info(users)')]
        if 'role' in cols:
            out['users_by_role'] = dict(collections.Counter(r[0] for r in con.execute('select role from users')))
    if db.name == 'document_policies.db':
        out['policies'] = {d: json.loads(r) for d, r in con.execute('select document_id, allowed_roles from document_policies')}
    con.close()
client = get_client()
for coll in (TEXT_COLLECTION, IMAGE_COLLECTION):
    counts, offset = collections.Counter(), None
    while True:
        pts, offset = client.scroll(coll, limit=1000, offset=offset, with_payload=['document_id', 'document_sha256',
                                                                                   'ingest_config'], with_vectors=False)
        counts.update(f"{p.payload.get('document_id')}|{(p.payload.get('document_sha256') or '')[:16]}|"
                      f"{p.payload.get('ingest_config')}" for p in pts)
        if offset is None:
            break
    out['qdrant'][coll] = dict(sorted(counts.items()))
print(json.dumps(out, indent=2, ensure_ascii=False))

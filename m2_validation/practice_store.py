"""Immutable private M2 artifacts on the existing Neon project.

The existing Python engine owns calculations. Hosted readers only deliver
verified publications. Market/source packets never enter public CI artifacts.
"""
import json, os
from datetime import datetime, timezone
from engine import canonical, digest

KINDS = frozenset(('configuration','source_packet','research','publication','receipt'))

def connection():
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    dsn=os.environ.get('M2_COLLECTOR_DATABASE_URL','')
    args=conninfo_to_dict(dsn)
    if (not args.get('host','').endswith('.neon.tech') or ',' in args['host']
        or args.get('dbname')!='neondb' or args.get('user')!='m2_source_collector'):
        raise ValueError('Existing private collector identity required')
    return psycopg.connect(dsn,sslmode='verify-full',sslrootcert='/etc/ssl/certs/ca-certificates.crt',
                           gssencmode='disable',prepare_threshold=None,connect_timeout=15)

def put(kind,name,payload):
    if kind not in KINDS or not isinstance(name,str) or not 1<=len(name)<=120:
        raise ValueError('Invalid private artifact')
    body=canonical(payload)
    if len(body.encode())>25_000_000:raise ValueError('Private artifact exceeds 25 MB')
    key=digest([kind,name,payload]);sha=digest(payload)
    with connection() as db:
        db.execute("SET LOCAL statement_timeout='60s'")
        db.execute('INSERT INTO m2_practice.artifacts(id,kind,name,payload,sha256) VALUES(%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING',
                   (key,kind,name,body,sha))
    with connection() as db:
        db.execute('SET TRANSACTION READ ONLY')
        row=db.execute('SELECT kind,name,payload,sha256 FROM m2_practice.artifacts WHERE id=%s',(key,)).fetchone()
        if not row or tuple(row)!=(kind,name,body,sha):raise RuntimeError('Private artifact readback failed')
    return key

def get(kind,name):
    if kind not in KINDS:raise ValueError('Invalid artifact kind')
    with connection() as db:
        db.execute('SET TRANSACTION READ ONLY')
        row=db.execute('SELECT id,payload,sha256 FROM m2_practice.artifacts WHERE kind=%s AND name=%s ORDER BY sequence DESC LIMIT 1',(kind,name)).fetchone()
    if not row:return None
    payload=json.loads(row[1])
    if digest(payload)!=row[2] or digest([kind,name,payload])!=row[0]:raise RuntimeError('Private artifact integrity failure')
    return payload


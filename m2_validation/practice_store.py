"""Immutable private M2 artifacts on the existing Neon project.

The existing Python engine owns calculations. Hosted readers only deliver
verified publications. Market/source packets never enter public CI artifacts.
"""
import base64, json, os, zlib
from datetime import datetime, timezone
from engine import canonical, digest

KINDS = frozenset(('configuration','source_packet','research','publication','receipt'))
MAX_STORED_BYTES = 25_000_000
MAX_EXPANDED_BYTES = 100_000_000
COMPRESS_THRESHOLD = 250_000
ENCODING = 'm2-zlib-base64-v1'

def encode_payload(kind, payload):
    """Lossless storage only; artifact IDs always describe the original JSON.

    Publications stay plain JSON for the existing Node reader. Large private
    source/research artifacts are compressed without discarding source text.
    """
    if isinstance(payload, dict) and '_m2_storage' in payload:
        raise ValueError('Reserved private storage envelope')
    body = canonical(payload)
    raw = body.encode('utf-8')
    if len(raw) > MAX_EXPANDED_BYTES:
        raise ValueError('Private artifact exceeds expanded size limit')
    if kind in ('source_packet', 'research') and len(raw) >= COMPRESS_THRESHOLD:
        packed = canonical({'_m2_storage': ENCODING, 'bytes': len(raw),
                            'data': base64.b64encode(zlib.compress(raw, 6)).decode('ascii')})
        if len(packed.encode('utf-8')) < len(raw):
            body = packed
    if len(body.encode('utf-8')) > MAX_STORED_BYTES:
        raise ValueError('Private artifact exceeds 25 MB stored size limit')
    return body

def decode_payload(body):
    """Read legacy JSON and bounded compressed artifacts; never trust size hints."""
    if not isinstance(body, str) or len(body.encode('utf-8')) > MAX_STORED_BYTES:
        raise ValueError('Invalid stored artifact size')
    payload = json.loads(body)
    if not isinstance(payload, dict) or '_m2_storage' not in payload:
        return payload
    if (set(payload) != {'_m2_storage', 'bytes', 'data'}
        or payload['_m2_storage'] != ENCODING
        or type(payload['bytes']) is not int
        or not 0 < payload['bytes'] <= MAX_EXPANDED_BYTES
        or not isinstance(payload['data'], str)):
        raise ValueError('Invalid private storage envelope')
    compressed = base64.b64decode(payload['data'], validate=True)
    decoder = zlib.decompressobj()
    raw = decoder.decompress(compressed, payload['bytes'] + 1)
    if (len(raw) != payload['bytes'] or not decoder.eof
        or decoder.unconsumed_tail or decoder.unused_data):
        raise ValueError('Compressed artifact size or stream mismatch')
    result = json.loads(raw.decode('utf-8'))
    if canonical(result).encode('utf-8') != raw:
        raise ValueError('Noncanonical compressed artifact')
    return result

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

def assert_available():
    """Fail before paid/rate-limited source downloads if the store is unavailable."""
    with connection() as db:
        db.execute('SET TRANSACTION READ ONLY')
        if tuple(db.execute('SELECT 1').fetchone() or ()) != (1,):
            raise RuntimeError('Private store preflight failed')

def put(kind,name,payload):
    if kind not in KINDS or not isinstance(name,str) or not 1<=len(name)<=120:
        raise ValueError('Invalid private artifact')
    body=encode_payload(kind,payload)
    key=digest([kind,name,payload]);sha=digest(payload)
    with connection() as db:
        db.execute("SET LOCAL statement_timeout='60s'")
        db.execute('INSERT INTO m2_practice.artifacts(id,kind,name,payload,sha256) VALUES(%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING',
                   (key,kind,name,body,sha))
    with connection() as db:
        db.execute('SET TRANSACTION READ ONLY')
        row=db.execute('SELECT kind,name,payload,sha256 FROM m2_practice.artifacts WHERE id=%s',(key,)).fetchone()
        if (not row or tuple(row[:2])!=(kind,name) or row[3]!=sha
            or decode_payload(row[2])!=payload):
            raise RuntimeError('Private artifact readback failed')
    return key

def get(kind,name):
    if kind not in KINDS:raise ValueError('Invalid artifact kind')
    with connection() as db:
        db.execute('SET TRANSACTION READ ONLY')
        row=db.execute('SELECT id,payload,sha256 FROM m2_practice.artifacts WHERE kind=%s AND name=%s ORDER BY sequence DESC LIMIT 1',(kind,name)).fetchone()
    if not row:return None
    payload=decode_payload(row[1])
    if digest(payload)!=row[2] or digest([kind,name,payload])!=row[0]:raise RuntimeError('Private artifact integrity failure')
    return payload


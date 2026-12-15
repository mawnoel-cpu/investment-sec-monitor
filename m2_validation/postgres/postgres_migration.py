"""Fixture-only SQLite -> PostgreSQL migration; no live collectors or broker writes."""
import argparse, hashlib, json, sqlite3, re, os
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import quote

ROOT=Path(__file__).parent
SCHEMA='m2_research'
VERSION='M2-0.6-fixture-1'
DDL=(ROOT/'postgres_schema.sql').read_text()

def canonical(v):return json.dumps(v,sort_keys=True,separators=(',',':'),allow_nan=False)
def digest(v):return hashlib.sha256(canonical(v).encode()).hexdigest()
def schema_specs():
    with sqlite3.connect(':memory:') as db:
        db.executescript(DDL)
        return {name:[r[1] for r in db.execute(f'PRAGMA table_info({name})')] for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY rowid")}
SPECS=schema_specs()

def snapshot_fixture(db):
    """Caller holds a SQLite read transaction. Do not transfer archive/source records."""
    if db.execute('PRAGMA quick_check').fetchone()[0]!='ok' or db.execute('PRAGMA foreign_key_check').fetchall():raise ValueError('Source integrity failure')
    actual={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    if actual!=set(SPECS):raise ValueError('Source table set differs from v0.5 schema')
    rows={}
    for table,columns in SPECS.items():
        if [r[1] for r in db.execute(f'PRAGMA table_info({table})')]!=columns:raise ValueError('Source column mismatch: '+table)
        values=[list(r) for r in db.execute(f'SELECT rowid,{",".join(columns)} FROM {table} ORDER BY rowid')]
        if 'mode' in columns and any(r[1+columns.index('mode')]!='FIXTURE' for r in values):raise ValueError('Only FIXTURE rows allowed; source/archive migration not authorised')
        for r in values:
            if r[0]<=0 or any(v is not None and not isinstance(v,str) for v in r[1:]):raise ValueError('Invalid source value types')
            for col in ('payload','request'):
                if col in columns:json.loads(r[1+columns.index(col)])
        rows[table]=values
    if not any(rows.values()):raise ValueError('Empty source')
    return rows

def manifest(rows):
    return {name:{'rows':len(values),'sha256':digest(values)} for name,values in rows.items()}

def pg_connect(dsn,*,local_test=False):
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    try:
        p=conninfo_to_dict(dsn)
        # Direct endpoint, no service files, no arbitrary connection options.
        if any(k in p for k in ('service','servicefile','options','hostaddr','passfile')):raise ValueError('Unsupported connection option')
        host=p.get('host','')
        if not host or ',' in host:raise ValueError('Single explicit TCP host required')
        if local_test:
            if host not in ('localhost','127.0.0.1','::1'):raise ValueError('Test mode is localhost only')
            return psycopg.connect(dsn,sslmode='disable',autocommit=True,connect_timeout=15)
        if p.get('sslmode')!='verify-full':raise ValueError('Remote database requires sslmode=verify-full and trusted CA')
        return psycopg.connect(dsn,autocommit=True,connect_timeout=15)
    except Exception as exc:
        # Do not print DSN, host, passwords or server error text.
        raise RuntimeError('PostgreSQL connection/configuration failed: '+type(exc).__name__) from None

def postgres_ddl():
    for ddl in DDL.split(';'):
        ddl=ddl.strip()
        if not ddl:continue
        name=re.match(r'CREATE TABLE (\w+)',ddl)[1]
        guard=", CHECK (mode='FIXTURE')" if 'mode' in SPECS[name] else ''
        yield ddl[:-1]+', ingest_seq BIGINT NOT NULL UNIQUE CHECK (ingest_seq>0)'+guard+')'

def read_manifest(conn):
    out={}
    for name,cols in SPECS.items():
        values=[list(x) for x in conn.execute(f'SELECT ingest_seq,{",".join(cols)} FROM {SCHEMA}.{name} ORDER BY ingest_seq')]
        out[name]={'rows':len(values),'sha256':digest(values)}
    return out

def migrate(conn,rows,*,inject_failure=False):
    """All-or-nothing schema + migration; never overwrite a different destination."""
    expected=manifest(rows); mid=digest([VERSION,expected]); total=sum(x['rows'] for x in expected.values())
    if set(rows)!=set(SPECS) or not total:raise ValueError('Missing or empty migration input')
    # Defense in depth: direct callers cannot bypass the fixture-only restriction.
    for table,cols in SPECS.items():
        if 'mode' in cols and any(r[1+cols.index('mode')]!='FIXTURE' for r in rows[table]):raise ValueError('Non-fixture migration input')
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('m2_research_migration_v1'))")
        conn.execute('SET LOCAL statement_timeout = \'60s\'')
        conn.execute(f'CREATE SCHEMA IF NOT EXISTS {SCHEMA}')
        conn.execute(f'SET LOCAL search_path TO {SCHEMA}, pg_catalog')
        tables={r[0] for r in conn.execute('SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname=%s',(SCHEMA,))}
        if tables:
            if tables!=set(SPECS)|{'migration_receipts'}:raise ValueError('Existing destination schema not recognised')
            old=conn.execute('SELECT id,version,payload FROM migration_receipts').fetchall()
            if len(old)!=1 or old[0][0]!=mid or old[0][1]!=VERSION or read_manifest(conn)!=expected:raise ValueError('Existing destination differs; no overwrite')
            result=json.loads(old[0][2]);return dict(result,repeated=True)
        for stmt in postgres_ddl():conn.execute(stmt)
        conn.execute('CREATE TABLE migration_receipts(id TEXT PRIMARY KEY,version TEXT NOT NULL,payload TEXT NOT NULL)')
        for name,cols in SPECS.items():
            if rows[name]:
                marks=','.join(['%s']*(len(cols)+1))
                with conn.cursor() as cur:cur.executemany(f'INSERT INTO {name}(ingest_seq,{",".join(cols)}) VALUES ({marks})',rows[name])
        if inject_failure:raise RuntimeError('Injected failure before commit')
        if read_manifest(conn)!=expected:raise RuntimeError('Destination readback mismatch')
        result={'id':mid,'schema_version':VERSION,'status':'COMPLETE_FIXTURE_ONLY','tables':expected,'row_count':total,'verified_at':datetime.now(timezone.utc).isoformat(),'decision_eligible':False,'repeated':False}
        conn.execute('INSERT INTO migration_receipts VALUES (%s,%s,%s)',(mid,VERSION,canonical(result)))
        if json.loads(conn.execute('SELECT payload FROM migration_receipts WHERE id=%s',(mid,)).fetchone()[0])!=result:raise RuntimeError('Receipt mismatch')
    return result

def migrate_file(path,dsn,*,local_test=False):
    uri='file:'+quote(str(Path(path).resolve()))+'?mode=ro'
    src=sqlite3.connect(uri,uri=True)
    try:
        src.execute('BEGIN'); rows=snapshot_fixture(src)
    finally:src.close()
    conn=pg_connect(dsn,local_test=local_test)
    try:
        receipt=migrate(conn,rows)
        # Reopen independently and verify committed results; no success on unverified output.
    finally:conn.close()
    conn=pg_connect(dsn,local_test=local_test)
    try:
        if read_manifest(conn)!=receipt['tables']:raise RuntimeError('Post-commit reopen readback mismatch')
        saved=conn.execute(f'SELECT payload FROM {SCHEMA}.migration_receipts WHERE id=%s',(receipt['id'],)).fetchone()
        if not saved or json.loads(saved[0])['tables']!=receipt['tables']:raise RuntimeError('Post-commit receipt missing')
    finally:conn.close()
    return dict(receipt,reopen_verified=True)

class ReadOnly:
    """Read-only facade for the existing desk's fixed SELECT statements, not a SQL API."""
    def __init__(self,conn):self.conn=conn
    def execute(self,sql,args=()):
        if not re.match(r'^\s*SELECT\b',sql,re.I) or ';' in sql:raise ValueError('Read-only queries only')
        return self.conn.execute(re.sub(r'\browid\b','ingest_seq',sql,flags=re.I).replace('?','%s'),args)

@contextmanager
def read_only(dsn,*,local_test=False):
    conn=pg_connect(dsn,local_test=local_test)
    try:
        with conn.transaction():
            conn.execute('SET TRANSACTION READ ONLY')
            conn.execute(f'SET LOCAL search_path TO {SCHEMA}, pg_catalog')
            conn.execute("SET LOCAL statement_timeout = '10s'")
            v=conn.execute('SELECT version FROM migration_receipts').fetchall()
            if v!=[(VERSION,)]:raise ValueError('Unexpected migration version')
            yield ReadOnly(conn)
    finally:conn.close()

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--source',required=True);a=p.parse_args()
    try:print(canonical(migrate_file(a.source,os.environ['M2_DATABASE_URL'])))
    except Exception as exc:raise SystemExit('Migration not certified: '+type(exc).__name__) from None

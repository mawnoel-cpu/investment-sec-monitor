"""PostgreSQL service test using only synthetic public fixtures. No provider keys."""
import copy, hashlib, json, os, sqlite3, tempfile
from pathlib import Path
import psycopg
from postgres_migration import DDL, SPECS, SCHEMA, digest, snapshot_fixture, manifest, pg_connect, migrate, migrate_file, read_manifest, read_only
ROOT=Path(__file__).parent
expected_hashes={'postgres_schema.sql':'5e91dc507830813fbd6ea0b7d0da2e0d3b74810c9a2e2f0b0d19a023407816cc','postgres_migration.py':'2a9a6c11d66f22177da03f3af2b4dc4de8486620ec4810659d8762348fbb9cf2'}
hashes={f:hashlib.sha256((ROOT/f).read_bytes()).hexdigest() for f in expected_hashes}
assert hashes==expected_hashes, hashes
dsn=os.environ['PG_FIXTURE_DSN']
stamp='2026-12-15T14:00:00+00:00'
j='{"synthetic":true,"decision_eligible":false}'
mode='FIXTURE'
# A bounded synthetic row for each table; deliberately sparse rowid values.
data={
'observations':('o',mode,'price','DEMO',stamp,stamp,stamp,'synthetic',j),
'receipts':('r',mode,'COMPLETE',j),
'decisions':('d',mode,stamp,j),
'decision_inputs':('d','o'),
'sec_snapshots':('ss',mode,'https://example.invalid',stamp,digest(json.loads(j)),j),
'sec_filings':(mode,'0000000001','fixture-accession','DEMO',stamp,j,'ss'),
'sec_facts':(mode,'sf','0000000001','fixture-accession',stamp,j,'ss'),
'sec_runs':('sr',mode,'COMPLETE',stamp,stamp,j),
'sec_run_snapshots':('sr','ss'),
'price_runs':('pr',mode,'COMPLETE',j),
'price_snapshots':('ps','pr',mode,'{}',stamp,digest(json.loads(j)),j),
'price_bars':(mode,'DEMO_PROVIDER','DEMO','2026-12-14','RAW','v',j,'ps'),
'macro_runs':('mr',mode,'COMPLETE',j),
'macro_batches':('mb','mr','DEMO',digest(json.loads(j)),j),
'macro_observations':(mode,'mo','v',j,'mb'),
'gmail_import_runs':('gr',mode,'COMPLETE',j),
'gmail_research':(mode,'ge','synthetic-message','synthetic-canonical',digest(json.loads(j)),j,'gr')
}
checks={}
with tempfile.TemporaryDirectory() as tmp:
    path=Path(tmp)/'test.sqlite'
    db=sqlite3.connect(path)
    db.execute('PRAGMA foreign_keys=ON')
    db.executescript(DDL)
    for i,(table,values) in enumerate(data.items(),10):
        db.execute(f'INSERT INTO {table}(rowid,{",".join(SPECS[table])}) VALUES ({",".join("?" for _ in range(len(values)+1))})',(i,*values))
    db.commit()
    rows=snapshot_fixture(db);db.close()
    conn=pg_connect(dsn,local_test=True)
    try:
        try:migrate(conn,rows,inject_failure=True);raise AssertionError('expected fault')
        except RuntimeError as e:assert str(e)=='Injected failure before commit'
        assert conn.execute("SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname=%s",(SCHEMA,)).fetchone()[0]==0
        checks['atomic_rollback']=True
    finally:conn.close()
    before=hashlib.sha256(path.read_bytes()).hexdigest()
    receipt=migrate_file(path,dsn,local_test=True)
    assert receipt['reopen_verified'] and receipt['tables']==manifest(rows) and receipt['row_count']==17
    assert hashlib.sha256(path.read_bytes()).hexdigest()==before
    checks['source_unchanged']=True;checks['all_17_table_hashes_match']=True;checks['reopen_readback']=True
    again=migrate_file(path,dsn,local_test=True);assert again['repeated'] and again['id']==receipt['id'];checks['idempotent']=True
    conn=pg_connect(dsn,local_test=True)
    try:
        bad=copy.deepcopy(rows);bad['observations'][0][-1]='{"changed":true}'
        try:migrate(conn,bad);raise AssertionError('expected conflict')
        except ValueError:pass
        assert read_manifest(conn)==manifest(rows);checks['different_destination_refused']=True
        bad=copy.deepcopy(rows);bad['observations'][0][2]='ARCHIVE'
        try:migrate(conn,bad);raise AssertionError('expected archive rejection')
        except ValueError:pass
        checks['nonfixture_refused']=True
        try:
            with conn.transaction():conn.execute("UPDATE m2_research.receipts SET mode='SOURCE'")
            raise AssertionError('expected mode constraint')
        except psycopg.errors.CheckViolation:pass
        checks['postgres_fixture_constraint']=True
        try:
            with conn.transaction():conn.execute("INSERT INTO m2_research.decision_inputs VALUES ('missing','o',999)")
            raise AssertionError('expected foreign key failure')
        except psycopg.errors.ForeignKeyViolation:pass
        checks['foreign_keys_enforced']=True
        try:
            with conn.transaction():conn.execute("INSERT INTO m2_research.gmail_research VALUES ('FIXTURE','new','synthetic-message','new-key','h','{}','gr',999)")
            raise AssertionError('expected duplicate rejection')
        except psycopg.errors.UniqueViolation:pass
        checks['gmail_unique_key_enforced']=True
        conn.execute("CREATE ROLE fixture_reader LOGIN PASSWORD 'fixture_reader_ci_only'")
        conn.execute("GRANT USAGE ON SCHEMA m2_research TO fixture_reader")
        conn.execute("GRANT SELECT ON ALL TABLES IN SCHEMA m2_research TO fixture_reader")
    finally:conn.close()
    reader_dsn='host=127.0.0.1 port=5432 dbname=m2_fixture user=fixture_reader password=fixture_reader_ci_only'
    with read_only(reader_dsn,local_test=True) as r:
        assert r.execute('SELECT payload FROM decisions ORDER BY rowid DESC LIMIT 1').fetchone()[0]==j
        assert r.execute('SELECT payload FROM observations WHERE id=?',('o',)).fetchone()[0]==j
        for t in ('sec_facts','price_bars','macro_observations','gmail_research'):
            assert r.execute(f'SELECT count(*) FROM {t} WHERE mode=?',(mode,)).fetchone()[0]==1
        checks['desk_selects_readback']=True
        try:r.execute('DELETE FROM observations');raise AssertionError('expected facade rejection')
        except ValueError:pass
        checks['read_only_facade']=True
        assert r.conn.execute('SHOW transaction_read_only').fetchone()[0]=='on'
        checks['read_only_transaction']=True
    conn=pg_connect(reader_dsn,local_test=True)
    try:
        try:conn.execute("UPDATE m2_research.receipts SET status='FAILED'");raise AssertionError('expected permission rejection')
        except psycopg.errors.InsufficientPrivilege:pass
        checks['reader_role_denies_writes']=True
    finally:conn.close()
report={'status':'PASS','checks':checks,'tables':17,'synthetic_rows':17,'code_hashes':hashes,'receipt':receipt,'scope':'ephemeral PostgreSQL; schema-sized synthetic rows; no external data; not hosted deployment or full HTTP integration'}
Path('postgres_validation_receipt.json').write_text(json.dumps(report,indent=2))
print('POSTGRES_VALIDATION '+json.dumps(report,separators=(',',':')),flush=True)

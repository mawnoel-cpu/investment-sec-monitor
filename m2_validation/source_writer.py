"""One-shot research ingestion using existing adapters, temporary SQLite and append-only Neon.
No market data, restricted FRED values, private mail, trades, or scheduled triggers.
"""
import os,json,sqlite3,sys
from datetime import datetime,timedelta,timezone
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
import sec_adapter as sec
import macro_adapter as macro
from engine import connect,canonical,digest

TABLES={
'sec_snapshots':('id mode url fetched_at sha256 payload','id'),
'sec_filings':('mode cik accession ticker first_seen payload snapshot_id','mode cik accession'),
'sec_facts':('mode id cik accession first_seen payload snapshot_id','mode id'),
'sec_runs':('id mode status started_at completed_at payload','id'),
'sec_run_snapshots':('run_id snapshot_id','run_id snapshot_id'),
'macro_runs':('id mode status payload','id'),
'macro_batches':('id run_id source sha256 payload','id'),
'macro_observations':('mode identity vintage payload batch_id','mode identity vintage')}
STABLE={'sec_filings':('first_seen','snapshot_id'),'sec_facts':('first_seen','snapshot_id'),'macro_observations':('batch_id',)}
FRED_ALLOWED=frozenset(('DGS2','DGS10','DFII10','DRTSCILM'))
SEC=tuple(k for k in TABLES if k.startswith('sec_'))
MACRO=tuple(k for k in TABLES if k.startswith('macro_'))
def read_rows(db,names):
    rows={}
    for name in names:
        cols=TABLES[name][0].split()
        rows[name]=[tuple(r) for r in db.execute('SELECT '+','.join(cols)+' FROM '+name+' ORDER BY rowid')]
        for r in rows[name]:
            v=dict(zip(cols,r))
            if 'mode' in v and v['mode']!='SOURCE': raise ValueError('SOURCE required')
            if name in ('sec_filings','sec_facts','sec_runs','macro_runs','macro_observations') and json.loads(v['payload']).get('decision_eligible') is not False: raise ValueError('decision gate')
            if name=='macro_batches':
                if v['source'] not in ('EIA','CFTC','FRED'):raise ValueError('restricted macro source')
                if v['source']=='FRED' and any(x.get('series') not in FRED_ALLOWED or x.get('source')!='FRED' for x in json.loads(v['payload'])['records'].values()):raise ValueError('restricted FRED batch')
            if name=='macro_observations':
                x=json.loads(v['payload'])
                if x['source'] not in ('EIA','CFTC','FRED') or (x['source']=='FRED' and x['series'] not in FRED_ALLOWED):raise ValueError('restricted macro observation')
            if name in ('sec_snapshots','macro_batches') and digest(json.loads(v['payload']))!=v['sha256']:raise ValueError('snapshot digest')
        if len(rows[name])>2000:raise ValueError('row budget')
    if sum(len(str(x).encode()) for rs in rows.values() for x in rs)>25_000_000:raise ValueError('25 MB batch budget')
    if db.execute('PRAGMA foreign_key_check').fetchall():raise ValueError('source integrity')
    return rows
def connect_pg():
    dsn=os.environ.get('M2_COLLECTOR_DATABASE_URL','')
    if not dsn:raise ValueError('collector secret missing')
    p=conninfo_to_dict(dsn)
    if set(p)-{'host','port','dbname','user','password','sslmode','channel_binding'}:raise ValueError('unsupported parameters')
    if not p.get('host','').endswith('.neon.tech') or ',' in p['host'] or p.get('dbname')!='neondb' or p.get('user')!='m2_source_collector' or not p.get('password'):raise ValueError('unexpected collector identity')
    return psycopg.connect(dsn,sslmode='verify-full',sslrootcert='/etc/ssl/certs/ca-certificates.crt',gssencmode='disable',prepare_threshold=None,connect_timeout=15)
def preflight(db):
    u,d,readable,insertable,other,create,admin,fixture,probe=db.execute("""SELECT current_user,current_database(),count(*) FILTER (WHERE has_table_privilege(current_user,format('%I.%I',schemaname,tablename),'SELECT')),count(*) FILTER (WHERE has_table_privilege(current_user,format('%I.%I',schemaname,tablename),'INSERT')),count(*) FILTER (WHERE has_table_privilege(current_user,format('%I.%I',schemaname,tablename),'UPDATE,DELETE,TRUNCATE,TRIGGER,REFERENCES')),has_schema_privilege(current_user,'m2_source','CREATE'),pg_has_role(current_user,'neon_superuser','MEMBER'),has_schema_privilege(current_user,'m2_research','USAGE'),(SELECT count(*) FROM m2_source.collector_probes WHERE id='M2-APPEND-ONLY-PROBE-001') FROM pg_tables WHERE schemaname='m2_source'""").fetchone()
    if (u,d,readable,insertable,other,create,admin,fixture,probe)!=('m2_source_collector','neondb',9,9,0,False,False,False,1):raise ValueError('permission or identity mismatch')
    if db.execute("SELECT rolcreatedb OR rolcreaterole OR rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()[0]:raise ValueError('elevated role')
    if db.info.get_parameters().get('sslmode')!='verify-full':raise ValueError('TLS policy')
def equal(name,expected,actual):
    cols=TABLES[name][0].split()
    if actual is None:return False
    return all(x==y for c,x,y in zip(cols,expected,actual) if c not in STABLE.get(name,()))
def queries(name):
    cols,keys=[v.split() for v in TABLES[name]]
    table=sql.Identifier('m2_source',name)
    select=sql.SQL('SELECT {} FROM {} WHERE {}').format(sql.SQL(',').join(map(sql.Identifier,cols)),table,sql.SQL(' AND ').join(sql.SQL('{}=%s').format(sql.Identifier(k)) for k in keys))
    insert=sql.SQL('INSERT INTO {} ({}) VALUES ({}) ON CONFLICT ({}) DO NOTHING').format(table,sql.SQL(',').join(map(sql.Identifier,cols)),sql.SQL(',').join(sql.Placeholder()*len(cols)),sql.SQL(',').join(map(sql.Identifier,keys)))
    return cols,keys,select,insert
def persist(rows):
    counts={}
    with connect_pg() as db:
        db.execute("SET LOCAL statement_timeout='60s'")
        preflight(db)
        for name,records in rows.items():
            cols,keys,select,insert=queries(name)
            new=0
            for record in records:
                args=tuple(record[cols.index(k)] for k in keys)
                new+=db.execute(insert,record).rowcount
                if not equal(name,record,db.execute(select,args).fetchone()):raise ValueError('immutable identity conflict or readback mismatch')
            counts[name]={'received':len(records),'inserted':new,'duplicates':len(records)-new}
    # New transaction verifies committed rows; never log values or passwords.
    with connect_pg() as db:
        db.execute('SET TRANSACTION READ ONLY')
        preflight(db)
        for name,records in rows.items():
            cols,keys,select,_=queries(name)
            for record in records:
                args=tuple(record[cols.index(k)] for k in keys)
                if not equal(name,record,db.execute(select,args).fetchone()):raise ValueError('postcommit readback mismatch')
    return counts
# One established benchmark issuer per legacy sector, with Apple retained.
# SEC adapter independently checks CIK and ticker against submissions.
UNIVERSE=(
('XLK','AAPL','0000320193'),('XLK','MSFT','0000789019'),
('XLC','META','0001326801'),('XLY','AMZN','0001018724'),
('XLP','WMT','0000104169'),('XLE','XOM','0002115436'),
('XLF','JPM','0000019617'),('XLV','LLY','0000059478'),
('XLI','CAT','0000018230'),('XLB','LIN','0001707925'),
('XLU','NEE','0000753308'),('XLRE','PLD','0001045609'))
FALLBACK=(('XLE','CVX','0000093410'),('XLU','SO','0000092122'),('XLRE','AMT','0001053507'))
UTILITY_FALLBACK=(('XLU','DUK','0001326160'),)
def run():
    with connect_pg() as pg:
        pg.execute('SET TRANSACTION READ ONLY')
        preflight(pg)
    since=(datetime.now(timezone.utc).date()-timedelta(days=90)).isoformat()
    result=[]
    # Separate issuer transactions and failure isolation; no unchecked bulk universe.
    scope=os.environ.get('M2_SOURCE_SCOPE','ALL')
    if scope not in ('ALL','MACRO_ONLY','SEC_FALLBACK','SEC_UTILITY','SEC_IDENTITY'):raise ValueError('scope')
    selected=UNIVERSE if scope=='ALL' else FALLBACK if scope=='SEC_FALLBACK' else UTILITY_FALLBACK if scope=='SEC_UTILITY' else (('XLE','XOM','0002115436'),) if scope=='SEC_IDENTITY' else ()
    for sector,ticker,cik in selected:
        try:
            with connect(':memory:') as db:
                sec.init_sec(db)
                sr=sec.collect(db,[{'ticker':ticker,'cik':cik}],since,mode='SOURCE')
                counts=persist(read_rows(db,SEC))
            item={'sector':sector,'ticker':ticker,'status':sr['status'],'counts':counts}
        except Exception as e:
            item={'sector':sector,'ticker':ticker,'status':'FAILED','error_type':type(e).__name__}
        result.append(item)
        print('ISSUER_INGESTION '+json.dumps(item,separators=(',',':')),flush=True)
    if scope in ('SEC_FALLBACK','SEC_UTILITY','SEC_IDENTITY'):
        report={'issuers_requested':len(selected),'issuers_complete':sum(x['status']=='COMPLETE' for x in result),'sectors_complete':sorted({x['sector'] for x in result if x['status']=='COMPLETE'}),'decision_eligible':False,'scope':'Bounded issuer correction or fallback; original receipts preserved'}
        print('FALLBACK_SOURCE_INGESTION '+json.dumps(report,separators=(',',':')),flush=True)
        if report['issuers_complete']!=len(selected):raise RuntimeError('Partial fallback coverage')
        return
    mr=None
    try:
        with connect(':memory:') as db:
            macro.init_macro(db)
            import ft_macro_pipeline as legacy
            legacy.FRED_SERIES={k:v for k,v in legacy.FRED_SERIES.items() if k in FRED_ALLOWED}
            macro.SERIES['FRED']={k:v for k,v in macro.SERIES['FRED'].items() if k in FRED_ALLOWED}
            if set(legacy.FRED_SERIES)!=FRED_ALLOWED or set(macro.SERIES['FRED'])!=FRED_ALLOWED:raise ValueError('FRED allowlist mismatch')
            loaders=macro.legacy_loaders()
            mr=macro.collect(db,loaders,mode='SOURCE')
            counts=persist(read_rows(db,MACRO))
        macro_report={'status':mr['status'],'counts':counts,'policy_exclusions':['BAMLH0A0HYM2','BAMLC0A0CM','NFCI','T10Y2Y'],'included_complete':mr['status']=='COMPLETE'}
    except Exception as e:
        macro_report={'status':'FAILED','error_type':type(e).__name__,'included_complete':False}
    sectors=sorted({x['sector'] for x in result if x['status']=='COMPLETE'})
    report={'issuers_requested':len(selected),'issuers_complete':sum(x['status']=='COMPLETE' for x in result),'sectors_complete':sectors,'macro':macro_report,'decision_eligible':False,'scope':'90-day SEC discovery and selected reported facts; FRED four public-domain series plus EIA/CFTC; provisional age'}
    print('EXPANDED_SOURCE_INGESTION '+json.dumps(report,separators=(',',':')),flush=True)
    if report['issuers_complete']!=len(selected) or (scope=='ALL' and len(sectors)!=11) or not macro_report['included_complete']:raise RuntimeError('Partial coverage; successful issuer commits preserved')
if __name__=='__main__':
    try:run()
    except Exception as e:raise SystemExit('Source ingestion not certified: '+type(e).__name__) from None

from pathlib import Path
import os,json
from contextlib import closing,contextmanager
from fastapi import FastAPI,HTTPException
from fastapi.responses import FileResponse
from engine import connect,init
from demo import run
from sec_adapter import init_sec,summary
ROOT=Path(__file__).parent
DB=Path(os.environ.get('M2_DB',str(ROOT/'research.sqlite')))
app=FastAPI(title='Trading desk — M2 research',version='0.22',docs_url=None,redoc_url=None)
from security import ResearchBoundary
app.add_middleware(ResearchBoundary)

@app.get('/api/v1/access')
def access():return {'access':'GRANTED','mode':'RESEARCH_ONLY','execution_authorized':False}

@app.get('/static/app.js')
def client_script():return FileResponse(ROOT/'static/app.js',media_type='text/javascript')

@app.get('/static/style.css')
def client_styles():return FileResponse(ROOT/'static/style.css',media_type='text/css')
@contextmanager
def reader(initializer=None):
    dsn=os.environ.get('M2_READ_DATABASE_URL')
    if dsn:
        from postgres_migration import read_only
        try:
            with read_only(dsn) as db:yield db
        except HTTPException:raise
        except Exception as exc:raise HTTPException(503,'PostgreSQL research read unavailable: '+type(exc).__name__) from None
    else:
        with closing(connect(DB)) as db:
            if initializer:initializer(db)
            yield db

@app.get('/api/v1/storage')
def storage():
    return {'backend':'POSTGRESQL_FIXTURE_READ_ONLY' if os.environ.get('M2_READ_DATABASE_URL') else 'SQLITE_LOCAL','live_eligible':False,'note':'Configuration indicator only; does not certify connectivity.'}

@app.get('/')
def home():return FileResponse(ROOT/'static/index.html')
@app.get('/api/v1/desk')
def desk():
    with reader(init) as db:
        d=db.execute('SELECT payload FROM decisions ORDER BY rowid DESC LIMIT 1').fetchone();r=db.execute('SELECT payload FROM receipts ORDER BY rowid').fetchall();n=db.execute("SELECT kind,COUNT(*) FROM observations WHERE mode='ARCHIVE' GROUP BY kind").fetchall()
    if not d:raise HTTPException(503,'No verified fixture decision; run demo.py first')
    return {'environment':'RESEARCH_ONLY','schema_version':'0.1','decision':json.loads(d[0]),'receipts':[json.loads(x[0]) for x in r],'archive_counts':dict(n),'live_eligible':False}
@app.get('/api/v1/evidence/{oid}')
def evidence(oid:str):
    with reader() as db:
        row=db.execute('SELECT payload FROM observations WHERE id=?',(oid,)).fetchone()
    if not row:raise HTTPException(404,'Unknown evidence ID')
    return json.loads(row[0])

@app.get('/api/v1/sec')
def sec_status():
    with reader(init_sec) as db:
        return summary(db)

@app.get('/api/v1/sec/records/{mode}')
def sec_records(mode:str, limit:int=20):
    if mode not in ('SOURCE','FIXTURE') or not 1<=limit<=100:
        raise HTTPException(400,'Use SOURCE or FIXTURE, limit 1–100')
    with reader(init_sec) as db:
        out={}
        for table in ('sec_filings','sec_facts'):
            rows=db.execute(f'SELECT payload,first_seen,snapshot_id FROM {table} WHERE mode=? ORDER BY first_seen DESC,rowid DESC LIMIT ?',(mode,limit)).fetchall()
            out[table]=[{'record':json.loads(r[0]),'first_seen':r[1],'snapshot_id':r[2]} for r in rows]
        return {'mode':mode,'decision_eligible':False,**out}

from price_adapter import init_prices, summary as price_summary, compare_run
@app.get('/api/v1/prices')
def prices_status():
    with reader(init_prices) as db:
        return price_summary(db)
@app.get('/api/v1/prices/compare')
def prices_compare(run_id:str,asset:str,benchmark:str,window:int=20):
    with reader(init_prices) as db:
        try:return compare_run(db,run_id,asset,benchmark,window)
        except (ValueError,RuntimeError) as exc:raise HTTPException(400,str(exc))

from macro_adapter import init_macro, summary as macro_summary
@app.get("/api/v1/macro")
def macro_status():
    with reader(init_macro) as db:
        return macro_summary(db)

from gmail_adapter import init_gmail,summary as gmail_summary
@app.get('/api/v1/gmail')
def gmail_status():
    with reader(init_gmail) as db:
        return gmail_summary(db)

from sector_strength import rank_sectors
@app.get('/api/v1/sector-strength')
def sector_strength(run_id:str,asof:str):
    with reader(init_prices) as db:
        try:return rank_sectors(db,run_id,asof)
        except (ValueError,RuntimeError,KeyError,TypeError) as exc:raise HTTPException(400,str(exc)) from None

from risk_analytics import macro_regime,financial_stress
@app.get('/api/v1/macro-regime')
def regime(run_id:str,asof:str):
    with reader(init_macro) as db:
        try:return macro_regime(db,run_id,asof)
        except (ValueError,KeyError,TypeError,ArithmeticError) as exc:raise HTTPException(400,str(exc)) from None
@app.get('/api/v1/financial-stress')
def stress(cik:str,accession:str,asof:str):
    with reader(init_sec) as db:
        try:return financial_stress(db,cik,accession,asof)
        except (ValueError,KeyError,TypeError,ArithmeticError) as exc:raise HTTPException(400,str(exc)) from None

from financial_diagnostics import diagnose
@app.get('/api/v1/financial-diagnostics')
def diagnostics(cik:str,accession:str,asof:str,start:str,prior_accession:str|None=None,prior_start:str|None=None):
    with reader(init_sec) as db:
        try:return diagnose(db,cik,accession,asof,start,prior_accession,prior_start)
        except (ValueError,KeyError,TypeError,ArithmeticError) as exc:raise HTTPException(400,str(exc)) from None

from valuation import annual_valuation
@app.get('/api/v1/valuation')
def valuation(cik:str,accession:str,run_id:str,instrument:str,asof:str,start:str):
    with reader() as db:
        try:return annual_valuation(db,cik,accession,run_id,instrument,asof,start)
        except (ValueError,KeyError,TypeError,ArithmeticError) as exc:raise HTTPException(400,str(exc)) from None
        except RuntimeError as exc:raise HTTPException(409,str(exc)) from None

from opportunity import assess
@app.post('/api/v1/opportunity-research')
def opportunity_research(request:dict):
    if os.environ.get('M2_READ_DATABASE_URL'):
        raise HTTPException(503,'Local fixture research only')
    with reader() as db:
        try:return assess(db,**request)
        except (ValueError,KeyError,TypeError,ArithmeticError,RuntimeError) as exc:raise HTTPException(400,str(exc)) from None

from decision_gate import review
@app.post('/api/v1/decision-preview')
def decision_preview(request:dict):
    if os.environ.get('M2_READ_DATABASE_URL'):
        raise HTTPException(503,'Local fixture research only')
    with reader() as db:
        try:
            research=assess(db,**request['research'])
            return review(research,request['portfolio'],request['proposal'],request['limits'],request['research']['asof'])
        except (ValueError,KeyError,TypeError,ArithmeticError,RuntimeError) as exc:raise HTTPException(400,str(exc)) from None

from integrated import run as integrated_run
@app.post('/api/v1/integrated-preview')
def integrated_preview(request:dict):
    if os.environ.get('M2_READ_DATABASE_URL'):
        raise HTTPException(503,'Local fixture research only')
    with reader() as db:
        try:return integrated_run(db,**request)
        except (ValueError,KeyError,TypeError,ArithmeticError,RuntimeError) as exc:raise HTTPException(400,str(exc)) from None

@app.get('/api/v1/source-research')
def source_research(asof:str|None=None):
    from source_research import live_summary
    from engine import iso
    if asof:
        try:iso(asof)
        except (ValueError,TypeError):raise HTTPException(400,'Offset-bearing asof required') from None
    try:return live_summary(asof)
    except Exception:raise HTTPException(503,'Live research unavailable') from None

@app.get('/api/v1/filing-reviews')
def filing_reviews(mode:str='SOURCE',limit:int=20):
    if mode not in ('SOURCE','FIXTURE') or not 1<=limit<=100:
        raise HTTPException(400,'Use SOURCE or FIXTURE, limit 1–100')
    if os.environ.get('M2_READ_DATABASE_URL'):
        raise HTTPException(503,'Original filing reviews are local until schema migration is verified')
    from engine import digest
    with reader() as db:
        if not db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='sec_document_reviews'").fetchone():
            return {'mode':mode,'decision_eligible':False,'reviews':[]}
        rows=db.execute('SELECT payload,sha256 FROM sec_document_reviews WHERE mode=? ORDER BY retrieved_at DESC,id LIMIT ?',(mode,limit)).fetchall()
        items=[]
        for payload,sha in rows:
            item=json.loads(payload)
            if digest(item)!=sha:raise HTTPException(503,'Original filing review integrity failure')
            items.append(item)
        return {'mode':mode,'decision_eligible':False,'reviews':items}

from paper_account import status as paper_status, check_limits as paper_check, ConflictError, IntegrityError

@app.get('/api/v1/paper-account')
def paper_account(account_id:str='PAPER-001'):
    if os.environ.get('M2_READ_DATABASE_URL'):
        raise HTTPException(503,'Practice account is local until its hosted migration is verified')
    with reader() as db:
        try:return paper_status(db,account_id)
        except IntegrityError:raise HTTPException(503,'Practice account integrity check failed') from None

@app.post('/api/v1/paper-limit-check')
def paper_limit_check(request:dict):
    if os.environ.get('M2_READ_DATABASE_URL'):
        raise HTTPException(503,'Practice account checks require the local validated store')
    with reader() as db:
        try:return paper_check(db,request)
        except ConflictError as exc:raise HTTPException(409,str(exc)) from None
        except IntegrityError:raise HTTPException(503,'Practice account integrity check failed') from None
        except (ValueError,KeyError,TypeError,ArithmeticError) as exc:raise HTTPException(400,str(exc)) from None

@app.get('/api/v1/paper-source-review')
def paper_source_review(account_id:str='PAPER-001'):
    if os.environ.get('M2_READ_DATABASE_URL'):
        raise HTTPException(503,'Source paper review requires the local validated store')
    from source_decision import latest
    with reader() as db:
        try:return latest(db,account_id)
        except (RuntimeError,ValueError):raise HTTPException(503,'Source paper review integrity check failed') from None

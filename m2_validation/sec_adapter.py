"""M2.1a: research-only EDGAR adapter; no legacy Sheets writes or trade access.
Adapted from ft_sec_pipeline.py: CIK/accession identity, paced retrieval, form filtering.
Financial facts are reported XBRL observations, NOT verified investment theses.
"""
from __future__ import annotations
import argparse, json, os, re, time, uuid, sqlite3
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote, urlparse
from decimal import Decimal, InvalidOperation
import requests
from engine import canonical, digest, iso, connect, init

FORMS = {'10-K','10-Q','8-K','20-F','40-F','6-K','3','4','5','SC 13D','SC 13G','SCHEDULE 13D','SCHEDULE 13G'}
FORMS |= {f+'/A' for f in FORMS}
TAGS = {'RevenueFromContractWithCustomerExcludingAssessedTax','Revenues','SalesRevenueNet','NetIncomeLoss','ProfitLoss','OperatingIncomeLoss','NetCashProvidedByUsedInOperatingActivities','PaymentsToAcquirePropertyPlantAndEquipment','PaymentsToAcquireProductiveAssets','CashAndCashEquivalentsAtCarryingValue','CashAndCashEquivalents','LongTermDebtCurrent','LongTermDebtNoncurrent','LongTermDebt','ShortTermBorrowings','InterestExpense','InterestExpenseNonOperating','Assets','Liabilities','StockholdersEquity','EarningsPerShareDiluted','WeightedAverageNumberOfDilutedSharesOutstanding','Revenue','CashFlowsFromUsedInOperatingActivities','PurchaseOfPropertyPlantAndEquipment','Borrowings'}
ACC = re.compile(r'^\d{10}-\d{2}-\d{6}$')
CIK = re.compile(r'^\d{10}$')
SYMBOL = re.compile(r'^[A-Z0-9][A-Z0-9.-]{0,14}$')
DOC = re.compile(r'^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*$')

def now(): return datetime.now(timezone.utc).isoformat()
def datecheck(s): return date.fromisoformat(s).isoformat()
def url_filing(cik, acc, doc):
    if not CIK.fullmatch(cik) or not ACC.fullmatch(acc) or not DOC.fullmatch(doc) or any(p in ('.','..') for p in doc.split('/')): raise ValueError('invalid filing locator')
    return f'https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace("-", "")}/{quote(doc,safe="/")}'

class SecClient:
    def __init__(self, contact):
        if not isinstance(contact,str) or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',contact): raise ValueError('SEC_CONTACT_EMAIL required; configure an authorized contact, not an API key')
        self.session=requests.Session(); self.session.headers.update({'User-Agent':f'Investment Research App/0.2 {contact}','Accept':'application/json','Accept-Encoding':'gzip, deflate'})
        self.last=0.0
    def get_json(self,url):
        u=urlparse(url)
        if u.scheme!='https' or u.netloc!='data.sec.gov' or not (re.fullmatch(r'/submissions/CIK\d{10}\.json',u.path) or re.fullmatch(r'/api/xbrl/companyfacts/CIK\d{10}\.json',u.path)) or u.query or u.fragment: raise ValueError('SEC endpoint not allowed')
        data=json.loads(self._get_bytes(url,50_000_000))
        if not isinstance(data,dict): raise ValueError('SEC response is not an object')
        return data

    def get_filing(self,cik,accession,document):
        """Retrieve only a validated primary filing locator; never follow redirects."""
        url=url_filing(cik,accession,document)
        if not document.lower().endswith(('.htm','.html','.xhtml')):
            raise ValueError('HTML primary filing required')
        return self._get_bytes(url,20_000_000)

    def close(self):
        self.session.close()

    def _get_bytes(self,url,max_bytes):
        for attempt in range(3):
            time.sleep(max(0,0.7-(time.monotonic()-self.last)))
            self.last=time.monotonic()
            try:
                with self.session.get(url,timeout=(5,25),allow_redirects=False,stream=True) as r:
                    if r.status_code in (429,500,502,503,504):
                        # No retry if the SEC asks us to wait longer than the bounded retry budget.
                        wait=r.headers.get('Retry-After')
                        if wait and (not wait.isdigit() or int(wait)>15): raise RuntimeError('SEC retry deferred by server')
                        if attempt==2: raise RuntimeError(f'SEC HTTP {r.status_code}')
                        time.sleep(max(2**attempt,int(wait or 0))); continue
                    if r.status_code!=200: raise RuntimeError(f'SEC HTTP {r.status_code}')
                    chunks=[]; size=0
                    for chunk in r.iter_content(65536):
                        size+=len(chunk)
                        if size>max_bytes: raise RuntimeError('SEC response exceeds byte bound')
                        chunks.append(chunk)
                    return b''.join(chunks)
            except (requests.Timeout,requests.ConnectionError) as exc:
                if attempt==2: raise RuntimeError('SEC network unavailable: '+type(exc).__name__) from None
                time.sleep(2**attempt)
        raise RuntimeError('SEC retry exhausted')

def init_sec(db):
    init(db)
    db.executescript('''
    CREATE TABLE IF NOT EXISTS sec_snapshots(id TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode IN ('FIXTURE','SOURCE')), url TEXT NOT NULL, fetched_at TEXT NOT NULL, sha256 TEXT NOT NULL, payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS sec_filings(mode TEXT NOT NULL, cik TEXT NOT NULL, accession TEXT NOT NULL, ticker TEXT NOT NULL, first_seen TEXT NOT NULL, payload TEXT NOT NULL, snapshot_id TEXT NOT NULL REFERENCES sec_snapshots(id), PRIMARY KEY(mode,cik,accession));
    CREATE TABLE IF NOT EXISTS sec_facts(mode TEXT NOT NULL, id TEXT NOT NULL, cik TEXT NOT NULL, accession TEXT NOT NULL, first_seen TEXT NOT NULL, payload TEXT NOT NULL, snapshot_id TEXT NOT NULL REFERENCES sec_snapshots(id), PRIMARY KEY(mode,id), FOREIGN KEY(mode,cik,accession) REFERENCES sec_filings(mode,cik,accession));
    CREATE TABLE IF NOT EXISTS sec_runs(id TEXT PRIMARY KEY, mode TEXT NOT NULL, status TEXT NOT NULL, started_at TEXT NOT NULL, completed_at TEXT NOT NULL, payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS sec_run_snapshots(run_id TEXT REFERENCES sec_runs(id), snapshot_id TEXT REFERENCES sec_snapshots(id), PRIMARY KEY(run_id,snapshot_id));
    ''')

def parse_filings(data,ticker,cik,since,fetched):
    # The July 2026 XOM holding-company succession left the predecessor
    # without the live ticker. Permit only this named historical SEC identity;
    # never silently resolve arbitrary ticker/CIK mismatches.
    historical_xom=(ticker=='XOM' and cik=='0000034088' and
                    data.get('name')=='EXXON MOBIL CORP')
    if str(data['cik']).zfill(10)!=cik or (ticker not in data['tickers'] and not historical_xom):
        raise ValueError('issuer CIK/ticker mismatch')
    recent=data['filings']['recent']; older=data['filings'].get('files',[])
    required=('accessionNumber','form','filingDate','reportDate','primaryDocument','acceptanceDateTime')
    if any(not isinstance(recent.get(k),list) for k in required): raise ValueError('SEC columns missing')
    n=len(recent['accessionNumber'])
    if not n or any(len(recent[k])!=n for k in required): raise ValueError('SEC empty or misaligned filing columns')
    dates=[datecheck(x) for x in recent['filingDate']]
    gaps=[]
    if any(datecheck(x['filingTo'])>=since for x in older): gaps.append('Requested history extends into older SEC submission files; recent-only scope incomplete')
    result={}; fetch=iso(fetched)
    for i in range(n):
        form=recent['form'][i]; filed=dates[i]
        if date.fromisoformat(filed)>fetch.date(): raise ValueError('future filing date')
        if filed<since or form not in FORMS: continue
        acc=recent['accessionNumber'][i]; doc=recent['primaryDocument'][i]; accept=recent['acceptanceDateTime'][i]; accepted=iso(accept).isoformat() if accept else None
        if accepted and iso(accepted)>fetch: raise ValueError('future acceptance time')
        report=recent['reportDate'][i]; report=datecheck(report) if report else None
        record={'ticker':ticker,'cik':cik,'issuer':data['name'],'accession':acc,'form':form,'filed':filed,'report_period':report,'accepted_at':accepted,'public_available_at':None,'original_url':url_filing(cik,acc,doc),'state':'DISCOVERY_ONLY','decision_eligible':False}
        if acc in result and result[acc]!=record: raise ValueError('conflicting duplicate accession')
        result[acc]=record
    return result,gaps

def parse_facts(data,cik,filings,fetched):
    if str(data['cik']).zfill(10)!=cik: raise ValueError('XBRL issuer CIK mismatch')
    if not isinstance(data.get('facts'),dict): raise ValueError('XBRL facts missing')
    out={}; gaps=[]; unmatched=0
    for taxonomy,tags in data['facts'].items():
        if taxonomy not in ('us-gaap','ifrs-full'): continue
        for tag,entry in tags.items():
            if tag not in TAGS: continue
            for unit,values in entry['units'].items():
                for fact in values:
                    acc=fact['accn']; filed=datecheck(fact['filed'])
                    if date.fromisoformat(filed)>iso(fetched).date(): raise ValueError('future XBRL filing date')
                    if acc not in filings: unmatched+=1; continue
                    if filed!=filings[acc]['filed'] or fact['form']!=filings[acc]['form']: raise ValueError('fact/filing date or form mismatch')
                    end=datecheck(fact['end']); start=datecheck(fact['start']) if fact.get('start') else None
                    if start and start>end: raise ValueError('invalid XBRL duration')
                    if isinstance(fact['val'],bool) or not isinstance(fact['val'],(int,float)) or not Decimal(str(fact['val'])).is_finite(): raise ValueError('invalid XBRL value')
                    r={'cik':cik,'accession':acc,'taxonomy':taxonomy,'tag':tag,'unit':unit,'value':fact['val'],'start':start,'end':end,'filed':filed,'form':fact['form'],'fy':fact.get('fy'),'fp':fact.get('fp'),'frame':fact.get('frame'),'original_url':filings[acc]['original_url'],'public_available_at':None,'state':'REPORTED_XBRL_UNREVIEWED','decision_eligible':False}
                    key=digest([cik,acc,taxonomy,tag,unit,start,end,r['frame']])
                    if key in out and out[key]!=r: raise ValueError('conflicting XBRL natural key')
                    out[key]=r
    if not out: gaps.append('No selected XBRL facts joined to in-scope filings; no fundamentals coverage certified')
    return out,gaps,unmatched

def save_snapshot(db,mode,url,stamp,payload):
    h=digest(payload); key=digest([mode,url,stamp,h]); db.execute('INSERT INTO sec_snapshots VALUES (?,?,?,?,?,?)',(key,mode,url,stamp,h,canonical(payload)))
    got=db.execute('SELECT payload,sha256 FROM sec_snapshots WHERE id=?',(key,)).fetchone()
    if not got or got[1]!=h or digest(json.loads(got[0]))!=h: raise RuntimeError('SEC source snapshot readback mismatch')
    return key

def save_record(db,table,mode,key,record,stamp,snapshot):
    payload=canonical(record)
    if table=='sec_filings':
        query='SELECT payload FROM sec_filings WHERE mode=? AND cik=? AND accession=?'; args=(mode,record['cik'],key)
        insert='INSERT INTO sec_filings VALUES (?,?,?,?,?,?,?)'; vals=(mode,record['cik'],key,record['ticker'],stamp,payload,snapshot)
    else:
        query='SELECT payload FROM sec_facts WHERE mode=? AND id=?'; args=(mode,key)
        insert='INSERT INTO sec_facts VALUES (?,?,?,?,?,?,?)'; vals=(mode,key,record['cik'],record['accession'],stamp,payload,snapshot)
    old=db.execute(query,args).fetchone()
    if old:
        if old[0]!=payload: raise ValueError('persisted SEC identity conflict; preserve original and review correction')
    else: db.execute(insert,vals)
    got=db.execute(query,args).fetchone()
    if not got or got[0]!=payload: raise RuntimeError('SEC row readback mismatch')
    return int(old is None)

def collect(db,universe,since,client=None,*,mode='SOURCE',include_facts=True,clock=now):
    """One explicit run; per-issuer transaction; never advances a trading checkpoint.
    Fixture client injected only for tests; SOURCE requires SecClient. No historical backfill claim.
    """
    if mode not in ('SOURCE','FIXTURE'): raise ValueError('mode')
    since=datecheck(since); started=clock(); rid=str(uuid.uuid4()); errors=[]; results=[]; snapshots=[]
    if not isinstance(universe,list) or not 1<=len(universe)<=50: raise ValueError('explicit universe of 1–50 CIK/ticker pairs required')
    pairs=[]
    for item in universe:
        ticker=item['ticker']; cik=item['cik']
        if not isinstance(ticker,str) or not SYMBOL.fullmatch(ticker) or not isinstance(cik,str) or not CIK.fullmatch(cik) or int(cik)==0: raise ValueError('invalid exact US ticker/CIK')
        if any(t==ticker or c==cik for t,c in pairs): raise ValueError('duplicate ticker/CIK; issuer aliases require explicit mapping')
        pairs.append((ticker,cik))
    if date.fromisoformat(since)>iso(started).date(): raise ValueError('future start date')
    try:
        if mode=='SOURCE':
            if client is not None: raise ValueError('SOURCE cannot accept injected fixture transport')
            client=SecClient(os.environ.get('SEC_CONTACT_EMAIL',''))
        elif client is None: raise ValueError('fixture transport required')
    except (ValueError,RuntimeError) as exc: errors.append(str(exc)); client=None
    if client:
        for ticker,cik in pairs:
            item={'ticker':ticker,'cik':cik,'filings':0,'new_filings':0,'facts':0,'new_facts':0,'unmatched_facts':0,'errors':[],'filings_status':'FAILED','facts_status':'NOT_REQUESTED' if not include_facts else 'FAILED'}
            url=f'https://data.sec.gov/submissions/CIK{cik}.json'
            try:
                data=client.get_json(url); stamp=clock(); records,gaps=parse_filings(data,ticker,cik,since,stamp)
                with db:
                    sid=save_snapshot(db,mode,url,stamp,data); inserted=sum(save_record(db,'sec_filings',mode,k,r,stamp,sid) for k,r in records.items())
                snapshots.append(sid); item.update(filings=len(records),new_filings=inserted,filings_status='PARTIAL' if gaps else 'COMPLETE');item['errors'].extend(gaps)
            except (ValueError,KeyError,TypeError,RuntimeError,sqlite3.Error,requests.RequestException,InvalidOperation) as exc:
                item['errors'].append('Submissions: '+type(exc).__name__+': '+str(exc)[:180]); results.append(item); continue
            if include_facts:
                url=f'https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json'
                try:
                    facts=client.get_json(url); stamp=clock(); rows,gaps,unmatched=parse_facts(facts,cik,records,stamp)
                    with db:
                        sid=save_snapshot(db,mode,url,stamp,facts); inserted=sum(save_record(db,'sec_facts',mode,k,r,stamp,sid) for k,r in rows.items())
                    snapshots.append(sid);item.update(facts=len(rows),new_facts=inserted,unmatched_facts=unmatched,facts_status='PARTIAL' if gaps else 'COMPLETE');item['errors'].extend(gaps)
                except (ValueError,KeyError,TypeError,RuntimeError,sqlite3.Error,requests.RequestException,InvalidOperation) as exc: item['errors'].append('Company facts: '+type(exc).__name__+': '+str(exc)[:180])
            results.append(item)
    else:
        results=[{'ticker':ticker,'cik':cik,'filings':0,'new_filings':0,'facts':0,'new_facts':0,'filings_status':'NOT_ATTEMPTED','facts_status':'NOT_ATTEMPTED','errors':['Transport unavailable']} for ticker,cik in pairs]
    status='FAILED' if not snapshots else 'PARTIAL' if errors or any(r['errors'] for r in results) else 'COMPLETE'
    receipt={'id':rid,'mode':mode,'status':status,'scope':'Recent submission discovery and selected XBRL tags only; original filing content not reviewed','since':since,'started_at':started,'completed_at':clock(),'issuers_requested':len(pairs),'results':results,'errors':errors,'source_snapshots':snapshots,'decision_eligible':False,'checkpoint_advanced':False}
    with db:
        db.execute('INSERT INTO sec_runs VALUES (?,?,?,?,?,?)',(rid,mode,status,started,receipt['completed_at'],canonical(receipt)))
        for sid in snapshots: db.execute('INSERT INTO sec_run_snapshots VALUES (?,?)',(rid,sid))
        if db.execute('SELECT payload FROM sec_runs WHERE id=?',(rid,)).fetchone()[0]!=canonical(receipt): raise RuntimeError('SEC receipt readback failed')
    return receipt

def summary(db):
    result={}
    for mode in ('SOURCE','FIXTURE'):
        counts={table:db.execute(f'SELECT COUNT(*) FROM {table} WHERE mode=?',(mode,)).fetchone()[0] for table in ('sec_filings','sec_facts','sec_snapshots')}
        last=db.execute('SELECT payload FROM sec_runs WHERE mode=? ORDER BY rowid DESC LIMIT 1',(mode,)).fetchone()
        result[mode]={'counts':counts,'last_run':json.loads(last[0]) if last else None}
    return {'decision_eligible':False,'modes':result,'note':'Discovery and unreviewed reported facts; not financial analysis or live decision inputs.'}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--db',required=True);p.add_argument('--universe',required=True);p.add_argument('--since',required=True);p.add_argument('--filings-only',action='store_true');a=p.parse_args()
    with connect(a.db) as db:
        init_sec(db);r=collect(db,json.loads(Path(a.universe).read_text()),a.since,include_facts=not a.filings_only)
    print(json.dumps(r,indent=2));return 0 if r['status']=='COMPLETE' else 1
if __name__=='__main__': raise SystemExit(main())

"""Research-only EOD adapter. No broker access or promotion to decisions.
Adapted from ft_price_writer and ft_sector_rotation: complete venue sessions,
source identity, immutable raw bars and aligned comparison windows.
"""
import argparse, json, os, re, uuid, sqlite3, time
from datetime import datetime, date, timedelta, timezone, time as dt_time
from zoneinfo import ZoneInfo
from contextlib import closing
from pathlib import Path
from decimal import Decimal
import requests
import exchange_calendars as xc
from engine import connect, init, canonical, digest, dec, iso, relative_strength
URL='https://api.twelvedata.com/time_series'
VENUES={'XNGS':('XNAS','America/New_York','USD'),'XNAS':('XNAS','America/New_York','USD'),'XNYS':('XNYS','America/New_York','USD'),'ARCX':('ARCX','America/New_York','USD')}
BASES={'none':'PROVIDER_RAW','all':'PROVIDER_SPLIT_DIVIDEND_ADJUSTED_UNVALIDATED'}
def now(): return datetime.now(timezone.utc).isoformat()
def init_prices(db):
    init(db)
    db.executescript('''CREATE TABLE IF NOT EXISTS price_runs(id TEXT PRIMARY KEY,mode TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS price_snapshots(id TEXT PRIMARY KEY,run_id TEXT REFERENCES price_runs(id),mode TEXT NOT NULL,request TEXT NOT NULL,fetched_at TEXT NOT NULL,sha256 TEXT NOT NULL,payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS price_bars(mode TEXT NOT NULL,provider TEXT NOT NULL,instrument TEXT NOT NULL,session TEXT NOT NULL,basis TEXT NOT NULL,vintage TEXT NOT NULL,payload TEXT NOT NULL,snapshot_id TEXT NOT NULL REFERENCES price_snapshots(id),PRIMARY KEY(mode,provider,instrument,session,basis,vintage));''')

def identity(item):
    t=item['symbol']; m=item['mic']; c=item['currency']
    if not isinstance(t,str) or not re.fullmatch(r'[A-Z0-9][A-Z0-9.\-]{0,14}',t) or m not in VENUES or c!=VENUES[m][2]: raise ValueError('Unsupported exact instrument identity; initial US/USD scope only')
    return f'{m}:{t}'

def sessions(item,start,end,stamp):
    identity(item); a=date.fromisoformat(start); b=date.fromisoformat(end); t=iso(stamp)
    if a>b or (b-a).days>370 or b>t.date(): raise ValueError('Invalid or future range; maximum 370 days')
    cal=xc.get_calendar(VENUES[item['mic']][0]); result={}
    for d in cal.sessions_in_range(start,end):
        close=cal.session_close(d).to_pydatetime(); day=d.date().isoformat()
        if close+timedelta(minutes=30)<=t: result[day]=close.isoformat()
    if not result: raise ValueError('No completed sessions in requested range')
    return result

def provider_ready_sessions(item,start,end,stamp):
    """Conservative EOD gate: after 00:30 ET on next venue trading day.

    Exchange closure is not final publication. The buffer is provisional;
    still require actual complete provider rows. No first-public timestamp inferred.
    """
    completed=sessions(item,start,end,stamp)
    cal=xc.get_calendar(VENUES[item['mic']][0]); t=iso(stamp)
    zone=ZoneInfo(VENUES[item['mic']][1]); result={}
    for d,close in completed.items():
        next_day=cal.next_session(d).date()
        earliest=datetime.combine(next_day,dt_time(0,30),tzinfo=zone)
        if earliest<=t:result[d]=close
    if not result:raise ValueError('No provider-ready completed sessions in requested range')
    return result

class TwelveData:
    def __init__(self,key):
        if not key or key.lower()=='demo' or not re.fullmatch(r'[A-Za-z0-9_-]{8,128}',key): raise ValueError('TWELVE_DATA_API_KEY missing or invalid; personal authorized credential required')
        self.http=requests.Session(); self.http.headers.update({'Authorization':'apikey '+key,'Accept':'application/json'});self.last=0.
    def fetch(self,params):
        # Initial conservative budget: one call per 15 seconds. Stop on quota/auth failure.
        time.sleep(max(0,15-(time.monotonic()-self.last)));self.last=time.monotonic()
        try:
            with self.http.get(URL,params=params,timeout=(5,25),allow_redirects=False,stream=True) as r:
                if r.status_code!=200: raise RuntimeError(f'Provider HTTP {r.status_code}')
                chunks=[];size=0
                for chunk in r.iter_content(65536):
                    size+=len(chunk)
                    if size>5_000_000:raise RuntimeError('Response exceeds size limit')
                    chunks.append(chunk)
                try: data=json.loads(b''.join(chunks))
                except ValueError:raise RuntimeError('Invalid provider JSON') from None
        except requests.RequestException as e: raise RuntimeError('Provider transport: '+type(e).__name__) from None
        if not isinstance(data,dict) or data.get('status')!='ok': raise RuntimeError('Provider rejected request; verify entitlement or quota')
        return data

def parse(data,item,adjust,expected,stamp):
    ident=identity(item); meta=data['meta']; values=data['values']
    if data.get('status')!='ok' or meta.get('symbol')!=item['symbol'] or meta.get('mic_code')!=item['mic'] or meta.get('currency')!=item['currency'] or meta.get('interval')!='1day' or meta.get('exchange_timezone')!=VENUES[item['mic']][1]: raise ValueError('Provider instrument/interval/currency/timezone mismatch')
    if not isinstance(values,list) or not values:raise ValueError('Empty provider series')
    rows={}
    for v in values:
        d=date.fromisoformat(v['datetime']).isoformat()
        if d not in expected: raise ValueError('Unexpected, unclosed, or non-session bar')
        o,h,l,c=(dec(v[k]) for k in ('open','high','low','close'))
        if min(o,h,l,c)<=0 or l>min(o,c) or h<max(o,c) or l>h:raise ValueError('Invalid OHLC')
        vol=dec(v['volume']) if v.get('volume') not in (None,'') else None
        if vol is not None and (vol<0 or vol!=vol.to_integral_value()):raise ValueError('Invalid volume')
        if d in rows:raise ValueError('Duplicate provider session')
        rows[d]={'instrument':ident,'symbol':item['symbol'],'mic':item['mic'],'currency':item['currency'],'session':d,'observed_at':expected[d],'first_public_at':None,'collected_at':stamp,'provider':'TWELVE_DATA','requested_adjust':adjust,'basis':BASES[adjust],'open':str(o),'high':str(h),'low':str(l),'close':str(c),'volume':str(vol) if vol is not None else None,'decision_eligible':False}
    return rows,sorted(set(expected)-set(rows))

def require_memory_only(db):
    """Restrict the non-display test path to a private in-memory database.

    A blank SQLite filename alone is insufficient: an unnamed temporary
    on-disk database also has one. Check its journal mode as well, reject
    attached databases, and prevent temporary tables from spilling to disk.
    This does not grant rights to export, display or retain provider values.
    """
    databases=db.execute('PRAGMA database_list').fetchall()
    if any(r[1] not in ('main','temp') or r[2] for r in databases):
        raise ValueError('Transient collection requires a private in-memory database')
    if db.execute('PRAGMA main.journal_mode').fetchone()[0]!='memory':
        raise ValueError('Transient collection requires an in-memory journal')
    db.execute('PRAGMA temp_store=MEMORY')
    if db.execute('PRAGMA temp_store').fetchone()[0]!=2:
        raise ValueError('Transient collection requires memory-only temporary storage')

def collect(db,universe,start,end,*,mode='SOURCE',client=None,clock=now,authorized=False,transient=False):
    if mode not in ('SOURCE','FIXTURE'):raise ValueError('Unknown mode')
    if type(transient) is not bool:raise ValueError('Invalid transient flag')
    if transient:
        if mode!='SOURCE':raise ValueError('Transient source validation only')
        require_memory_only(db)
    limit=12 if mode=='FIXTURE' else 5
    if not 1<=len(universe)<=limit:raise ValueError('Universe exceeds mode-specific collection budget')
    ids=[identity(i) for i in universe]
    if len(set(ids))!=len(ids):raise ValueError('Duplicate instrument')
    rid=str(uuid.uuid4());stamp=clock();results=[];errors=[];snapshots=[]
    expected={identity(i):provider_ready_sessions(i,start,end,stamp) for i in universe}
    if mode=='SOURCE':
        if client is not None:raise ValueError('Cannot inject fixture transport into SOURCE')
        try:
            if not authorized and not transient:raise ValueError('Data entitlement/storage authorization must be explicitly confirmed')
            client=TwelveData(os.environ.get('TWELVE_DATA_API_KEY',''))
        except ValueError as exc:errors.append(str(exc))
    elif client is None:raise ValueError('Fixture client required')
    with db:db.execute('INSERT INTO price_runs VALUES (?,?,?,?)',(rid,mode,'STARTED',canonical({'id':rid,'started_at':stamp})))
    stop=False
    if not errors:
        for item in universe:
            ident=identity(item)
            for adjust in BASES:
                if stop:break
                req={'symbol':item['symbol'],'mic_code':item['mic'],'interval':'1day','start_date':min(expected[ident]),'end_date':(date.fromisoformat(max(expected[ident]))+timedelta(days=1)).isoformat(),'outputsize':5000,'order':'asc','adjust':adjust}
                result={'instrument':ident,'basis':BASES[adjust],'expected_sessions':len(expected[ident]),'bars':0,'missing':[],'status':'FAILED'}
                try:
                    data=client.fetch(req); fetched=clock(); rows,missing=parse(data,item,adjust,expected[ident],fetched)
                    key=digest([rid,req,fetched,digest(data)]); h=digest(data); new=0;revisions=0
                    with db:
                        db.execute('INSERT INTO price_snapshots VALUES (?,?,?,?,?,?,?)',(key,rid,mode,canonical(req),fetched,h,canonical(data)))
                        stored=db.execute('SELECT payload,sha256 FROM price_snapshots WHERE id=?',(key,)).fetchone()
                        if digest(json.loads(stored[0]))!=stored[1] or stored[1]!=h:raise RuntimeError('Snapshot readback mismatch')
                        for day,row in rows.items():
                            stable={k:v for k,v in row.items() if k!='collected_at'}; vintage=digest(stable)
                            args=(mode,'TWELVE_DATA',ident,day,BASES[adjust],vintage)
                            prev=db.execute('SELECT vintage FROM price_bars WHERE mode=? AND provider=? AND instrument=? AND session=? AND basis=?',args[:5]).fetchall()
                            if prev and vintage not in {r[0] for r in prev}:revisions+=1
                            cur=db.execute('INSERT OR IGNORE INTO price_bars VALUES (?,?,?,?,?,?,?,?)',(*args,canonical(row),key));new+=cur.rowcount
                            got=json.loads(db.execute('SELECT payload FROM price_bars WHERE mode=? AND provider=? AND instrument=? AND session=? AND basis=? AND vintage=?',args).fetchone()[0]);got.pop('collected_at')
                            if digest(got)!=vintage:raise RuntimeError('Price readback mismatch')
                    snapshots.append(key); result.update(bars=len(rows),new_bars=new,revisions=revisions,missing=missing,status='PARTIAL' if missing or revisions else 'COMPLETE')
                except Exception as exc:
                    # Never echo URL, key, provider response, or arbitrary upstream exception strings.
                    result['error']=type(exc).__name__ + (': '+str(exc) if isinstance(exc,RuntimeError) and str(exc).startswith(('Provider HTTP ','Provider rejected request','Provider transport:')) else '')
                    if isinstance(exc,RuntimeError) and str(exc).startswith(('Provider HTTP ','Provider rejected request','Provider transport:')):stop=True
                results.append(result)
    complete=len(results)==2*len(universe) and all(r['status']=='COMPLETE' for r in results)
    receipt={'id':rid,'mode':mode,'status':'COMPLETE' if complete else 'PARTIAL' if snapshots else 'FAILED','range_contract':'END_EXCLUSIVE_V1','scope':'US/USD completed-session research only; provider adjustment not independently reconciled','started_at':stamp,'completed_at':clock(),'results':results,'errors':errors,'snapshots':snapshots,'decision_eligible':False,'checkpoint_advanced':False}
    if transient:
        receipt.update(storage_scope='TRANSIENT_MEMORY_ONLY',display_authorized=False,
                       permanent_storage_authorized=False)
    with db:
        db.execute('UPDATE price_runs SET status=?,payload=? WHERE id=?',(receipt['status'],canonical(receipt),rid))
        if json.loads(db.execute('SELECT payload FROM price_runs WHERE id=?',(rid,)).fetchone()[0])!=receipt:raise RuntimeError('Receipt readback mismatch')
    return receipt

def summary(db):
    return {'decision_eligible':False,'modes':{mode:{'bars':db.execute('SELECT count(*) FROM price_bars WHERE mode=?',(mode,)).fetchone()[0],'snapshots':db.execute('SELECT count(*) FROM price_snapshots WHERE mode=?',(mode,)).fetchone()[0],'last_run':next((json.loads(r[0]) for r in db.execute('SELECT payload FROM price_runs WHERE mode=? ORDER BY rowid DESC LIMIT 1',(mode,))),None)} for mode in ('SOURCE','FIXTURE')}}

def compare_run(db,run_id,asset,benchmark,n=20):
    # Reconstruct each series from the same run's immutable provider snapshots,
    # never merge revised price vintages or manufacture missing sessions.
    run=db.execute('SELECT payload FROM price_runs WHERE id=?',(run_id,)).fetchone()
    if not run or json.loads(run[0])['status']!='COMPLETE':raise ValueError('Complete collection receipt required')
    if json.loads(run[0]).get('range_contract')!='END_EXCLUSIVE_V1':raise ValueError('Legacy date-range contract; recollect under the current adapter before comparison')
    if n not in (5,20,60) or asset==benchmark:raise ValueError('Invalid comparison')
    values={};calendars={}
    for row in db.execute('SELECT request,payload,fetched_at,sha256 FROM price_snapshots WHERE run_id=?',(run_id,)):
        req,data=json.loads(row[0]),json.loads(row[1]);stamp=row[2]
        if digest(data)!=row[3]:raise RuntimeError('Snapshot integrity error')
        item={'symbol':req['symbol'],'mic':req['mic_code'],'currency':'USD'}; ident=identity(item)
        if req['adjust']!='all' or ident not in (asset,benchmark):continue
        if ident in values:raise ValueError('Duplicate adjusted series in run')
        expected=provider_ready_sessions(item,req['start_date'],(date.fromisoformat(req['end_date'])-timedelta(days=1)).isoformat(),stamp); bars,missing=parse(data,item,'all',expected,stamp)
        if missing:raise ValueError('Missing matched sessions')
        values[ident]={d:b['close'] for d,b in bars.items()};calendars[ident]=list(expected)
    if set(values)!={asset,benchmark} or calendars[asset]!=calendars[benchmark]:raise ValueError('Mismatched session calendars')
    return {'run_id':run_id,'asset':asset,'benchmark':benchmark,'window':n,'basis':'provider-adjusted research proxy; not validated total return','decision_eligible':False,**relative_strength(values[asset],values[benchmark],calendars[asset],n)}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--db',required=True);p.add_argument('--universe',required=True);p.add_argument('--start',required=True);p.add_argument('--end',required=True);p.add_argument('--confirm-authorized-storage',action='store_true');a=p.parse_args()
    with closing(connect(a.db)) as db:
        init_prices(db);r=collect(db,json.loads(Path(a.universe).read_text()),a.start,a.end,authorized=a.confirm_authorized_storage)
    print(json.dumps(r,indent=2));return 0 if r['status']=='COMPLETE' else 1
if __name__=='__main__':raise SystemExit(main())

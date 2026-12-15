"""Research-only macro adapter for the existing ft_macro_pipeline.py collectors.
No spreadsheet calls; no automatic evidence or trading promotion.
SOURCE validation uses an in-memory database unless storage rights are confirmed.
"""
import hashlib,json,sqlite3,uuid,io,contextlib,re
from datetime import date,datetime,timezone
from decimal import Decimal
from urllib.parse import urlparse

SERIES={
'FRED':{'BAMLH0A0HYM2':('Percent','Daily'),'BAMLC0A0CM':('Percent','Daily'),'DFII10':('Percent','Daily'),'T10Y2Y':('Percent','Daily'),'DGS2':('Percent','Daily'),'DGS10':('Percent','Daily'),'NFCI':('Index','Weekly'),'DRTSCILM':('Percent','Quarterly')},
'EIA':{'NG.NW2_EPG0_SWO_R48_BCF.W':('BCF','Weekly'),'PET.WCESTUS1.W':('Thousand barrels','Weekly'),'NG.RNGWHHD.D':('USD per MMBtu','Daily')},
'CFTC':{c:('Contracts','Weekly') for c in ('023651','067651','085692','088691','043602')}}
CFTC_URLS={'043602':'https://publicreporting.cftc.gov/resource/yw9f-hn96.json'}
EIA_URLS={'NG.NW2_EPG0_SWO_R48_BCF.W':'https://www.eia.gov/dnav/ng/hist/nw2_epg0_swo_r48_bcfw.htm','PET.WCESTUS1.W':'https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=WCESTUS1&f=W','NG.RNGWHHD.D':'https://www.eia.gov/dnav/ng/hist/rngwhhdd.htm'}
AGE={'Daily':7,'Weekly':14,'Quarterly':150}

def canonical(x):return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False)
def digest(x):return hashlib.sha256(canonical(x).encode()).hexdigest()
def now():return datetime.now(timezone.utc).isoformat()
def utc(s):
    t=datetime.fromisoformat(s.replace('Z','+00:00'))
    if t.tzinfo is None:raise ValueError('offset required')
    return t.astimezone(timezone.utc)
def init_macro(db):
    db.execute('pragma foreign_keys=on')
    db.executescript("""
    CREATE TABLE IF NOT EXISTS macro_runs(id TEXT PRIMARY KEY,mode TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS macro_batches(id TEXT PRIMARY KEY,run_id TEXT NOT NULL REFERENCES macro_runs(id),source TEXT NOT NULL,sha256 TEXT NOT NULL,payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS macro_observations(mode TEXT NOT NULL,identity TEXT NOT NULL,vintage TEXT NOT NULL,payload TEXT NOT NULL,batch_id TEXT NOT NULL REFERENCES macro_batches(id),PRIMARY KEY(mode,identity,vintage));
    """)
def measures(source,code):
    if source!='CFTC':return {'Observation':SERIES[source][code][0]}
    p='Leveraged money' if code=='043602' else 'Managed money'
    return {p+' long':'Contracts',p+' short':'Contracts',p+' net':'Contracts','Open interest':'Contracts',p+' net / open interest':'Ratio'}
def normalize(raw,source,stamp):
    if len(raw)<15 or raw[1]!=source:raise ValueError('row/source mismatch')
    code=str(raw[2]);unit,freq=SERIES[source][code]; d=date.fromisoformat(str(raw[4])).isoformat()
    if date.fromisoformat(d)>utc(stamp).date() or raw[7]!=freq:raise ValueError('future date or wrong frequency')
    measure=raw[8]
    if measures(source,code).get(measure)!=raw[6]:raise ValueError('unit/measure mismatch')
    expected=('https://fred.stlouisfed.org/series/'+code if source=='FRED' else EIA_URLS[code] if source=='EIA' else CFTC_URLS.get(code,'https://publicreporting.cftc.gov/resource/kh3c-gbw2.json'))
    if raw[10]!=expected or raw[11]!=f'{source}:{code}:{d}:{measure}' or raw[13]!='Verified data':raise ValueError('source/key/verification mismatch')
    val=Decimal(str(raw[5]))
    if not val.is_finite():raise ValueError('nonfinite')
    if source=='CFTC' and (measure.endswith((' long',' short')) or measure=='Open interest') and (val<0 or val!=val.to_integral_value()):raise ValueError('invalid contract count')
    if measure=='Open interest' and val<=0:raise ValueError('zero open interest')
    record={'source':source,'series':code,'observed_date':d,'measure':measure,'value':str(val.normalize()),'unit':raw[6],'frequency':freq,'source_url':expected,'public_available_at':None,'source_vintage':None,'decision_eligible':False,'state':'COLLECTOR_REPORTED_UNREVIEWED'}
    return raw[11],record
def collect(db,loaders,*,mode='FIXTURE',clock=now,authorized_storage=False):
    if mode not in ('FIXTURE','SOURCE'):raise ValueError('mode')
    if mode=='SOURCE' and not authorized_storage and any(r[2] for r in db.execute('pragma database_list')):raise ValueError('SOURCE requires in-memory database or confirmed storage rights')
    rid=str(uuid.uuid4());stamp=clock();utc(stamp);results=[]
    with db:db.execute('INSERT INTO macro_runs VALUES(?,?,?,?)',(rid,mode,'STARTED',canonical({'id':rid})))
    for source in SERIES:
        item={'source':source,'configured':len(SERIES[source]),'returned':0,'new':0,'revisions':0,'errors':[],'series':{},'status':'FAILED'}
        try:
            raw,errors=loaders[source](stamp);item['errors']=['Collector reported '+str(len(errors))+' issue(s)'] if errors else []
            records={}
            for row in raw:
                k,r=normalize(row,source,stamp)
                if k in records and records[k]!=r:raise ValueError('conflicting observation')
                records[k]=r
            if not records:raise ValueError('empty source')
            for code in SERIES[source]:
                group=[r for r in records.values() if r['series']==code]; bydate={}
                for r in group:bydate.setdefault(r['observed_date'],set()).add(r['measure'])
                required=set(measures(source,code)); complete=sorted(d for d,m in bydate.items() if m==required)
                latest=max(bydate,default=None);age=(utc(stamp).date()-date.fromisoformat(latest)).days if latest else None
                status='MISSING' if not latest else 'INCOMPLETE' if latest not in complete or len(complete)!=len(bydate) else 'STALE' if age>AGE[SERIES[source][code][1]] else 'CURRENT_PROVISIONAL'
                item['series'][code]={'status':status,'latest':latest,'age_days':age,'observations':len(group)}
            batch={'collected_at':stamp,'records':records};h=digest(batch);bid=digest([rid,source,h])
            with db:
                db.execute('INSERT INTO macro_batches VALUES(?,?,?,?,?)',(bid,rid,source,h,canonical(batch)))
                got=db.execute('SELECT sha256,payload FROM macro_batches WHERE id=?',(bid,)).fetchone()
                if got[0]!=h or digest(json.loads(got[1]))!=h:raise RuntimeError('batch readback')
                for k,r in records.items():
                    vintage=digest(r);old=db.execute('SELECT vintage FROM macro_observations WHERE mode=? AND identity=?',(mode,k)).fetchall()
                    cur=db.execute('INSERT OR IGNORE INTO macro_observations VALUES(?,?,?,?,?)',(mode,k,vintage,canonical(r),bid))
                    item['new']+=cur.rowcount;item['revisions']+=int(bool(old) and cur.rowcount>0)
                    got=db.execute('SELECT payload FROM macro_observations WHERE mode=? AND identity=? AND vintage=?',(mode,k,vintage)).fetchone()
                    if not got or digest(json.loads(got[0]))!=vintage:raise RuntimeError('row readback')
            item.update(returned=len(records),status='PARTIAL' if item['errors'] or item['revisions'] or any(x['status']!='CURRENT_PROVISIONAL' for x in item['series'].values()) else 'COMPLETE')
        except Exception as e:
            item.update(new=0,revisions=0);item['errors'].append(type(e).__name__)
        results.append(item)
    status='COMPLETE' if all(x['status']=='COMPLETE' for x in results) else 'PARTIAL' if any(x['returned'] for x in results) else 'FAILED'
    receipt={'id':rid,'mode':mode,'status':status,'started_at':stamp,'completed_at':clock(),'results':results,'decision_eligible':False,'checkpoint_advanced':False,'coverage_policy':'provisional observation age; release/vintage verification outstanding'}
    with db:
        db.execute('UPDATE macro_runs SET status=?,payload=? WHERE id=?',(status,canonical(receipt),rid))
        if json.loads(db.execute('SELECT payload FROM macro_runs WHERE id=?',(rid,)).fetchone()[0])!=receipt:raise RuntimeError('receipt readback')
    return receipt
def legacy_loaders():
    import ft_macro_pipeline as legacy
    def loader(fn):
        def run(stamp):
            with contextlib.redirect_stdout(io.StringIO()):
                out=fn(stamp)
            return out[0],out[1]
        return run
    return {'FRED':loader(legacy.fred_rows),'EIA':loader(legacy.eia_rows),'CFTC':loader(legacy.cftc_rows)}
def summary(db):
    return {'decision_eligible':False,'modes':{m:{'observations':db.execute('SELECT count(*) FROM macro_observations WHERE mode=?',(m,)).fetchone()[0],'last_run':next((json.loads(r[0]) for r in db.execute('SELECT payload FROM macro_runs WHERE mode=? ORDER BY rowid DESC LIMIT 1',(m,))),None)} for m in ('SOURCE','FIXTURE')}}

"""Descriptive research diagnostics, not predictive scores or trading gates."""
from datetime import date
from decimal import Decimal
from macro_adapter import utc, digest, AGE
import json

def number(v):
    x=Decimal(str(v))
    if not x.is_finite(): raise ValueError('nonfinite')
    return x

def macro_regime(db,run_id,asof):
    cutoff=utc(asof)
    row=db.execute('SELECT mode,status,payload FROM macro_runs WHERE id=?',(run_id,)).fetchone()
    if not row or row[0]!='FIXTURE' or row[1]!='COMPLETE': raise ValueError('complete fixture receipt required')
    receipt=json.loads(row[2])
    if utc(receipt['completed_at'])>cutoff: raise ValueError('future receipt')
    series={}
    for h,p in db.execute("SELECT sha256,payload FROM macro_batches WHERE run_id=? AND source='FRED'",(run_id,)):
        b=json.loads(p)
        if digest(b)!=h or utc(b['collected_at'])>cutoff: raise ValueError('invalid batch')
        for r in b['records'].values():
            k=r['series']
            if k not in ('DGS2','DGS10','DFII10','DRTSCILM'):continue
            d=date.fromisoformat(r['observed_date']); age=(cutoff.date()-d).days
            if r['source']!='FRED' or r['unit']!='Percent' or age<0:raise ValueError('invalid observation')
            if k not in series or d>series[k][0]:series[k]=(d,number(r['value']))
    if len(series)!=4:raise ValueError('missing series')
    for k,(d,v) in series.items():
        if (cutoff.date()-d).days>AGE['Quarterly' if k=='DRTSCILM' else 'Daily']:raise ValueError('stale series')
    if series['DGS2'][0]!=series['DGS10'][0]:raise ValueError('unmatched yield dates')
    slope=series['DGS10'][1]-series['DGS2'][1]
    return {'curve_spread_pp':str(slope),'curve':'INVERTED' if slope<0 else 'FLAT' if slope==0 else 'POSITIVE','real_yield_percent':str(series['DFII10'][1]),'net_tightening_percent':str(series['DRTSCILM'][1]),'lending':'TIGHTENING' if series['DRTSCILM'][1]>0 else 'EASING' if series['DRTSCILM'][1]<0 else 'NEUTRAL','dates':{k:str(v[0]) for k,v in series.items()},'decision_eligible':False,'mode':'FIXTURE','note':'Descriptive indicators only; not a recession or return forecast.'}

def financial_stress(db,cik,accession,asof,*,mode='FIXTURE'):
    if mode not in ('FIXTURE','SOURCE'):raise ValueError('Invalid data mode')
    if mode=='SOURCE':
        from filing_verification import verified_facts
        verified_facts(db,cik,accession,asof)
    cutoff=utc(asof)
    f=db.execute("SELECT payload,first_seen FROM sec_filings WHERE mode=? AND cik=? AND accession=?",(mode,cik,accession)).fetchone()
    if not f or utc(f[1])>cutoff:raise ValueError('fixture filing unavailable')
    filing=json.loads(f[0]); end=filing['report_period']
    tags={}
    for p,seen in db.execute("SELECT payload,first_seen FROM sec_facts WHERE mode=? AND cik=? AND accession=?",(mode,cik,accession)):
        r=json.loads(p)
        if utc(seen)>cutoff:raise ValueError('future fact')
        if r['end']!=end or r['start'] is not None or r['unit']!='USD' or r['taxonomy']!='us-gaap':continue
        k=r['tag'];v=number(r['value'])
        if k in tags and tags[k]!=v:raise ValueError('conflicting fact')
        tags[k]=v
    a,l,e=(tags.get(k) for k in ('Assets','Liabilities','StockholdersEquity'))
    if any(v is None for v in (a,l,e)) or a<=0 or l<0:raise ValueError('missing or invalid balance sheet')
    return {'cik':cik,'accession':accession,'period':end,'liabilities_to_assets':str(l/a),'negative_equity':e<0,'decision_eligible':False,'mode':mode,'note':'Liabilities include non-debt obligations; not a solvency score or sector-comparable leverage measure.'}

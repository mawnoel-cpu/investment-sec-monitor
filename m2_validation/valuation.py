"""Fixture-only trailing annual valuation proxies. No fair-value or trade score."""
from datetime import date,timedelta
import json
from engine import iso,digest
from risk_analytics import number
from price_adapter import identity,parse,provider_ready_sessions

def annual_valuation(db,cik,accession,run_id,instrument,asof,start):
    cutoff=iso(asof)
    f=db.execute("SELECT ticker,payload,first_seen FROM sec_filings WHERE mode='FIXTURE' AND cik=? AND accession=?",(cik,accession)).fetchone()
    if not f or iso(f[2])>cutoff:raise ValueError('filing unavailable')
    filing=json.loads(f[1]); end=date.fromisoformat(filing['report_period']); begin=date.fromisoformat(start)
    if filing.get('form')!='10-K' or not 350<=(end-begin).days+1<=380 or not 0<=(cutoff.date()-end).days<=460:raise ValueError('recent full-year 10-K required')
    if instrument.split(':')[-1]!=f[0]:raise ValueError('ticker mismatch')
    run=db.execute('SELECT mode,status,payload FROM price_runs WHERE id=?',(run_id,)).fetchone()
    if not run or tuple(run[:2])!=('FIXTURE','COMPLETE'):raise ValueError('complete fixture price run required')
    receipt=json.loads(run[2]); completed=iso(receipt['completed_at'])
    if completed>cutoff or receipt.get('mode')!='FIXTURE' or receipt.get('status')!='COMPLETE' or receipt.get('range_contract')!='END_EXCLUSIVE_V1':raise ValueError('invalid price receipt')
    matches=[]
    for sid,mode,q,p,stamp,h in db.execute('SELECT id,mode,request,payload,fetched_at,sha256 FROM price_snapshots WHERE run_id=?',(run_id,)):
        req=json.loads(q); item={'symbol':req['symbol'],'mic':req['mic_code'],'currency':'USD'}
        if identity(item)!=instrument or req['adjust']!='none':continue
        data=json.loads(p)
        if mode!='FIXTURE' or sid not in receipt['snapshots'] or iso(stamp)>completed or digest(data)!=h:raise ValueError('invalid raw snapshot')
        expected=provider_ready_sessions(item,req['start_date'],(date.fromisoformat(req['end_date'])-timedelta(days=1)).isoformat(),stamp)
        bars,missing=parse(data,item,'none',expected,stamp)
        if missing:raise ValueError('missing price sessions')
        last=max(bars); latest=max(provider_ready_sessions(item,(cutoff.date()-timedelta(days=15)).isoformat(),cutoff.date().isoformat(),asof))
        if last!=latest or date.fromisoformat(last)<end:raise ValueError('stale or pre-period price')
        matches.append((last,number(bars[last]['close']),sid))
    if len(matches)!=1:raise ValueError('one raw price snapshot required')
    last,price,sid=matches[0]; tags={}
    units={'EarningsPerShareDiluted':'USD/shares','WeightedAverageNumberOfDilutedSharesOutstanding':'shares','NetCashProvidedByUsedInOperatingActivities':'USD','PaymentsToAcquirePropertyPlantAndEquipment':'USD'}
    for p,seen in db.execute("SELECT payload,first_seen FROM sec_facts WHERE mode='FIXTURE' AND cik=? AND accession=?",(cik,accession)):
        r=json.loads(p); k=r['tag']
        if iso(seen)>cutoff:raise ValueError('future fact')
        if k not in units or r['unit']!=units[k] or r['taxonomy']!='us-gaap' or r['start']!=start or r['end']!=str(end):continue
        v=number(r['value'])
        if k in tags and tags[k]!=v:raise ValueError('conflicting annual fact')
        tags[k]=v
    eps,shares,ocf,capex=(tags.get(k) for k in units)
    fcf=ocf-capex if ocf is not None and capex is not None and capex>=0 else None
    metrics={'annual_pe_proxy':price/eps if eps is not None and eps>0 else None,'annual_earnings_yield_percent':eps/price*100 if eps is not None else None,'annual_fcf_yield_proxy_percent':fcf/(price*shares)*100 if fcf is not None and shares is not None and shares>0 else None}
    return {'mode':'FIXTURE','decision_eligible':False,'cik':cik,'accession':accession,'run_id':run_id,'snapshot_id':sid,'period_start':start,'period_end':str(end),'price_session':last,'raw_close':str(price),'metrics':{k:str(v) if v is not None else None for k,v in metrics.items()},'missing_metrics':[k for k,v in metrics.items() if v is None],'historical_comparison':'UNASSESSED','sector_comparison':'UNASSESSED','note':'Annual reported-period proxies, not TTM. Weighted diluted shares are not current outstanding shares. Split reconciliation unverified; no fair-value or trading inference.'}

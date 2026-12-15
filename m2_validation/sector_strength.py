"""Complete-universe relative-strength research. No trade recommendations.
Only synthetic runs may be ranked until the live data licence is confirmed.
"""
from decimal import Decimal
import json
from engine import iso
from price_adapter import compare_run, provider_ready_sessions
BENCH='ARCX:SPY'
SECTORS=('XLK','XLC','XLY','XLP','XLE','XLF','XLV','XLI','XLB','XLU','XLRE')
IDS={BENCH,*('ARCX:'+x for x in SECTORS)}

def rank_sectors(db, run_id, asof):
    cutoff=iso(asof)
    stored=db.execute('SELECT mode,status,payload FROM price_runs WHERE id=?',(run_id,)).fetchone()
    if not stored or tuple(stored[:2])!=('FIXTURE','COMPLETE'):
        raise ValueError('Complete fixture-only sector run required')
    receipt=json.loads(stored[2])
    if receipt.get('mode')!='FIXTURE' or receipt.get('status')!='COMPLETE' or receipt.get('range_contract')!='END_EXCLUSIVE_V1':
        raise ValueError('Invalid receipt mode, status or range contract')
    if iso(receipt['completed_at'])>cutoff:
        raise ValueError('Collection completed after analysis cutoff')
    results=receipt['results']
    bases={'PROVIDER_RAW','PROVIDER_SPLIT_DIVIDEND_ADJUSTED_UNVALIDATED'}
    if len(results)!=24 or {(r['instrument'],r['basis']) for r in results}!={(i,b) for i in IDS for b in bases} or any(r['status']!='COMPLETE' or r.get('missing') or r.get('revisions') for r in results):
        raise ValueError('Incomplete fixed 11-sector universe')
    rows=db.execute('SELECT id,mode,request,fetched_at FROM price_snapshots WHERE run_id=?',(run_id,)).fetchall()
    if len(rows)!=24 or len(receipt['snapshots'])!=24 or {r[0] for r in rows}!=set(receipt['snapshots']):raise ValueError('Snapshot inventory mismatch')
    combos=set(); last=None
    for row in rows:
        req=json.loads(row[2]); ident=req['mic_code']+':'+req['symbol']; key=(ident,req['adjust'])
        if row[1]!='FIXTURE' or ident not in IDS or req['adjust'] not in ('none','all') or key in combos or iso(row[3])>cutoff or iso(row[3])>iso(receipt['completed_at']):raise ValueError('Snapshot identity or timing mismatch')
        combos.add(key)
        if ident==BENCH and req['adjust']=='all':
            from datetime import date,timedelta
            last=max(provider_ready_sessions({'symbol':'SPY','mic':'ARCX','currency':'USD'},req['start_date'],(date.fromisoformat(req['end_date'])-timedelta(days=1)).isoformat(),row[3]))
    if last is None:raise ValueError('Missing benchmark')
    # Require the latest provider-ready session at the requested cutoff; no stale ranking.
    from datetime import timedelta
    latest=max(provider_ready_sessions({'symbol':'SPY','mic':'ARCX','currency':'USD'},(cutoff.date()-timedelta(days=15)).isoformat(),cutoff.date().isoformat(),asof))
    if last!=latest:raise ValueError('Sector series stale at analysis cutoff')
    scores=[]
    for symbol in SECTORS:
        ident='ARCX:'+symbol
        metrics={str(n):compare_run(db,run_id,ident,BENCH,n) for n in (5,20,60)}
        if any(m['rs_pp'] is None or m['acceleration_pp'] is None for m in metrics.values()):raise ValueError('Need complete 60-session window and five-session lag')
        scores.append({'sector':symbol,'metrics':{n:{k:m[k] for k in ('rs_pp','acceleration_pp')} for n,m in metrics.items()}})
    # Fixed descriptive ordering, not a fitted alpha model. Ties share rank.
    def key(x):return tuple(Decimal(x['metrics'][n]['rs_pp']) for n in ('20','60','5'))
    scores.sort(key=lambda x:(tuple(-v for v in key(x)),x['sector']))
    prev=None;rank=0
    for i,s in enumerate(scores,1):
        if key(s)!=prev:rank=i;prev=key(s)
        s['rank']=rank
    return {'mode':'FIXTURE','run_id':run_id,'asof':asof,'last_session':last,'benchmark':BENCH,'coverage':'11/11','ordering':'20-session relative strength; 60 then 5 tie-breakers; provisional descriptive ranking','basis':'provider-adjusted synthetic proxy; not verified total return','decision_eligible':False,'sectors':scores}

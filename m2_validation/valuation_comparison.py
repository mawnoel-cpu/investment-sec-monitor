"""Descriptive fixture-only comparisons; no ranking or trade eligibility."""
from decimal import Decimal
from engine import iso
from valuation import annual_valuation
from statistics import median

def compare_valuations(db, target, references, kind):
    if kind not in ('history','peer') or not 3<=len(references)<=30: raise ValueError('require 3–30 references and valid comparison kind')
    current=annual_valuation(db,**target)
    seen=set(); results=[]
    for ref in references:
        if kind=='history':
            if ref['cik']!=target['cik'] or ref['instrument']!=target['instrument'] or iso(ref['asof'])>=iso(target['asof']): raise ValueError('historical identity or cutoff mismatch')
            key=iso(ref['asof']).date()
        else:
            if ref['cik']==target['cik'] or ref['instrument']==target['instrument'] or iso(ref['asof'])!=iso(target['asof']): raise ValueError('peer identity or cutoff mismatch')
            key=ref['cik']
        if key in seen: raise ValueError('duplicate reference')
        seen.add(key)
        r=annual_valuation(db,**ref)
        if kind=='peer' and (r['price_session']!=current['price_session'] or abs((iso(r['period_end']+'T00:00:00Z')-iso(current['period_end']+'T00:00:00Z')).days)>120): raise ValueError('peer period mismatch')
        results.append(r)
    metrics={}
    for k,v in current['metrics'].items():
        vals=[Decimal(r['metrics'][k]) for r in results if r['metrics'][k] is not None]
        if v is None or len(vals)!=len(results): metrics[k]={'status':'INCOMPLETE'};continue
        x=Decimal(v); m=median(vals)
        metrics[k]={'status':'DESCRIPTIVE','minimum':str(min(vals)),'median':str(m),'maximum':str(max(vals)),'difference_from_median':str(x-m),'percentile_midrank':str(100*(Decimal(sum(y<x for y in vals))+Decimal(sum(y==x for y in vals))/2)/len(vals))}
    return {'mode':'FIXTURE','decision_eligible':False,'kind':kind,'target':current,'references':results,'metrics':metrics,'note':'Caller-selected sample; peer sector membership and split comparability not verified. No fair-value inference.'}

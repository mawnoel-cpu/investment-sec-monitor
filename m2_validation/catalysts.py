"""Fixture-only event calendar; no predicted price impact."""
from engine import iso
from datetime import timedelta

def upcoming(events,asof,horizon_days=30):
    cutoff=iso(asof)
    if not isinstance(horizon_days,int) or not 1<=horizon_days<=90:raise ValueError('horizon')
    seen=set(); result=[]
    for e in events:
        if e['mode']!='FIXTURE':raise ValueError('fixture only')
        if not all(isinstance(e[k],str) and e[k].strip() for k in ('id','ticker','source','counterargument')):raise ValueError('missing provenance')
        if e['id'] in seen:raise ValueError('duplicate event')
        seen.add(e['id'])
        known=iso(e['known_at']); event=iso(e['event_at'])
        if known>cutoff or not cutoff<event<=cutoff+timedelta(days=horizon_days):continue
        if e['status'] not in ('CONFIRMED','ESTIMATED','CANCELLED'):raise ValueError('event status')
        if e['status']=='CANCELLED':continue
        result.append(dict(e,decision_eligible=False,days_until=(event-cutoff).total_seconds()/86400))
    return {'mode':'FIXTURE','decision_eligible':False,'events':sorted(result,key=lambda e:(iso(e['event_at']),e['id']))}

"""Deterministic fixture data; absolutely no real-world trade candidates."""
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
import json
from engine import init,connect,ingest,evaluate
ROOT=Path(__file__).parent

def make_fixture():
    end=date(2026,12,14); sessions=[]; d=end
    # Explicit synthetic weekday calendar, not a real exchange calendar.
    while len(sessions)<66:
        if d.weekday()<5:sessions.append(d.isoformat())
        d-=timedelta(days=1)
    sessions.reverse(); records=[]
    for i,s in enumerate(sessions):
        obs=s+'T21:00:00+00:00';av=s+'T21:01:00+00:00'; cap=s+'T21:02:00+00:00'
        for sym,level in [('DEMO_A',100+i*.04),('DEMO_B',100+i*.13+(max(0,i-45)*.15)),('DEMO_BENCH',100+i*.07)]:
            records.append(dict(mode='FIXTURE',kind='price',instrument=sym,observed_at=obs,available_at=av,collected_at=cap,source='synthetic fixture generator',value=round(level,4),currency='USD',venue='SIM',session_state='CLOSED',session=s,basis='TOTAL_RETURN'))
        if s==sessions[-1]:
            for sym,price in [('DEMO_A',100),('DEMO_B',80)]: records.append(dict(mode='FIXTURE',kind='price',instrument=sym,observed_at=obs,available_at=av,collected_at=cap,source='synthetic fixture generator',value=price,currency='USD',venue='SIM',session_state='CLOSED',session=s,basis='UNADJUSTED'))
    for sym,base,bear in [('DEMO_A','0.04','-0.15'),('DEMO_B','0.09','-0.20')]:
        records.append(dict(mode='FIXTURE',kind='issuer',instrument=sym,observed_at='2026-12-10T15:00:00+00:00',available_at='2026-12-10T15:01:00+00:00',collected_at='2026-12-10T15:02:00+00:00',source='synthetic issuer fact; not SEC data',quality='VERIFIED_FIXTURE',base_return=base,downside_return=bear,eligible=True,thesis_verified=True,liquid=True,counterargument='Illustrative earnings miss could invalidate the scenario.'))
    cfg=dict(mode='FIXTURE',asof='2026-12-15T14:00:00+00:00',deadline='2026-12-16T14:00:00+00:00',sessions=sessions,portfolio=dict(weights={'DEMO_A':'0.50'},cash='0.50',reserved_cash='0.10'),incumbent='DEMO_A',candidate='DEMO_B',benchmark='DEMO_BENCH',currency='USD',venue='SIM',synthetic_policy=True,policy=dict(illustrative_step='0.10',illustrative_max_weight='0.60',illustrative_stress_limit='0.15',illustrative_cash_floor='0.10',incremental_cost='0.005',max_candidate_downside='0.25',price_max_hours=24,issuer_max_days=14))
    return records,cfg

def run(path):
    db=connect(path);init(db)
    records,cfg=make_fixture(); r=ingest(db,records,'FIXTURE',expected=len(records))
    archive=json.loads((ROOT/'fixtures/archive.json').read_text());a=ingest(db,archive,'ARCHIVE',expected=len(archive))
    if r['status']!='COMPLETE' or a['status']!='COMPLETE':raise RuntimeError((r,a))
    card=evaluate(db,cfg);db.close();return {'decision':card,'receipts':[r,a]}
if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--db',default=str(ROOT/'research.sqlite'));a=p.parse_args(); print(json.dumps(run(a.db),indent=2))

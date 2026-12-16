"""Fixture-only proposal arithmetic. No automatic trade inference or execution."""
from engine import iso, dec, digest

def allocation_violations(weights, cap, floor, sectors=None, sector_cap=None):
    """Shared percentage arithmetic; this does not qualify an investment."""
    if 'CASH' not in weights or any(v<0 for v in weights.values()) or sum(weights.values())!=100:
        raise ValueError('weights must be nonnegative and sum to 100')
    if not (0<cap<=100 and 0<=floor<=100):
        raise ValueError('invalid allocation limits')
    errors=[]
    if weights['CASH']<floor:errors.append('CASH_FLOOR_BREACH')
    if any(v>cap for k,v in weights.items() if k!='CASH'):errors.append('POSITION_CAP_BREACH')
    exposure={}
    if sector_cap is not None:
        if not 0<sector_cap<=100:raise ValueError('invalid sector limit')
        for instrument,weight in weights.items():
            if instrument=='CASH' or weight==0:continue
            sector=(sectors or {}).get(instrument)
            if not sector:errors.append('MISSING_SECTOR');continue
            exposure[sector]=exposure.get(sector,dec(0))+weight
        if any(v>sector_cap for v in exposure.values()):errors.append('SECTOR_CAP_BREACH')
    return sorted(set(errors)),exposure

def review(assessment, portfolio, proposal, limits, asof):
    now=iso(asof)
    if assessment['mode']!='FIXTURE' or assessment['decision_eligible'] is not False or iso(assessment['asof'])!=now:
        raise ValueError('matching fixture assessment required')
    if portfolio['mode']!='FIXTURE' or iso(portfolio['asof'])!=now: raise ValueError('matching fixture portfolio required')
    current={k:dec(v) for k,v in portfolio['weights'].items()}
    target={k:dec(v) for k,v in proposal['weights'].items()}
    cap=dec(limits['max_position_percent']); floor=dec(limits['min_cash_percent']); turnover=dec(limits['max_turnover_percent'])
    if not (0<cap<=100 and 0<=floor<=100 and 0<=turnover<=100): raise ValueError('invalid fixture limits')
    for weights in (current,target):
        if 'CASH' not in weights or any(v<0 for v in weights.values()) or sum(weights.values())!=100: raise ValueError('weights must be nonnegative and sum to 100')
    if allocation_violations(target,cap,floor)[0]: raise ValueError('target breaches limits')
    delta={k:target.get(k,dec(0))-current.get(k,dec(0)) for k in sorted(current.keys()|target.keys())}
    if sum(v for v in delta.values() if v>0)>turnover: raise ValueError('turnover limit')
    earliest=iso(proposal['earliest_execution']); deadline=iso(proposal['deadline'])
    if not now<=earliest<=deadline: raise ValueError('invalid decision dates')
    for k in ('thesis','alternative','opportunity_cost','trigger','counterargument','invalidation'):
        if not isinstance(proposal[k],str) or not proposal[k].strip(): raise ValueError('missing '+k)
    ranked={r['instrument'] for r in assessment['ranked']}; blocked={r['instrument'] for r in assessment['blocked']}
    buys=[k for k,v in delta.items() if k!='CASH' and v>0]; sells=[k for k,v in delta.items() if k!='CASH' and v<0]
    if any(k not in ranked or k in blocked for k in buys): raise ValueError('purchase lacks ranked research')
    action='ROTATION' if buys and sells else 'BUY' if buys else 'EXIT' if sells and all(target.get(k,0)==0 for k in sells) else 'TRIM' if sells else 'HOLD'
    return {'mode':'FIXTURE','decision_eligible':False,'execution_authorized':False,'outcome':'CONDITIONAL' if buys or sells else 'HOLD','proposed_action':action,'asof':asof,'assessment_hash':digest(assessment),'current_weights':{k:str(v) for k,v in current.items()},'target_weights':{k:str(v) for k,v in target.items()},'changes':{k:str(v) for k,v in delta.items()},'funding':{k:str(-v) for k,v in delta.items() if v<0},'proposal':proposal,'limits':limits,'blockers':['Synthetic inputs only','Trigger and thesis supplied by caller, not independently verified','No approved live mandate or execution permission']}

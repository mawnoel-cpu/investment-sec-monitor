"""Local fixture pipeline: deterministic cash-funded scenario, never execution."""
from engine import dec, iso
from opportunity import assess
from decision_gate import review

def generate(assessment, portfolio, limits, deadline):
    t=assessment['asof']; now=iso(t)
    if assessment['mode']!='FIXTURE' or assessment['decision_eligible'] is not False or portfolio['mode']!='FIXTURE' or iso(portfolio['asof'])!=now or iso(deadline)<now:raise ValueError('invalid fixture scope or deadline')
    weights={k:dec(v) for k,v in portfolio['weights'].items()}
    if 'CASH' not in weights or sum(weights.values())!=100 or any(v<0 for v in weights.values()):raise ValueError('invalid portfolio weights')
    if not (0<dec(limits['max_position_percent'])<=100 and 0<=dec(limits['min_cash_percent'])<=100 and 0<=dec(limits['max_turnover_percent'])<=100):raise ValueError('invalid limits')
    ranked=assessment['ranked']; blocked={r['instrument'] for r in assessment['blocked']}
    # No arbitrary tie-break or cross-sector ranking. Require one unique leader.
    leaders=[r for r in ranked if r['front']==1 and r['instrument'] not in blocked]
    if len(leaders)!=1 or blocked:
        return {'outcome':'REJECT','reason':'No unique fully covered leader; no proposal generated','execution_authorized':False}
    leader=leaders[0]['instrument']
    size=min(dec(limits['max_position_percent'])-weights.get(leader,dec(0)),weights['CASH']-dec(limits['min_cash_percent']),dec(limits['max_turnover_percent']))
    funding='CASH'
    if size<=0:
        # Only a strictly dominated held peer in the same sector can fund a fixture rotation.
        lead=leaders[0]
        peers=[r for r in ranked if r['instrument']!=leader and weights.get(r['instrument'],0)>0 and r.get('sector')==lead.get('sector') and lead.get('sector') and r.get('axes') and lead.get('axes') and len(r['axes'])==len(lead['axes']) and all(dec(a)>=dec(b) for a,b in zip(lead['axes'],r['axes'])) and any(dec(a)>dec(b) for a,b in zip(lead['axes'],r['axes']))]
        if len(peers)!=1:return {'outcome':'REJECT','reason':'No unique dominated held peer or cash capacity','execution_authorized':False}
        funding=peers[0]['instrument'];size=min(dec(limits['max_position_percent'])-weights.get(leader,dec(0)),weights[funding],dec(limits['max_turnover_percent']))
        if size<=0:return {'outcome':'REJECT','reason':'No rotation capacity','execution_authorized':False}
    target=dict(weights);target[leader]=target.get(leader,dec(0))+size;target[funding]-=size
    proposal=dict(weights={k:str(v) for k,v in target.items()},earliest_execution=t,deadline=deadline,thesis='Unique within-sector Pareto leader in synthetic research',alternative='Retain '+funding,opportunity_cost='Retain '+funding+' versus candidate exposure; expected return not calibrated',trigger='Fixture scenario only; live data and approved mandate required',counterargument='Descriptive metrics do not establish future excess returns',invalidation='Loss of unique leadership or breach of supplied limits')
    return review(assessment,portfolio,proposal,limits,t)

def run(db,research,portfolio,limits,deadline):
    assessment=assess(db,**research)
    return {'mode':'FIXTURE','decision_eligible':False,'assessment':assessment,'scenario':generate(assessment,portfolio,limits,deadline)}

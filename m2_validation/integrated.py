"""Local fixture pipeline: deterministic cash-funded scenario, never execution."""
from engine import dec, iso
from opportunity import assess
from decision_gate import review

def run_source(db,packet,memo,actions,request,clock=None):
    """Persist an analyst judgment only after independent source/rule checks."""
    import json
    from datetime import datetime,timezone
    from engine import canonical,digest
    from paper_account import status,check_limits,checked,ConflictError
    from source_decision import qualify
    from decision_policy import next_window
    stamp=iso(clock) if clock else datetime.now(timezone.utc);asof=request['asof']
    if iso(asof)>stamp:raise ValueError('Future decision')
    account=status(db,request['account_id'],stamp.isoformat());rules=account.get('decision_rules',{})
    if account['status']!='STARTER_CONFIGURED' or rules.get('status')!='ACTIVE':raise ValueError('Approved account required')
    for field,value in [('expected_policy_id',account['policy']['id']),('expected_snapshot_id',account['snapshot']['id']),('expected_rules_id',rules['id'])]:
        if request[field]!=value:raise ConflictError('Practice configuration changed')
    q=qualify(db,packet,memo,actions,asof);judgment=memo['decision'];outcome=judgment['outcome']
    if outcome not in ('ACT','HOLD','REJECT','CONDITIONAL'):raise ValueError('Explicit decision required')
    for field in ('reason','cash_comparison','strongest_alternative','counterargument','trigger','invalidation','funding','proposed_action'):
        if not judgment.get(field):raise ValueError('Incomplete decision: '+field)
    weights=judgment['target_weights'];metadata={i:c['instrument_metadata'] for i,c in memo['companies'].items() if i in weights}
    if set(weights)-{'CASH'}-set(memo['companies']):raise ValueError('Unqualified purchase')
    if outcome in ('HOLD','REJECT') and any(dec(v)!=0 for k,v in weights.items() if k!='CASH'):raise ValueError('No-action outcome cannot add holdings')
    window=next_window(asof)
    if iso(window['expires_at'])<=stamp:raise ValueError('Expired decision window')
    constraint=check_limits(db,{**{k:request[k] for k in ('account_id','expected_policy_id','expected_snapshot_id','expected_rules_id','asof')},
        'target_weights':weights,'instrument_metadata':metadata,'deadline':window['expires_at'],'estimated_cost_usd':None},clock=stamp.isoformat())
    if constraint['constraint_status']!='PASS':raise ValueError('Approved limits violated: '+','.join(constraint['violations']))
    # Review-time changes alone cannot renew an unchanged decision packet.
    memo_material={k:v for k,v in memo.items() if k not in ('id','reviewed_at')}
    material=digest([account['policy']['id'],account['snapshot']['id'],rules['id'],q['returns']['lineage'],q['issuer_reviews'],memo_material,actions['instruments']])
    db.execute('CREATE TABLE IF NOT EXISTS source_decisions(id TEXT PRIMARY KEY,material_key TEXT NOT NULL UNIQUE,expires_at TEXT NOT NULL,payload TEXT NOT NULL)');db.commit()
    old=checked(db.execute('SELECT id,payload FROM source_decisions WHERE material_key=?',(material,)).fetchone())
    if old:return old
    record=dict(schema_version='0.23',mode='SOURCE_PAPER_DECISION',asof=asof,account_id=account['account_id'],outcome=outcome,
        **{k:v for k,v in judgment.items() if k!='outcome'},current_weights=account['snapshot']['weights'],
        policy_id=account['policy']['id'],snapshot_id=account['snapshot']['id'],rules_id=rules['id'],window=window,
        earliest_eligible_execution=window['recheck_at'],constraints=constraint['approved_rule_checks'],constraint_receipt_id=constraint['id'],
        qualification=q,material_key=material,decision_eligible=True,execution_authorized=False,changes_account=False,
        source_values_displayed=False,volume_signal_eligible=False,
        limitations=['Analyst judgment; no calibrated excess-return forecast.','M3 backtesting and M4 paper fills are outside M2.','Cash/account valuation is the verified opening state only.'])
    rid=digest(record)
    with db:db.execute('INSERT INTO source_decisions VALUES(?,?,?,?)',(rid,material,window['expires_at'],canonical(record)))
    saved=checked(db.execute('SELECT id,payload FROM source_decisions WHERE id=?',(rid,)).fetchone())
    if saved!={'id':rid,**record}:raise RuntimeError('Decision readback failure')
    return saved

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

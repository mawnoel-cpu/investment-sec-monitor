"""Research-only vertical slice. No order, approval or brokerage methods."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib, json, sqlite3
from pathlib import Path
D=Decimal
ROOT=Path(__file__).parent
VERSION='M2-0.1'
def iso(s):
    t=datetime.fromisoformat(s.replace('Z','+00:00'))
    if t.tzinfo is None: raise ValueError('timezone required')
    return t.astimezone(timezone.utc)
def canonical(x): return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False)
def digest(x): return hashlib.sha256(canonical(x).encode()).hexdigest()
def dec(x):
    y=D(str(x))
    if not y.is_finite(): raise ValueError('nonfinite')
    return y
def connect(path):
    db=sqlite3.connect(path); db.row_factory=sqlite3.Row; db.execute('PRAGMA foreign_keys=ON'); return db
def init(db):
    db.executescript('''CREATE TABLE IF NOT EXISTS observations (id TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode IN ('FIXTURE','ARCHIVE')), kind TEXT NOT NULL, instrument TEXT NOT NULL, observed_at TEXT NOT NULL, available_at TEXT, collected_at TEXT, source TEXT NOT NULL, payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS receipts (id TEXT PRIMARY KEY, mode TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS decisions (id TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode='FIXTURE'), asof TEXT NOT NULL, payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS decision_inputs (decision_id TEXT REFERENCES decisions(id), observation_id TEXT REFERENCES observations(id), PRIMARY KEY(decision_id,observation_id));''')
def validate(r):
    if r['mode'] not in ('FIXTURE','ARCHIVE'): raise ValueError('mode')
    obs=iso(r['observed_at']); av=iso(r['available_at']) if r.get('available_at') else None; cap=iso(r['collected_at']) if r.get('collected_at') else None
    if av and av<obs or cap and av and cap<av: raise ValueError('chronology')
    if not r['source']: raise ValueError('source missing')
    if r['kind']=='price' and (dec(r['value'])<=0 or not r.get('currency') or not r.get('venue') or r.get('session_state')!='CLOSED'): raise ValueError('invalid close')
    if r['mode']=='FIXTURE' and (not av or not cap): raise ValueError('fixture missing timestamps')
    if r['kind']=='filing' and not r.get('accession'): raise ValueError('missing accession')
def ingest(db, records, mode, expected=None, inject=None):
    """Atomic validated insert/readback; same batch rerunnable. Receipt is separate on failure."""
    errors=[]; valid=[]; seen={}
    if mode not in ('FIXTURE','ARCHIVE'): raise ValueError('mode')
    for r in records:
        try:
            validate(r)
            if r['mode']!=mode: raise ValueError('mode mismatch')
            key=(r['kind'],r['instrument'],r.get('accession') or r['observed_at'],r.get('revision','1'),r.get('basis'))
            if key in seen and seen[key]!=digest(r): raise ValueError('conflicting batch key')
            seen[key]=digest(r); valid.append(r)
        except (KeyError,ValueError,InvalidOperation,TypeError) as e: errors.append(str(e))
    if expected is not None and len(seen)!=expected: errors.append(f'expected {expected}; unique valid {len(seen)}')
    ids=sorted(set(digest(r) for r in valid)); rid=digest({'mode':mode,'ids':ids,'expected':expected,'errors':errors,'inject':inject})
    count=0
    try:
        with db:
            if inject=='fetch': raise RuntimeError('simulated upstream failure')
            if errors: raise ValueError('batch quarantined: '+ '; '.join(errors))
            for r in valid:
                k=digest(r); obs=iso(r['observed_at']).isoformat(); av=iso(r['available_at']).isoformat() if r.get('available_at') else None; cap=iso(r['collected_at']).isoformat() if r.get('collected_at') else None
                # Reject conflicting same natural key across runs; distinct revisions are allowed.
                rows=db.execute('SELECT payload FROM observations WHERE mode=? AND kind=? AND instrument=? AND observed_at=?',(mode,r['kind'],r['instrument'],obs)).fetchall()
                for old in rows:
                    o=json.loads(old[0]); same=(o.get('accession')==r.get('accession') and o.get('revision','1')==r.get('revision','1') and o.get('basis')==r.get('basis'))
                    if same and digest(o)!=k: raise ValueError('conflicting persisted natural key')
                db.execute('INSERT OR IGNORE INTO observations VALUES (?,?,?,?,?,?,?,?,?)',(k,mode,r['kind'],r['instrument'],obs,av,cap,r['source'],canonical(r)))
            if inject=='write': raise RuntimeError('simulated write failure')
            for k in ids:
                row=db.execute('SELECT payload FROM observations WHERE id=?',(k,)).fetchone()
                if not row or digest(json.loads(row[0]))!=k or inject=='readback': raise RuntimeError('readback mismatch')
            count=len(ids)
            if not count: raise RuntimeError('empty batch')
        status='COMPLETE' if inject!='output' else 'PARTIAL'
        if inject=='output': errors.append('simulated output failure; checkpoint withheld')
    except (ValueError,RuntimeError,sqlite3.Error) as e: status='FAILED'; errors.append(str(e)); count=0
    receipt={'id':rid,'mode':mode,'status':status,'expected':expected,'verified_records':count,'errors':errors,'checkpoint_advanced':status=='COMPLETE','scope':'offline import only','version':VERSION}
    with db: db.execute('INSERT OR REPLACE INTO receipts VALUES (?,?,?,?)',(rid,mode,status,canonical(receipt)))
    return receipt

def snapshot(db,asof,mode='FIXTURE'):
    t=iso(asof).isoformat()
    # Archive records without known availability cannot enter any operational snapshot.
    rows=db.execute('SELECT * FROM observations WHERE mode=? AND available_at<=? AND collected_at<=? ORDER BY available_at,collected_at,id',(mode,t,t)).fetchall()
    latest={}
    for row in rows:
        r=json.loads(row['payload']); k=(r['kind'],r['instrument'],r.get('accession') or r['observed_at'],r.get('basis')); latest[k]=(row['id'],r)
    return list(latest.values())

def relative_strength(series,bench,sessions,n,lag=5):
    """Adapt matched-session complete-window return approach in ft_sector_rotation.py.
    Sessions explicitly supplied by fixture/calendar; no missing-session compression.
    AR-001 uses same-currency total-return levels and separate acceleration.
    """
    def rs(days):
        if len(days)!=n+1 or any(x not in series or x not in bench for x in days): return None
        return (dec(series[days[-1]])/dec(series[days[0]])-dec(bench[days[-1]])/dec(bench[days[0]]))*100
    now=rs(sessions[-(n+1):]); before=rs(sessions[-(n+lag+1):-lag]) if len(sessions)>=n+lag+1 else None
    return {'rs_pp':str(now.quantize(D('.0001'))) if now is not None else None,'acceleration_pp':str((now-before).quantize(D('.0001'))) if now is not None and before is not None else None,'status':'RESEARCH_ONLY' if now is not None else 'MISSING'}

def evaluate(db, config):
    if config.get('mode')!='FIXTURE': raise ValueError('Only synthetic portfolio supported')
    asof=config['asof']; t=iso(asof); deadline=iso(config['deadline']); rows=snapshot(db,asof); used=[]; errors=[]
    pos=config['portfolio']; held=config['incumbent']; candidate=config['candidate']; bench=config['benchmark']; policy=config['policy']; weights={k:dec(v) for k,v in pos['weights'].items()}; cash=dec(pos['cash']); reserved=dec(pos['reserved_cash']); step=dec(policy['illustrative_step']); maxweight=dec(policy['illustrative_max_weight']); maxloss=dec(policy['illustrative_stress_limit']); mincash=dec(policy['illustrative_cash_floor'])
    if any(v<0 for v in weights.values()) or cash<0 or reserved<0 or reserved>cash or sum(weights.values())+cash!=1 or held not in weights or held==candidate or not (0<step<=1) or not (0<maxweight<=1) or not (0<=mincash<=1) or not (0<=maxloss<=1): raise ValueError('invalid fixture portfolio/policy')
    if not config.get('synthetic_policy'): raise ValueError('live policy unset')
    facts={}; prices={}; levels={}
    for oid,r in rows:
        if r['kind']=='price':
            if r['instrument'] in (held,candidate,bench):
                used.append(oid)
                if r.get('basis')=='TOTAL_RETURN' and r['currency']==config['currency'] and r['venue']==config['venue']: levels.setdefault(r['instrument'],{})[r['session']]=r['value']
                if r.get('basis')=='UNADJUSTED' and r['currency']==config['currency'] and r['venue']==config['venue']: prices[r['instrument']]=r
        if r['kind']=='issuer' and r['instrument'] in (held,candidate): facts[r['instrument']]=r; used.append(oid)
    for sym in (held,candidate):
        p=prices.get(sym); f=facts.get(sym)
        if not p or not (timedelta(0)<=t-iso(p['observed_at'])<=timedelta(hours=policy['price_max_hours'])): errors.append(f'{sym}: missing/stale same-venue price')
        if not f or f.get('quality')!='VERIFIED_FIXTURE' or not (timedelta(0)<=t-iso(f['observed_at'])<=timedelta(days=policy['issuer_max_days'])): errors.append(f'{sym}: missing/stale material issuer evidence')
    metrics={k:{str(n):relative_strength(levels.get(k,{}),levels.get(bench,{}),config['sessions'],n) for n in (5,20,60)} for k in (held,candidate)}
    current={k:str(v) for k,v in weights.items()}; target=current.copy(); post=cash; action='CONDITIONAL'; why='Critical inputs missing'; edge=None; stress=None
    # Candidate is compared by explicit scenario assumptions, not research-only RS.
    if deadline<=t: action='REJECT'; why='Decision deadline expired'; errors.append('EXPIRED')
    elif not errors:
        a,b=facts[held],facts[candidate]
        cost=dec(policy['incremental_cost']); edge=dec(b['base_return'])-dec(a['base_return'])-cost
        proposed=dict(weights); proposed[held]-=step; proposed[candidate]=proposed.get(candidate,D(0))+step
        stress=sum(w*dec(facts[k]['downside_return']) for k,w in proposed.items() if k in facts)
        uncovered=set(k for k,w in proposed.items() if w>0)-facts.keys()
        eligible=(b.get('eligible') is True and b.get('thesis_verified') is True and b.get('liquid') is True and bool(b.get('counterargument')) and dec(b['downside_return'])>=-dec(policy['max_candidate_downside']) and dec(b['base_return'])>cost)
        if not eligible: action='HOLD' if a.get('thesis_verified') is True else 'CONDITIONAL';why='Replacement fails independent qualification; no forced rotation'
        elif uncovered or proposed[held]<0 or max(proposed.values())>maxweight or stress < -maxloss or cash<mincash or cash-reserved < step*cost or cash-step*cost<mincash: action='CONDITIONAL'; why='Illustrative risk/funding gate blocks proposed rotation';errors.append('RISK_OR_FUNDING')
        elif edge<=0: action='HOLD';why='Replacement has no positive incremental base scenario edge after costs'
        else:
            # fees funded from cash; weights normalized to post-cost NAV.
            fee=step*cost; nav=D(1)-fee; normalized={k:v/nav for k,v in proposed.items()}; normalized_cash=(cash-fee)/nav
            normalized_stress=stress/nav
            if max(normalized.values())>maxweight or normalized_stress < -maxloss or normalized_cash<mincash:
                action='CONDITIONAL';why='Post-cost allocation violates fixture risk policy';errors.append('POST_COST_RISK')
            else: action='ACT';why='Independent fixture qualification and positive incremental scenario edge; risk/funding pass';target={k:str(v) for k,v in normalized.items()};post=normalized_cash
    payload={'mode':'FIXTURE','environment':'RESEARCH_ONLY','version':VERSION,'asof':asof,'deadline':config['deadline'],'action':action,'transaction':'ROTATE' if action=='ACT' else None,'incumbent':held,'candidate':candidate,'current_weights':current,'proposed_weights':target,'cash_before':str(cash),'cash_after':str(post),'funding':'Incumbent reduction; costs from unreserved fixture cash' if action=='ACT' else 'None','reason':why,'comparison_edge':str(edge) if edge is not None else None,'stress_estimate':str(stress) if stress is not None else None,'errors':errors,'metrics':metrics,'comparison_basis':'Synthetic base scenarios, not expected returns; research metrics cannot authorize action','counterargument':facts.get(candidate,{}).get('counterargument','Missing issuer evidence'),'invalidation':'Any critical input changes, scenario edge nonpositive, risk/funding gate fails, or deadline expires','execution_window':'NONE — research-only; no executable orders','input_ids':sorted(set(used)),'policy_hash':digest(config),'data_status':'PARTIAL' if errors else 'COMPLETE_FIXTURE'}
    did=digest(payload);payload['id']=did
    with db:
        db.execute('INSERT OR IGNORE INTO decisions VALUES (?,?,?,?)',(did,'FIXTURE',asof,canonical(payload)))
        for oid in payload['input_ids']:db.execute('INSERT OR IGNORE INTO decision_inputs VALUES (?,?)',(did,oid))
        if json.loads(db.execute('SELECT payload FROM decisions WHERE id=?',(did,)).fetchone()[0])!=payload: raise RuntimeError('decision readback')
    return payload

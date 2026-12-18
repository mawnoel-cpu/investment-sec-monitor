"""Versioned local practice setup and allocation checks; no orders or fills.

Source/price qualification is deliberately not implied by passing arithmetic.
User settings enter through an explicit local import, never a web request.
"""
import argparse
import json
import re
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from engine import canonical, connect, dec, digest, iso
from decision_gate import allocation_violations
from sector_strength import SECTORS

SCHEMA_VERSION='0.18'
OPEN_GATES=(
    'QUALIFIED_SOURCE_DECISION_INPUTS', 'PRICE_STORAGE_DISPLAY_ENTITLEMENT',
    'VALIDATED_PRICES_AND_ADJUSTMENTS', 'APPROVED_SOURCE_AGE_POLICY',
    'APPROVED_COST_AND_LIQUIDITY_POLICY', 'APPROVED_STRESS_AND_DRAWDOWN_POLICY',
    'VERIFIED_INSTRUMENT_AND_SECTOR_MAPPING', 'EXECUTION_WINDOW_AND_EXPIRY_POLICY',
    'VALIDATED_BENCHMARK_AND_COMPARISON',
)
SETTING_KEYS={'initial_cash','currency','horizon_days','max_position_percent',
              'max_sector_percent','min_cash_percent','instrument_scope','borrowing_allowed'}
CONFIG_KEYS={'schema_version','account_id','mode','version','previous_policy_id',
             'effective_at','approval','settings'}
REQUEST_KEYS={'account_id','expected_policy_id','expected_snapshot_id','asof','deadline',
              'target_weights','instrument_metadata','estimated_cost_usd'}


class ConflictError(ValueError):pass
class IntegrityError(RuntimeError):pass


def now():return datetime.now(timezone.utc)


def amount(value):
    # No binary float or boolean coercion in the new money/weight contract.
    if not isinstance(value,str) or len(value)>40:
        raise ValueError('Decimal strings required')
    result=dec(value)
    if result.as_tuple().exponent < -6:
        raise ValueError('At most six decimal places supported')
    return result


def init_paper(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS paper_policies (
      id TEXT PRIMARY KEY,account_id TEXT NOT NULL,version INTEGER NOT NULL,
      effective_at TEXT NOT NULL,payload TEXT NOT NULL,
      UNIQUE(account_id,version));
    CREATE TABLE IF NOT EXISTS paper_snapshots (
      id TEXT PRIMARY KEY,account_id TEXT NOT NULL UNIQUE,payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS paper_limit_checks (
      id TEXT PRIMARY KEY,account_id TEXT NOT NULL,
      policy_id TEXT NOT NULL REFERENCES paper_policies(id),
      snapshot_id TEXT NOT NULL REFERENCES paper_snapshots(id),payload TEXT NOT NULL);
    ''')


def ready(db):
    found={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('paper_policies','paper_snapshots','paper_limit_checks')")}
    if found and len(found)!=3:raise IntegrityError('Incomplete practice schema')
    return bool(found)


def checked(row):
    if not row:return None
    identity,payload=row
    obj=json.loads(payload)
    if digest(obj)!=identity:raise IntegrityError('Practice record integrity failure')
    return {'id':identity,**obj}


def validate_config(config):
    if not isinstance(config,dict) or set(config)!=CONFIG_KEYS or config['schema_version']!=SCHEMA_VERSION:
        raise ValueError('Invalid practice configuration contract')
    if not re.fullmatch(r'[A-Z0-9][A-Z0-9_-]{0,63}',config['account_id']):raise ValueError('Invalid account ID')
    if config['mode'] not in ('PAPER_SETUP','FIXTURE'):raise ValueError('Practice setup or fixture only')
    if type(config['version']) is not int or config['version']<1:raise ValueError('Invalid policy version')
    iso(config['effective_at'])
    approval=config['approval']
    if not isinstance(approval,dict) or set(approval)!={'authority','scope','basis'}:
        raise ValueError('Explicit approval record required')
    expected='USER' if config['mode']=='PAPER_SETUP' else 'SYNTHETIC_TEST'
    if approval['authority']!=expected or approval['scope']!='STARTER_CONFIGURATION_ONLY' or not isinstance(approval['basis'],str) or not approval['basis'].strip():
        raise ValueError('Practice approval scope mismatch')
    settings=config['settings']
    if not isinstance(settings,dict) or set(settings)!=SETTING_KEYS:raise ValueError('Explicit starter settings required')
    if settings['currency']!='USD' or settings['instrument_scope']!='US_COMMON_STOCKS' or settings['borrowing_allowed'] is not False:
        raise ValueError('Unsupported practice scope')
    cash=amount(settings['initial_cash'])
    if not 0<cash<=Decimal('1000000000') or cash!=cash.quantize(Decimal('.01')):raise ValueError('Invalid starting cash')
    if type(settings['horizon_days']) is not int or not 1<=settings['horizon_days']<=3650:raise ValueError('Invalid horizon')
    cap=amount(settings['max_position_percent']);sector=amount(settings['max_sector_percent']);floor=amount(settings['min_cash_percent'])
    if not 0<cap<=sector<=100 or not 0<=floor<=100:raise ValueError('Invalid starter limits')


def install(db,config,recorded_at=None):
    validate_config(config)
    clock=iso(recorded_at) if recorded_at else now()
    if iso(config['effective_at'])>clock:raise ValueError('Future approval is not effective')
    init_paper(db)
    account=config['account_id'];identity=digest(config)
    with db:
        existing=db.execute('SELECT id,payload FROM paper_policies WHERE account_id=? AND version=?',(account,config['version'])).fetchone()
        if existing:
            checked(existing)
            if existing[0]!=identity:raise ConflictError('Policy version already exists with different content')
        else:
            previous=checked(db.execute('SELECT id,payload FROM paper_policies WHERE account_id=? ORDER BY version DESC LIMIT 1',(account,)).fetchone())
            if config['version']!=(previous['version']+1 if previous else 1) or config['previous_policy_id']!=(previous['id'] if previous else None):
                raise ConflictError('Policy lineage mismatch')
            if previous and (iso(config['effective_at'])<iso(previous['effective_at']) or config['mode']!=previous['mode'] or any(config['settings'][k]!=previous['settings'][k] for k in ('initial_cash','currency'))):
                raise ConflictError('Cannot rewrite account origin or policy history')
            db.execute('INSERT INTO paper_policies VALUES (?,?,?,?,?)',(identity,account,config['version'],iso(config['effective_at']).isoformat(),canonical(config)))
        snapshot=checked(db.execute('SELECT id,payload FROM paper_snapshots WHERE account_id=?',(account,)).fetchone())
        if not snapshot:
            if config['version']!=1:raise IntegrityError('Initial practice snapshot is missing')
            snapshot=dict(schema_version=SCHEMA_VERSION,account_id=account,mode=config['mode'],
                          asof=iso(config['effective_at']).isoformat(),currency='USD',
                          nav=config['settings']['initial_cash'],cash=config['settings']['initial_cash'],
                          reserved_cash='0.00',positions=[],pending_orders=[],weights={'CASH':'100'},
                          origin='APPROVED_VIRTUAL_OPENING_BALANCE',execution_authorized=False)
            sid=digest(snapshot)
            db.execute('INSERT INTO paper_snapshots VALUES (?,?,?)',(sid,account,canonical(snapshot)))
    result=status(db,account,clock.isoformat())
    if result['policy']['id']!=identity:raise IntegrityError('Installed policy readback mismatch')
    return result


def status(db,account_id='PAPER-001',asof=None):
    clock=iso(asof) if asof else now()
    empty=dict(schema_version=SCHEMA_VERSION,status='NOT_CONFIGURED',mode='RESEARCH_ONLY',
               decision_eligible=False,execution_authorized=False,account_id=account_id)
    if not ready(db):return empty
    policy=checked(db.execute('SELECT id,payload FROM paper_policies WHERE account_id=? AND effective_at<=? ORDER BY version DESC LIMIT 1',(account_id,clock.isoformat())).fetchone())
    if not policy:return empty
    validate_config({k:v for k,v in policy.items() if k!='id'})
    if policy['account_id']!=account_id or iso(policy['effective_at'])>clock:
        raise IntegrityError('Practice policy index mismatch')
    snapshot=checked(db.execute('SELECT id,payload FROM paper_snapshots WHERE account_id=?',(account_id,)).fetchone())
    if not snapshot or snapshot['account_id']!=account_id or snapshot['mode']!=policy['mode'] or snapshot['weights']!={'CASH':'100'} or snapshot['positions'] or snapshot['pending_orders'] or snapshot['reserved_cash']!='0.00' or snapshot['cash']!=policy['settings']['initial_cash'] or snapshot['nav']!=snapshot['cash']:
        raise IntegrityError('Practice snapshot differs from validated opening state')
    if iso(snapshot['asof'])>clock:raise IntegrityError('Practice snapshot is after cutoff')
    from decision_policy import active,RESOLVED_GATES
    try:rules=active(db,account_id,policy['id'],clock.isoformat())
    except RuntimeError:raise IntegrityError('Decision policy integrity failure') from None
    missing=[g for g in OPEN_GATES if rules['status']!='ACTIVE' or g not in RESOLVED_GATES]
    return dict(schema_version=SCHEMA_VERSION,status='STARTER_CONFIGURED',mode=policy['mode'],
                account_id=account_id,asof=clock.isoformat(),policy=policy,snapshot=snapshot,
                decision_rules=rules,missing_gates=missing,decision_eligible=False,execution_authorized=False,
                note='Approved practice settings only. No qualified paper decision, fill or live order.')


def check_limits(db,request,clock=None):
    if not isinstance(request,dict) or set(request) not in (REQUEST_KEYS,REQUEST_KEYS|{'expected_rules_id'}):raise ValueError('Invalid limit-check contract; caller limits are not accepted')
    asof=iso(request['asof']);current_clock=iso(clock) if clock else now()
    if asof>current_clock:raise ValueError('Future check cutoff')
    # Always bind to the current policy, not a historical policy selected by the caller.
    if db.in_transaction:raise ValueError('Dedicated transaction required for practice check')
    db.execute('BEGIN IMMEDIATE')
    with db:
        account=status(db,request['account_id'],current_clock.isoformat())
        if account['status']!='STARTER_CONFIGURED':raise ConflictError('Practice account is not configured')
        policy=account['policy'];snapshot=account['snapshot'];settings=policy['settings']
        rules=account['decision_rules']
        if rules['status']=='REAPPROVAL_REQUIRED':raise ConflictError('Decision rules require approval for this starter policy')
        if rules['status']=='ACTIVE' and request.get('expected_rules_id')!=rules['id']:
            raise ConflictError('Decision rules changed; refresh before checking')
        if rules['status']=='ACTIVE' and asof<iso(rules['effective_at']):
            raise ConflictError('Check predates approved decision rules')
        if rules['status']!='ACTIVE' and request.get('expected_rules_id') is not None:
            raise ConflictError('Decision rules are not active')
        if request['expected_policy_id']!=policy['id'] or request['expected_snapshot_id']!=snapshot['id']:
            raise ConflictError('Practice policy or snapshot changed; refresh before checking')
        if asof<max(iso(policy['effective_at']),iso(snapshot['asof'])):raise ConflictError('Check predates approved setup')
        deadline=iso(request['deadline'])
        if not asof<=deadline<=asof+timedelta(days=settings['horizon_days']):raise ValueError('Deadline outside approved horizon')
        weights=request['target_weights'];metadata=request['instrument_metadata']
        if not isinstance(weights,dict) or not 1<=len(weights)<=100 or not isinstance(metadata,dict):raise ValueError('Invalid target allocation')
        if any(not isinstance(k,str) or (k!='CASH' and not re.fullmatch(r'(XNGS|XNYS|ARCX):[A-Z][A-Z0-9.\-]{0,14}',k)) for k in weights):raise ValueError('Unsupported instrument identifier')
        target={k:amount(v) for k,v in weights.items()}
        if set(metadata)!=set(target)-{'CASH'}:raise ValueError('Metadata must match the target instruments')
        sectors={};scope_errors=[]
        for instrument,item in metadata.items():
            if not isinstance(item,dict) or set(item)!={'sector','asset_type','listing_country'}:raise ValueError('Invalid instrument metadata')
            if item['sector'] not in SECTORS:scope_errors.append('UNKNOWN_SECTOR')
            else:sectors[instrument]=item['sector']
            if item['asset_type']!='COMMON_STOCK' or item['listing_country']!='US':scope_errors.append('INSTRUMENT_OUTSIDE_APPROVED_SCOPE')
        errors,exposure=allocation_violations(target,amount(settings['max_position_percent']),amount(settings['min_cash_percent']),sectors,amount(settings['max_sector_percent']))
        errors=sorted(set(errors+scope_errors))
        estimate=request['estimated_cost_usd'];net_nav=None;target_values=None;risk=None
        if rules['status']=='ACTIVE':
            from decision_policy import constraints,next_window
            risk=constraints(snapshot,target,rules['rules'])
            if estimate is not None and amount(estimate)!=amount(risk['cost_usd']):
                raise ValueError('Caller cost differs from approved cost model')
            estimate=risk['cost_usd']
            if not risk['stress_pass']:errors.append('ACCOUNT_STRESS_LIMIT_BREACH')
            if risk['drawdown_purchase_pause'] and any(k!='CASH' and v>0 for k,v in target.items()):errors.append('DRAWDOWN_PURCHASE_PAUSE')
            if deadline!=iso(next_window(request['asof'])['expires_at']):raise ValueError('Deadline differs from approved next-session expiry')
        if estimate is None:errors.append('MISSING_COST_ESTIMATE')
        else:
            cost=amount(estimate);nav=amount(snapshot['nav'])
            if cost<0 or cost>=nav or cost!=cost.quantize(Decimal('.01')):raise ValueError('Invalid cost estimate')
            net_nav=nav-cost
            # Values are scenarios, not rounded executable units or fills.
            target_values={k:format(net_nav*v/100,'f') for k,v in target.items()}
        receipt=dict(schema_version=SCHEMA_VERSION,account_id=account['account_id'],mode=account['mode'],
                     asof=request['asof'],policy_id=policy['id'],snapshot_id=snapshot['id'],request=request,
                     constraint_status='PASS' if not errors else 'FAIL',violations=errors,
                     target_weights={k:str(v) for k,v in target.items()},
                     sector_weights={k:str(v) for k,v in exposure.items()},
                     estimated_post_cost_nav=str(net_nav) if net_nav is not None else None,
                     target_values=target_values,missing_gates=account['missing_gates'],
                     metadata_status='CALLER_SUPPLIED_UNVERIFIED',decision_eligible=False,
                     execution_authorized=False,changes_account=False,
                     note='Allocation arithmetic only; no investment recommendation or fill.')
        if risk is not None:receipt.update(decision_rules_id=rules['id'],approved_rule_checks=risk)
        rid=digest(receipt)
        db.execute('INSERT OR IGNORE INTO paper_limit_checks VALUES (?,?,?,?,?)',(rid,account['account_id'],policy['id'],snapshot['id'],canonical(receipt)))
        saved=checked(db.execute('SELECT id,payload FROM paper_limit_checks WHERE id=?',(rid,)).fetchone())
        if saved!={'id':rid,**receipt}:raise IntegrityError('Practice check readback mismatch')
    return saved


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--db',required=True);parser.add_argument('--config',required=True)
    args=parser.parse_args()
    with closing(connect(args.db)) as db:
        result=install(db,json.loads(Path(args.config).read_text()))
        print(json.dumps(result,indent=2))

"""Versioned, explicitly approved practice rules; no licensing or order powers."""
import argparse
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

import exchange_calendars as xc
from engine import canonical, connect, dec, digest, iso

RULES={
    'benchmark':'SPY_TOTAL_RETURN_REQUIRES_ADJUSTMENT_VALIDATION',
    'price_freshness':'LATEST_PROVIDER_READY_COMPLETED_US_SESSION',
    'issuer_evidence':'LATEST_ANNUAL_AND_QUARTERLY_PLUS_SUBSEQUENT_MATERIAL_FILINGS',
    'cost_per_side_percent':'0.10','sensitivity_cost_per_side_percent':'0.25',
    'min_average_daily_traded_value_usd':'50000000','liquidity_sessions':20,
    'purchase_pause_drawdown_percent':'10','equity_stress_decline_percent':'30',
    'maximum_account_stress_loss_percent':'25',
    'proposal_expiry':'NEXT_US_TRADING_SESSION_CLOSE_AFTER_RECHECK',
}
RESOLVED_GATES={'APPROVED_SOURCE_AGE_POLICY','APPROVED_COST_AND_LIQUIDITY_POLICY',
                'APPROVED_STRESS_AND_DRAWDOWN_POLICY','EXECUTION_WINDOW_AND_EXPIRY_POLICY'}
KEYS={'schema_version','account_id','version','previous_rules_id','starter_policy_id',
      'effective_at','approval','rules'}


def now():return datetime.now(timezone.utc)


def init_rules(db):
    db.execute('''CREATE TABLE IF NOT EXISTS paper_decision_policies(
      id TEXT PRIMARY KEY,account_id TEXT NOT NULL,version INTEGER NOT NULL,
      effective_at TEXT NOT NULL,payload TEXT NOT NULL,UNIQUE(account_id,version))''')


def _checked(row):
    if not row:return None
    identity,payload=row;obj=json.loads(payload)
    if digest(obj)!=identity:raise RuntimeError('Decision policy integrity failure')
    return {'id':identity,**obj}


def validate(config):
    if not isinstance(config,dict) or set(config)!=KEYS or config['schema_version']!='0.20':
        raise ValueError('Invalid decision policy contract')
    if type(config['version']) is not int or config['version']<1 or config['rules']!=RULES:
        raise ValueError('Unsupported decision rule set')
    iso(config['effective_at'])
    approval=config['approval']
    if (not isinstance(approval,dict) or set(approval)!={'authority','scope','basis'}
        or approval['authority'] not in ('USER','SYNTHETIC_TEST')
        or approval['scope']!='PAPER_TEST_RULES_ONLY'
        or not isinstance(approval['basis'],str) or not approval['basis'].strip()):
        raise ValueError('Explicit practice-rule approval required')


def active(db,account_id,starter_policy_id,asof):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_decision_policies'").fetchone():
        return {'status':'NOT_APPROVED'}
    record=_checked(db.execute('SELECT id,payload FROM paper_decision_policies WHERE account_id=? AND effective_at<=? ORDER BY version DESC LIMIT 1',(account_id,iso(asof).isoformat())).fetchone())
    if not record:return {'status':'NOT_APPROVED'}
    validate({k:v for k,v in record.items() if k!='id'})
    if record['account_id']!=account_id or iso(record['effective_at'])>iso(asof):
        raise RuntimeError('Decision policy index mismatch')
    return {'status':'ACTIVE' if record['starter_policy_id']==starter_policy_id else 'REAPPROVAL_REQUIRED',**record}


def install(db,config,recorded_at=None):
    validate(config)
    stamp=iso(recorded_at) if recorded_at else now()
    if iso(config['effective_at'])>stamp:raise ValueError('Future approval is not effective')
    from paper_account import status
    state=status(db,config['account_id'],stamp.isoformat())
    if state['status']!='STARTER_CONFIGURED' or state['policy']['id']!=config['starter_policy_id']:
        raise ValueError('Approval must bind the current starter policy')
    authority='USER' if state['mode']=='PAPER_SETUP' else 'SYNTHETIC_TEST'
    if config['approval']['authority']!=authority:raise ValueError('Approval authority mismatch')
    init_rules(db);db.commit();db.execute('BEGIN IMMEDIATE')
    identity=digest(config)
    with db:
        current=status(db,config['account_id'],stamp.isoformat())
        if current['policy']['id']!=config['starter_policy_id']:raise ValueError('Starter policy changed')
        old=_checked(db.execute('SELECT id,payload FROM paper_decision_policies WHERE account_id=? AND version=?',(config['account_id'],config['version'])).fetchone())
        if old:
            if old['id']!=identity:raise ValueError('Decision policy version conflict')
        else:
            prior=_checked(db.execute('SELECT id,payload FROM paper_decision_policies WHERE account_id=? ORDER BY version DESC LIMIT 1',(config['account_id'],)).fetchone())
            if config['version']!=(prior['version']+1 if prior else 1) or config['previous_rules_id']!=(prior['id'] if prior else None):
                raise ValueError('Decision policy lineage mismatch')
            if prior and iso(config['effective_at'])<iso(prior['effective_at']):raise ValueError('Approval cannot move backwards')
            db.execute('INSERT INTO paper_decision_policies VALUES(?,?,?,?,?)',(identity,config['account_id'],config['version'],iso(config['effective_at']).isoformat(),canonical(config)))
    result=active(db,config['account_id'],config['starter_policy_id'],stamp.isoformat())
    if result.get('id')!=identity:raise RuntimeError('Decision policy readback mismatch')
    return result


def model_cost(nav,weights,rate_percent):
    """Opening all-cash account; target weights are percentages of post-cost NAV."""
    exposure=sum(dec(v) for k,v in weights.items() if k!='CASH')/100
    factor=exposure*dec(rate_percent)/100
    return (dec(nav)*factor/(1+factor)).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)


def next_window(asof):
    stamp=iso(asof);zone=ZoneInfo('America/New_York');day=stamp.astimezone(zone).date()
    cal=xc.get_calendar('XNYS')
    for session in cal.sessions_in_range(str(day),str(day+timedelta(days=14))):
        opened=cal.session_open(session).to_pydatetime();closed=cal.session_close(session).to_pydatetime()
        if opened>stamp:
            return {'session':session.date().isoformat(),'recheck_at':opened.isoformat(),'expires_at':closed.isoformat()}
    raise ValueError('No next trading session in calendar')


def constraints(snapshot,weights,rules):
    if snapshot['positions'] or snapshot['pending_orders'] or snapshot['weights']!={'CASH':'100'}:
        raise ValueError('Only validated opening all-cash account supported')
    nav=dec(snapshot['nav']);fee=model_cost(nav,weights,rules['cost_per_side_percent'])
    sensitivity=model_cost(nav,weights,rules['sensitivity_cost_per_side_percent'])
    exposure=sum(dec(v) for k,v in weights.items() if k!='CASH')/100
    stress=exposure*dec(rules['equity_stress_decline_percent'])
    # The verified opening balance is both NAV and high-water mark. Later NAV
    # history requires a separate validated valuation implementation.
    drawdown=Decimal(0)
    return {'cost_usd':str(fee),'sensitivity_cost_usd':str(sensitivity),
            'stress_loss_percent':str(stress),'stress_pass':stress<=dec(rules['maximum_account_stress_loss_percent']),
            'drawdown_percent':str(drawdown),'drawdown_purchase_pause':drawdown>=dec(rules['purchase_pause_drawdown_percent']),
            'drawdown_basis':'VERIFIED_ALL_CASH_OPENING_ONLY'}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--db',required=True);parser.add_argument('--config',required=True)
    args=parser.parse_args()
    with closing(connect(args.db)) as db:
        print(canonical(install(db,json.loads(Path(args.config).read_text()))))

"""One-shot live source plumbing test, with no market values in its output.

Uses the actual SEC, price, comparison and practice-limit modules. The public
workflow uses an explicitly synthetic account. A private approved account may
be checked separately against the saved, value-free receipt. This is not an
investment recommendation, total-return certification or M2 acceptance.
"""
import copy
import hashlib
import json
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from engine import connect, digest, iso
from filing_verification import init_reviews, verify_filing
from paper_account import check_limits, install, status
from price_adapter import (collect as collect_prices, compare_run, identity,
                           init_prices, parse, provider_ready_sessions)
from sec_adapter import collect as collect_sec
from validation.paper_fixture import fixture_config
from validation.rules_fixture import fixture_rules
from decision_policy import install as install_rules
from source_decision import review as source_review,latest as latest_review
from price_verification import check_run as check_independent_prices

UNIVERSE=[dict(symbol='AAPL',mic='XNGS',currency='USD'),
          dict(symbol='XOM',mic='XNYS',currency='USD'),
          dict(symbol='SPY',mic='ARCX',currency='USD')]
ISSUERS=[dict(ticker='AAPL',cik='0000320193'),
         dict(ticker='XOM',cik='0002115436')]


def numeric_price_values_present(value):
    """No raw bars, calculated returns or provider response can leave this test."""
    forbidden={'open','high','low','close','volume','values','rs_pp','acceleration_pp'}
    if isinstance(value,dict):
        return bool(forbidden.intersection(value)) or any(numeric_price_values_present(x) for x in value.values())
    if isinstance(value,list):return any(numeric_price_values_present(x) for x in value)
    return False


def exercise_price_faults(db,run_id):
    record=db.execute("SELECT id,request,payload,fetched_at,sha256 FROM price_snapshots WHERE run_id=? ORDER BY rowid LIMIT 1",(run_id,)).fetchone()
    sid,request,payload,fetched,original_hash=record
    req,data=json.loads(request),json.loads(payload)
    item=dict(symbol=req['symbol'],mic=req['mic_code'],currency='USD')
    expected=provider_ready_sessions(item,req['start_date'],
             (date.fromisoformat(req['end_date'])-timedelta(days=1)).isoformat(),fetched)
    missing=copy.deepcopy(data)
    missing['values']=[x for x in missing['values'] if x['datetime']!=max(expected)]
    _,gaps=parse(missing,item,req['adjust'],expected,fetched)
    wrong=copy.deepcopy(data);wrong['meta']['currency']='CAD'
    wrong_rejected=False
    try:parse(wrong,item,req['adjust'],expected,fetched)
    except ValueError:wrong_rejected=True
    # Corruption is injected only into disposable memory, then restored.
    corrupted=False
    try:
        db.execute('UPDATE price_snapshots SET sha256=? WHERE id=?',('corrupted-for-test',sid))
        compare_run(db,run_id,'XNGS:AAPL','ARCX:SPY',5)
    except RuntimeError:corrupted=True
    finally:
        db.execute('UPDATE price_snapshots SET sha256=? WHERE id=?',(original_hash,sid))
        db.commit()
    return dict(missing_latest_session_detected=gaps==[max(expected)],
                wrong_currency_rejected=wrong_rejected,corrupt_snapshot_rejected=corrupted,
                scope='Disposable fault injection only; original source records restored')


def exercise_practice_limits(db,stamp):
    account=install(db,fixture_config(stamp),recorded_at=stamp)
    request=dict(account_id=account['account_id'],expected_policy_id=account['policy']['id'],
                 expected_snapshot_id=account['snapshot']['id'],asof=stamp,
                 deadline=(iso(stamp)+timedelta(days=1)).isoformat(),
                 target_weights={'XNGS:AAPL':'10','XNYS:XOM':'10','CASH':'80'},
                 instrument_metadata={'XNGS:AAPL':dict(sector='XLK',asset_type='COMMON_STOCK',listing_country='US'),
                                      'XNYS:XOM':dict(sector='XLE',asset_type='COMMON_STOCK',listing_country='US')},
                 estimated_cost_usd=None)
    first=check_limits(db,request,clock=stamp)
    second=check_limits(db,request,clock=stamp)
    invalid=copy.deepcopy(request)
    invalid['target_weights']={'XNGS:AAPL':'11','XNYS:XOM':'10','CASH':'79'}
    rejected=check_limits(db,invalid,clock=stamp)
    after=status(db,asof=stamp)
    return dict(mode='SYNTHETIC_ACCOUNT_WITH_SOURCE_SYMBOLS',
                costs_left_unapproved=first['violations']==['MISSING_COST_ESTIMATE'],
                position_cap_enforced='POSITION_CAP_BREACH' in rejected['violations'],
                repeat_idempotent=first['id']==second['id'],
                opening_account_unchanged=account['snapshot']==after['snapshot'],
                no_decision_eligibility=not first['decision_eligible'] and not rejected['decision_eligible'],
                source_thesis_or_sector_qualification=False,
                missing_gates=first['missing_gates'])


def run():
    stamp=datetime.now(timezone.utc).isoformat()
    end=iso(stamp).date();start=end-timedelta(days=120)
    report=dict(schema_version='0.22',status='FAILED',started_at=stamp,
                scope='Actual source adapters and limit plumbing; no investment decision',
                mode='SOURCE_NON_DISPLAY_TEST',decision_eligible=False,execution_authorized=False,
                raw_prices_retained=False,raw_prices_displayed=False,
                adjustment_semantics_verified=False,qualified_recommendation_generated=False,
                code_sha256={name:hashlib.sha256(Path(name).read_bytes()).hexdigest()
                    for name in ('price_adapter.py','sec_adapter.py','filing_verification.py','paper_account.py','decision_policy.py','source_decision.py','engine.py','price_verification.py','validation/independent_price_references.json')})
    with closing(connect(':memory:')) as db:
        init_prices(db);init_reviews(db)
        first=collect_prices(db,UNIVERSE,start.isoformat(),end.isoformat(),transient=True)
        report['price_first']=first
        comparisons=[]
        if first['status']=='COMPLETE':
            for instrument in ('XNGS:AAPL','XNYS:XOM'):
                for window in (5,20,60):
                    result=compare_run(db,first['id'],instrument,'ARCX:SPY',window)
                    comparisons.append(dict(instrument=instrument,benchmark='ARCX:SPY',window=window,
                                            computed=result['status']=='RESEARCH_ONLY' and result['rs_pp'] is not None,
                                            decision_eligible=result['decision_eligible']))
            report['price_fault_checks']=exercise_price_faults(db,first['id'])
        report['comparison_computation_checks']=comparisons
        report['latest_required_sessions']={identity(i):max(provider_ready_sessions(i,start.isoformat(),end.isoformat(),stamp)) for i in UNIVERSE}
        second=collect_prices(db,UNIVERSE,start.isoformat(),end.isoformat(),transient=True)
        report['price_repeat']=second
        report['price_repeat_idempotent']=second['status']=='COMPLETE' and all(r['new_bars']==0 and r['revisions']==0 for r in second['results'])
        references=json.loads(Path('validation/independent_price_references.json').read_text())
        report['independent_price_comparison']=check_independent_prices(db,first['id'],references,datetime.now(timezone.utc).isoformat())
        check_independent_prices(db,second['id'],references,datetime.now(timezone.utc).isoformat())
        discovery=collect_sec(db,ISSUERS,start.isoformat())
        report['sec_discovery']=dict(status=discovery['status'],run_id=discovery['id'],
            results=[{k:r[k] for k in ('ticker','cik','filings','facts','filings_status','facts_status')} for r in discovery['results']])
        originals=[]
        for issuer in ISSUERS:
            item=dict(ticker=issuer['ticker'],cik=issuer['cik'],status='FAILED')
            try:
                filings=[json.loads(r[0]) for r in db.execute("SELECT payload FROM sec_filings WHERE mode='SOURCE' AND cik=?",(issuer['cik'],))]
                reports=[r for r in filings if r['form'] in ('10-K','10-Q')]
                filing=max(reports,key=lambda r:(r['report_period'],r['filed'],r['accession']))
                verified=verify_filing(db,issuer['cik'],filing['accession'])
                repeat=verify_filing(db,issuer['cik'],filing['accession'])
                saved=db.execute('SELECT payload,sha256 FROM sec_document_reviews WHERE id=?',(verified['id'],)).fetchone()
                item.update(status=verified['status'],accession=filing['accession'],form=filing['form'],
                    report_period=filing['report_period'],filed=filing['filed'],original_url=filing['original_url'],
                    document_sha256=verified['document_sha256'],review_id=verified['id'],
                    selected_original_facts=len(verified['facts']),matched=len(verified['reconciliation']['matched']),
                    missing=len(verified['reconciliation']['missing']),conflicting=len(verified['reconciliation']['conflicting']),
                    parse_issue_count=len(verified['issues']),
                    subsequent_discovered_filings=sum(r['filed']>filing['filed'] for r in filings),
                    subsequent_filings_materiality_reviewed=False,
                    repeat_idempotent=verified['id']==repeat['id'],readback_verified=digest(json.loads(saved[0]))==saved[1])
            except Exception as exc:item['error_type']=type(exc).__name__
            originals.append(item)
        report['originals']=originals
        report['practice_limit_checks']=exercise_practice_limits(db,datetime.now(timezone.utc).isoformat())
        approved_at=datetime.now(timezone.utc).isoformat()
        account=status(db,asof=approved_at)
        rules=install_rules(db,fixture_rules(account['policy']['id'],approved_at),approved_at)
        request=dict(account_id=account['account_id'],expected_policy_id=account['policy']['id'],
                     expected_snapshot_id=account['snapshot']['id'],expected_rules_id=rules['id'],
                     price_run_id=first['id'],issuers={'XNGS:AAPL':'0000320193','XNYS:XOM':'0002115436'},
                     target_weights={'XNGS:AAPL':'10','XNYS:XOM':'10','CASH':'80'},
                     instrument_metadata={'XNGS:AAPL':dict(sector='XLK',asset_type='COMMON_STOCK',listing_country='US'),
                                          'XNYS:XOM':dict(sector='XLE',asset_type='COMMON_STOCK',listing_country='US')},
                     asof=datetime.now(timezone.utc).isoformat())
        review=source_review(db,request)
        repeated=source_review(db,{**request,'price_run_id':second['id']})
        future=(iso(request['asof'])+timedelta(days=4)).isoformat()
        stale_rejected=False
        try:source_review(db,{**request,'asof':future},clock=future)
        except ValueError:stale_rejected=True
        expires=latest_review(db,asof=review['window']['expires_at'])
        saved=db.execute('SELECT payload FROM paper_source_reviews WHERE id=?',(review['id'],)).fetchone()[0]
        report['approved_rules_source_review']=dict(record=review,
            repeat_did_not_extend_deadline=review==repeated,stale_inputs_rejected=stale_rejected,
            expiry_rejects_proposal=expires['status']=='EXPIRED' and expires['current_outcome']=='REJECT',
            receipt_readback=digest(json.loads(saved))==review['id'],
            original_account_unchanged=status(db)['snapshot']==account['snapshot'])
        report['database_integrity']=db.execute('PRAGMA integrity_check').fetchone()[0]
        report['foreign_key_errors']=len(db.execute('PRAGMA foreign_key_check').fetchall())
        report['saved_decision_count']=db.execute('SELECT count(*) FROM decisions').fetchone()[0]
        report['source_bars_remain_ineligible']=all(json.loads(r[0])['decision_eligible'] is False for r in db.execute("SELECT payload FROM price_bars WHERE mode='SOURCE'"))
        report['persistent_database_files']=any(r[2] for r in db.execute('PRAGMA database_list'))
    # The database and all provider values are gone before serializing output.
    checks=report.get('price_fault_checks',{})
    practice=report['practice_limit_checks']
    passed=(first['status']=='COMPLETE' and report['price_repeat_idempotent']
            and len(comparisons)==6 and all(r['computed'] and not r['decision_eligible'] for r in comparisons)
            and all(checks.get(k) for k in ('missing_latest_session_detected','wrong_currency_rejected','corrupt_snapshot_rejected'))
            and discovery['status']=='COMPLETE' and len(originals)==2
            and all(r['status']=='COMPLETE' and r['matched']>0 and r['missing']==r['conflicting']==r['parse_issue_count']==0
                    and r['readback_verified'] and r['repeat_idempotent'] for r in originals)
            and all(practice[k] for k in ('costs_left_unapproved','position_cap_enforced','repeat_idempotent','opening_account_unchanged','no_decision_eligibility'))
            and report['database_integrity']=='ok' and report['foreign_key_errors']==report['saved_decision_count']==0
            and report['source_bars_remain_ineligible'] and not report['persistent_database_files'])
    source_checks=report['approved_rules_source_review']
    passed=passed and all(source_checks[k] for k in ('repeat_did_not_extend_deadline','stale_inputs_rejected','expiry_rejects_proposal','receipt_readback','original_account_unchanged'))
    independent=report['independent_price_comparison']
    price_and_liquidity_pass=(independent['closing_price_status']=='VERIFIED'
        and all(r['liquidity']['status']=='PASS' for r in independent['instruments']
                if r['instrument'] in ('XNGS:AAPL','XNYS:XOM')))
    expected_outcome='CONDITIONAL' if price_and_liquidity_pass else 'REJECT'
    passed=passed and source_checks['record']['outcome']==expected_outcome and not source_checks['record']['decision_eligible']
    report['operational_checks']='PASS' if passed else 'FAIL'
    passed=passed and price_and_liquidity_pass
    report['volume_signal_eligible']=False
    report['full_volume_reconciliation']=independent['status']=='EXACT_MATCH'
    report['price_and_liquidity_acceptance']='PASS' if price_and_liquidity_pass else 'FAIL'
    report['status']='PASS' if passed else 'PARTIAL'
    report['completed_at']=datetime.now(timezone.utc).isoformat()
    if numeric_price_values_present(report):raise RuntimeError('Refusing to export market values')
    return report


def main():
    try:report=run()
    except Exception as exc:
        report=dict(status='FAILED',error_type=type(exc).__name__,decision_eligible=False,
                    execution_authorized=False,raw_prices_retained=False,raw_prices_displayed=False)
    Path('paper_sources_validation_receipt.json').write_text(json.dumps(report,indent=2)+'\n')
    print('PAPER_SOURCE_TEST '+json.dumps(report,separators=(',',':')),flush=True)
    return 0 if report['status']=='PASS' else 1


if __name__=='__main__':raise SystemExit(main())

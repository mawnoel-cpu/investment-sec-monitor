"""Source-backed company financial snapshots; not investment recommendations.

Reuses the SEC-original reconciliation, TTM valuation, balance-sheet and
cash-flow diagnostics. A company failure is isolated and never fabricated.
"""
import json
from copy import deepcopy
from datetime import date,timedelta
from engine import digest
from practice_store import get,put
from valuation import trailing_valuation
from risk_analytics import financial_stress
from financial_diagnostics import diagnose
from validation.build_private_publication import restore

ISSUERS={'AAPL':'0000320193','MSFT':'0000789019','XOM':'0002115436','CVX':'0000093410'}
# Primary SEC evidence for XOM's July 2026 redomiciliation. This is a
# lineage reference, NOT authorization to mix unreconciled financial facts.
XOM_LINEAGE={'predecessor_cik':'0000034088','successor_cik':'0002115436',
    'effective_date':'2026-07-01',
    'sec_original':'https://www.sec.gov/Archives/edgar/data/2115436/000211543626000020/xom-20260930.htm'}
MICS={'AAPL':'XNGS','MSFT':'XNGS','XOM':'XNYS','CVX':'XNYS'}

def analyse(db,packet):
    asof=packet['asof'];run_id=packet['price_run']['id']
    output={}
    for ticker,cik in ISSUERS.items():
        instrument=MICS[ticker]+':'+ticker
        try:
            filings=[json.loads(row[0]) for row in db.execute(
                "SELECT payload FROM sec_filings WHERE mode='SOURCE' AND cik=?",(cik,))]
            annuals=[f for f in filings if f['form']=='10-K' and f['filed']<=asof[:10]]
            quarters=[f for f in filings if f['form']=='10-Q' and f['filed']<=asof[:10]]
            annual_cik=cik
            if ticker=='XOM' and not annuals:
                predecessor=[json.loads(row[0]) for row in db.execute(
                    "SELECT payload FROM sec_filings WHERE mode='SOURCE' AND cik=?",(XOM_LINEAGE['predecessor_cik'],))]
                annuals=[f for f in predecessor if f['form']=='10-K' and f['filed']<=asof[:10] and f['report_period']<'2026-07-01']
                if annuals:annual_cik=XOM_LINEAGE['predecessor_cik']
            if not annuals or not quarters:
                missing=','.join(x for x,found in (('10-K',annuals),('10-Q',quarters)) if not found)
                raise ValueError('Missing verified '+missing+' for SEC CIK '+cik+'; do not combine predecessor and successor filings without independently verified lineage and comparable accounting periods')
            annual=max(annuals,key=lambda f:(f['report_period'],f['filed']))
            quarter=max(quarters,key=lambda f:(f['report_period'],f['filed']))
            latest=max((annual,quarter),key=lambda f:(f['report_period'],f['filed']))
            try:
                valuation=trailing_valuation(db,cik,annual['accession'],latest['accession'],run_id,instrument,asof,annual_cik=annual_cik)
            except ValueError as exc:
                raise ValueError('Annual '+annual['accession']+' / latest '+latest['accession']+': '+str(exc)) from exc
            stress=financial_stress(db,cik,latest['accession'],asof,mode='SOURCE')
            start=valuation['latest_ytd_start'] or valuation['period_start']
            diagnostics=diagnose(db,cik,latest['accession'],asof,start,mode='SOURCE')
            metrics=valuation['metrics']
            output[instrument]={'status':'ASSESSED','annual_accession':annual['accession'],'annual_cik':annual_cik,
                'latest_accession':latest['accession'],'period_end':valuation['period_end'],
                'price_session':valuation['price_session'],'valuation':metrics,
                'cash_flow':diagnostics['metrics'],'balance_sheet':{
                  'liabilities_to_assets':stress['liabilities_to_assets'],
                  'negative_equity':stress['negative_equity']},
                'missing_metrics':diagnostics['missing_metrics'],
                'verified_original_review_ids':valuation['review_ids'],
                'limitations':[valuation['note'],diagnostics['note'],stress['note']]}
        except (ValueError,KeyError,TypeError,ArithmeticError,IndexError) as exc:
            output[instrument]={'status':'BLOCKED','reason':str(exc)}
            if ticker=='XOM':
                output[instrument]['required_reconciliation']={**XOM_LINEAGE,
                    'status':'PENDING_VERIFIED_PREDECESSOR_ANNUAL_AND_COMPARATIVE_YTD',
                    'policy':'No mixed-CIK TTM valuation until each original and comparable period is verified'}
    return {'schema_version':1,'mode':'SOURCE_FINANCIAL_ANALYSIS',
        'source_packet_id':digest(packet),'source_asof':asof,
        'companies':output,'status':'COMPLETE' if all(v['status']=='ASSESSED' for v in output.values()) else 'PARTIAL',
        'decision_eligible':False,'execution_authorized':False,
        'scope':'Verified reported-period financial metrics; no guidance, forecast, fair-value or trade inference'}

def run():
    packet=get('source_packet','m2-current')
    repair=get('research','m2-original-repair')
    if not packet or not repair:raise RuntimeError('Source packet or original reconciliation unavailable')
    # Restore may replace repaired document entries in its in-memory packet.
    # Preserve the authoritative stored packet for lineage hashing.
    db=restore(deepcopy(packet),repair)
    report=analyse(db,packet)
    put('research','m2-financial-analysis',report)
    if get('research','m2-financial-analysis')!=report:
        raise RuntimeError('Financial analysis readback mismatch')
    print('M2_FINANCIAL_ANALYSIS',{'status':report['status'],
       'assessed':sum(v['status']=='ASSESSED' for v in report['companies'].values()),
       'blocked':sum(v['status']=='BLOCKED' for v in report['companies'].values()),
       'private_readback':True,'decision_eligible':False})

if __name__=='__main__':run()

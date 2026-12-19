"""Fixture-only trailing annual valuation proxies. No fair-value or trade score."""
from datetime import date,timedelta
import json
from engine import iso,digest
from risk_analytics import number
from price_adapter import identity,parse,provider_ready_sessions

def annual_valuation(db,cik,accession,run_id,instrument,asof,start,*,mode='FIXTURE'):
    if mode not in ('FIXTURE','SOURCE'):raise ValueError('Invalid data mode')
    if mode=='SOURCE':
        from filing_verification import verified_facts
        verified_facts(db,cik,accession,asof)
    cutoff=iso(asof)
    f=db.execute("SELECT ticker,payload,first_seen FROM sec_filings WHERE mode=? AND cik=? AND accession=?",(mode,cik,accession)).fetchone()
    if not f or iso(f[2])>cutoff:raise ValueError('filing unavailable')
    filing=json.loads(f[1]); end=date.fromisoformat(filing['report_period']); begin=date.fromisoformat(start)
    if filing.get('form')!='10-K' or not 350<=(end-begin).days+1<=380 or not 0<=(cutoff.date()-end).days<=460:raise ValueError('recent full-year 10-K required')
    if instrument.split(':')[-1]!=f[0]:raise ValueError('ticker mismatch')
    run=db.execute('SELECT mode,status,payload FROM price_runs WHERE id=?',(run_id,)).fetchone()
    if not run or tuple(run[:2])!=(mode,'COMPLETE'):raise ValueError('complete matching-mode price run required')
    receipt=json.loads(run[2]); completed=iso(receipt['completed_at'])
    if completed>cutoff or receipt.get('mode')!=mode or receipt.get('status')!='COMPLETE' or receipt.get('range_contract')!='END_EXCLUSIVE_V1':raise ValueError('invalid price receipt')
    matches=[]
    for sid,snapshot_mode,q,p,stamp,h in db.execute('SELECT id,mode,request,payload,fetched_at,sha256 FROM price_snapshots WHERE run_id=?',(run_id,)):
        req=json.loads(q); item={'symbol':req['symbol'],'mic':req['mic_code'],'currency':'USD'}
        if identity(item)!=instrument or req['adjust']!='none':continue
        data=json.loads(p)
        if snapshot_mode!=mode or sid not in receipt['snapshots'] or iso(stamp)>completed or digest(data)!=h:raise ValueError('invalid raw snapshot')
        expected=provider_ready_sessions(item,req['start_date'],(date.fromisoformat(req['end_date'])-timedelta(days=1)).isoformat(),stamp)
        bars,missing=parse(data,item,'none',expected,stamp)
        if missing:raise ValueError('missing price sessions')
        last=max(bars); latest=max(provider_ready_sessions(item,(cutoff.date()-timedelta(days=15)).isoformat(),cutoff.date().isoformat(),asof))
        if last!=latest or date.fromisoformat(last)<end:raise ValueError('stale or pre-period price')
        matches.append((last,number(bars[last]['close']),sid))
    if len(matches)!=1:raise ValueError('one raw price snapshot required')
    last,price,sid=matches[0]; tags={}
    units={'EarningsPerShareDiluted':'USD/shares','WeightedAverageNumberOfDilutedSharesOutstanding':'shares','NetCashProvidedByUsedInOperatingActivities':'USD','PaymentsToAcquirePropertyPlantAndEquipment':'USD','PaymentsToAcquireProductiveAssets':'USD'}
    for p,seen in db.execute("SELECT payload,first_seen FROM sec_facts WHERE mode=? AND cik=? AND accession=?",(mode,cik,accession)):
        r=json.loads(p); k='PaymentsToAcquirePropertyPlantAndEquipment' if r['tag']=='PaymentsToAcquireProductiveAssets' else r['tag']
        if iso(seen)>cutoff:raise ValueError('future fact')
        if k not in units or r['unit']!=units[k] or r['taxonomy']!='us-gaap' or r['start']!=start or r['end']!=str(end):continue
        v=number(r['value'])
        if k in tags and tags[k]!=v:raise ValueError('conflicting annual fact')
        tags[k]=v
    eps=tags.get('EarningsPerShareDiluted');shares=tags.get('WeightedAverageNumberOfDilutedSharesOutstanding')
    ocf=tags.get('NetCashProvidedByUsedInOperatingActivities');capex=tags.get('PaymentsToAcquirePropertyPlantAndEquipment')
    fcf=ocf-capex if ocf is not None and capex is not None and capex>=0 else None
    metrics={'annual_pe_proxy':price/eps if eps is not None and eps>0 else None,'annual_earnings_yield_percent':eps/price*100 if eps is not None else None,'annual_fcf_yield_proxy_percent':fcf/(price*shares)*100 if fcf is not None and shares is not None and shares>0 else None}
    return {'mode':mode,'decision_eligible':False,'cik':cik,'accession':accession,'run_id':run_id,'snapshot_id':sid,'period_start':start,'period_end':str(end),'price_session':last,'raw_close':str(price),'metrics':{k:str(v) if v is not None else None for k,v in metrics.items()},'missing_metrics':[k for k,v in metrics.items() if v is None],'historical_comparison':'UNASSESSED','sector_comparison':'UNASSESSED','note':'Annual reported-period proxies, not TTM. Weighted diluted shares are not current outstanding shares. Split reconciliation unverified; no fair-value or trading inference.'}


def trailing_valuation(db,cik,annual_accession,latest_accession,run_id,instrument,asof,*,annual_cik=None):
    """Current SOURCE TTM proxies from original reconciled annual/YTD facts.

    Annual + current YTD - comparable prior YTD. EPS is an additive reported-EPS
    proxy; FCF market value uses latest diluted weighted shares, not shares at
    today's close. Neither measure is a forecast or a fair-value conclusion.
    """
    from filing_verification import verified_facts
    annual_cik=annual_cik or cik
    if annual_cik!=cik and not (annual_cik=='0000034088' and cik=='0002115436' and instrument=='XNYS:XOM'):
        raise ValueError('Unapproved cross-registrant financial combination')
    annual,af,aid=verified_facts(db,annual_cik,annual_accession,asof)
    latest,lf,lid=verified_facts(db,cik,latest_accession,asof)
    if annual_cik!=cik and not (annual['report_period']<'2026-07-01' and latest['report_period']>='2026-07-01'):
        raise ValueError('XOM predecessor/successor accounting-period boundary mismatch')
    if annual['form']!='10-K':raise ValueError('Annual 10-K required')
    ae=annual['report_period'];le=latest['report_period']
    if not 0<=(iso(asof).date()-date.fromisoformat(le)).days<=140:raise ValueError('Latest financial period stale')
    starts={r['start'] for r in af if r['tag']=='NetCashProvidedByUsedInOperatingActivities' and r['end']==ae and r['start'] and 350<=(date.fromisoformat(ae)-date.fromisoformat(r['start'])).days+1<=380}
    if len(starts)!=1:raise ValueError('One full annual cash-flow period required')
    start=starts.pop()
    result=annual_valuation(db,annual_cik,annual_accession,run_id,instrument,asof,start,mode='SOURCE')
    units={'EarningsPerShareDiluted':'USD/shares','WeightedAverageNumberOfDilutedSharesOutstanding':'shares',
           'NetCashProvidedByUsedInOperatingActivities':'USD','PaymentsToAcquirePropertyPlantAndEquipment':'USD','PaymentsToAcquireProductiveAssets':'USD',
           'RevenueFromContractWithCustomerExcludingAssessedTax':'USD','Revenues':'USD','SalesRevenueNet':'USD',
           'NetIncomeLoss':'USD','OperatingIncomeLoss':'USD'}
    def values(facts,begin,end):
        out={}
        for r in facts:
            k='PaymentsToAcquirePropertyPlantAndEquipment' if r['tag']=='PaymentsToAcquireProductiveAssets' else r['tag']
            if k not in units or r['unit']!=units[k] or r['start']!=begin or r['end']!=end:continue
            v=number(r['value'])
            if k in out and out[k]!=v:raise ValueError('Conflicting matched-period fact')
            out[k]=v
        return out
    totals=values(af,start,ae);current=totals;prior={};quarter_start=None
    if le>ae:
        if latest['form']!='10-Q':raise ValueError('Current quarter required after annual')
        quarter_start=str(date.fromisoformat(ae)+timedelta(days=1))
        current=values(lf,quarter_start,le)
        duration=(date.fromisoformat(le)-date.fromisoformat(quarter_start)).days+1
        prior_periods={(r['start'],r['end']) for r in lf if r['tag']=='NetCashProvidedByUsedInOperatingActivities' and r['start'] and 350<=(date.fromisoformat(le)-date.fromisoformat(r['end'])).days<=380 and abs((date.fromisoformat(r['end'])-date.fromisoformat(r['start'])).days+1-duration)<=7}
        if len(prior_periods)!=1:raise ValueError('Comparable prior YTD required')
        ps,pe=prior_periods.pop();prior=values(lf,ps,pe)
        for k in list(totals):
            if k=='WeightedAverageNumberOfDilutedSharesOutstanding':continue
            totals[k]=totals[k]+current[k]-prior[k] if k in current and k in prior else None
    eps=totals.get('EarningsPerShareDiluted');ocf=totals.get('NetCashProvidedByUsedInOperatingActivities');capex=totals.get('PaymentsToAcquirePropertyPlantAndEquipment')
    shares=current.get('WeightedAverageNumberOfDilutedSharesOutstanding');price=number(result['raw_close'])
    missing=[name for name,value in [('diluted_eps',eps),('operating_cash_flow',ocf),('capital_expenditure',capex),('diluted_shares',shares)] if value is None]
    if missing:raise ValueError('Missing verified TTM inputs: '+', '.join(missing))
    if shares<=0 or capex<0:raise ValueError('Invalid shares or capital expenditure')
    fcf=ocf-capex
    result.update(latest_accession=latest_accession,period_end=le,annual_period_end=ae,latest_ytd_start=quarter_start,
                  review_ids=sorted({aid,lid}),ttm_values={k:str(v) if v is not None else None for k,v in totals.items()},
                  current_values={k:str(v) for k,v in current.items()},prior_ytd_values={k:str(v) for k,v in prior.items()},
                  metrics={'ttm_pe_proxy':str(price/eps) if eps>0 else None,'ttm_earnings_yield_percent':str(eps/price*100),
                           'ttm_fcf_yield_proxy_percent':str(fcf/(price*shares)*100)},missing_metrics=[],
                  note='TTM reported EPS proxy; annual plus current YTD less prior YTD. FCF excludes acquisitions/finance leases. Latest diluted weighted shares approximate market value. No forecast or fair-value claim.')
    return result

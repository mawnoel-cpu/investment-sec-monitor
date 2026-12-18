"""Source-backed readiness review under stored paper rules.

Computes fresh EOD/liquidity and rule checks from actual source records. It cannot
approve an investment while comparative thesis and adjustment verification are
unfinished. Receipts contain provenance and checks, never licensed price values.
"""
import json
from datetime import datetime, timedelta, timezone, date
from engine import canonical, digest, iso, dec
from paper_account import status, check_limits, ConflictError, checked
from decision_policy import next_window
from price_adapter import identity, parse, provider_ready_sessions, compare_run
from price_verification import latest_check

def qualify(db,packet,memo,actions,asof):
    """Bind a reviewed company comparison to current originals and prices."""
    from filing_verification import verified_facts
    from return_verification import verify_returns
    from opportunity import assess_source
    import hashlib
    if digest({k:v for k,v in memo.items() if k!='id'})!=memo.get('id') or memo.get('mode')!='SOURCE_ANALYST_REVIEW':
        raise ValueError('Analyst review integrity or mode')
    if iso(memo['reviewed_at'])>iso(asof):raise ValueError('Future analyst review')
    run=packet['sec_run'];cutoff=iso(asof)
    if run['status']!='COMPLETE' or iso(run['completed_at'])>cutoff or iso(run['completed_at']).date()!=cutoff.date():
        raise ValueError('Current complete SEC collection required')
    live=db.execute("SELECT payload FROM sec_runs WHERE mode='SOURCE' ORDER BY rowid DESC LIMIT 1").fetchone()
    if not live or json.loads(live[0])!=run:raise ValueError('SEC packet superseded')
    documents={d['accession']:d for d in packet['documents']};candidates=[];qualified=[]
    for instrument,company in memo['companies'].items():
        cik=company['cik'];filings=[]
        if not any(r['cik']==cik and r['filings_status']==r['facts_status']=='COMPLETE' for r in run['results']):
            raise ValueError('Incomplete issuer collection')
        for payload,seen in db.execute("SELECT payload,first_seen FROM sec_filings WHERE mode='SOURCE' AND cik=?",(cik,)):
            f=json.loads(payload)
            if iso(seen)>cutoff or date.fromisoformat(f['filed'])>cutoff.date() or f.get('accepted_at') and iso(f['accepted_at'])>cutoff:
                raise ValueError('Future source filing')
            if f['ticker']!=instrument.split(':')[-1]:raise ValueError('Issuer mapping mismatch')
            filings.append(f)
        reports=[f for f in filings if f['form'] in ('10-K','10-Q','10-K/A','10-Q/A')]
        annual=max((f for f in reports if f['form'].startswith('10-K')),key=lambda f:(f['report_period'],f['filed']))
        quarter=max((f for f in reports if f['form'].startswith('10-Q')),key=lambda f:(f['report_period'],f['filed']))
        latest=max(reports,key=lambda f:(f['report_period'],f['filed']))
        ids={annual['accession'],quarter['accession']}|{f['accession'] for f in filings if f['filed']>=latest['filed']}
        if set(company['reviewed_documents'])!=ids:raise ValueError('Annual, quarterly or subsequent filing review missing')
        review_ids=[];matched=0
        for f in (annual,quarter):
            _,facts,rid=verified_facts(db,cik,f['accession'],asof);review_ids.append(rid);matched+=len(facts)
            original=json.loads(db.execute('SELECT payload FROM sec_document_reviews WHERE id=?',(rid,)).fetchone()[0])
            if documents.get(f['accession'],{}).get('document_sha256')!=original['document_sha256']:
                raise ValueError('Company text does not match reconciled original')
        for acc in ids:
            d=documents.get(acc)
            if not d or d['cik']!=cik or d['document_sha256']!=company['reviewed_documents'][acc] or hashlib.sha256(d['text'].encode()).hexdigest()!=d['text_sha256']:
                raise ValueError('Reviewed document integrity')
        if company['instrument_metadata']!={'sector':company['sector'],'asset_type':'COMMON_STOCK','listing_country':'US'} or not company['mapping_sources']:
            raise ValueError('Verified instrument mapping required')
        for field in ('thesis','counterargument','filing_summary','catalyst','invalidation'):
            if not company.get(field):raise ValueError('Incomplete company assessment: '+field)
        candidates.append(dict(instrument=instrument,cik=cik,sector=company['sector'],annual_accession=annual['accession'],latest_accession=latest['accession']))
        qualified.append(dict(instrument=instrument,annual_accession=annual['accession'],quarter_accession=quarter['accession'],latest_accession=latest['accession'],
                              original_review_ids=sorted(set(review_ids)),selected_facts=matched,reviewed_documents=company['reviewed_documents']))
    if len(candidates)<2:raise ValueError('At least two source alternatives required')
    returns=verify_returns(db,packet['price_run']['id'],actions,asof)
    checks=latest_check(db,packet['price_run']['id'],asof);rows={r['instrument']:r for r in checks['instruments']}
    for c in candidates:
        if rows.get(c['instrument'],{}).get('liquidity',{}).get('status')!='PASS':raise ValueError('Liquidity floor not met across sources')
    assessment=assess_source(db,candidates,packet['price_run']['id'],asof,returns)
    if len(assessment['ranked'])<2:raise ValueError('Source comparison incomplete')
    return dict(assessment=assessment,returns=returns,issuer_reviews=qualified,price_check=checks,
                analyst_review_id=memo['id'],source_run_id=run['id'],price_run_id=packet['price_run']['id'])


def init_reviews(db):
    db.execute('''CREATE TABLE IF NOT EXISTS paper_source_reviews(
      id TEXT PRIMARY KEY,account_id TEXT NOT NULL,material_key TEXT NOT NULL UNIQUE,
      expires_at TEXT NOT NULL,payload TEXT NOT NULL)''')
    db.commit()


def price_evidence(db,run_id,instruments,asof,rules):
    row=db.execute('SELECT mode,status,payload FROM price_runs WHERE id=?',(run_id,)).fetchone()
    if not row or tuple(row[:2])!=('SOURCE','COMPLETE'):raise ValueError('COMPLETE_SOURCE_PRICE_RUN_REQUIRED')
    run=json.loads(row[2]);cutoff=iso(asof)
    if run['mode']!='SOURCE' or run['status']!='COMPLETE' or iso(run['completed_at'])>cutoff or run.get('range_contract')!='END_EXCLUSIVE_V1':
        raise ValueError('SOURCE_PRICE_CUTOFF_OR_CONTRACT')
    if run['id']!=run_id or run['errors'] or not run['results'] or any(
        r['status']!='COMPLETE' or r['missing'] or r['revisions'] or r['bars']!=r['expected_sessions']
        for r in run['results']):raise ValueError('SOURCE_PRICE_RESULT_INCOMPLETE')
    needed=set(instruments)|{'ARCX:SPY'};series={};lineage=[]
    for sid,mode,request,payload,stamp,h in db.execute('SELECT id,mode,request,payload,fetched_at,sha256 FROM price_snapshots WHERE run_id=?',(run_id,)):
        req=json.loads(request);item=dict(symbol=req['symbol'],mic=req['mic_code'],currency='USD')
        ident=identity(item)
        if ident not in needed:continue
        data=json.loads(payload)
        if mode!='SOURCE' or sid not in run['snapshots'] or iso(stamp)>iso(run['completed_at']) or digest(data)!=h:
            raise ValueError('SOURCE_PRICE_INTEGRITY')
        expected=provider_ready_sessions(item,req['start_date'],str(date.fromisoformat(req['end_date'])-timedelta(days=1)),stamp)
        bars,missing=parse(data,item,req['adjust'],expected,stamp)
        latest=max(provider_ready_sessions(item,str(cutoff.date()-timedelta(days=15)),str(cutoff.date()),asof))
        if missing or max(bars)!=latest:raise ValueError('MISSING_OR_STALE_SOURCE_PRICE')
        key=(ident,req['adjust'])
        if key in series:raise ValueError('DUPLICATE_SOURCE_PRICE_SERIES')
        series[key]=bars;lineage.append([ident,req['adjust'],h])
    if set(series)!={(i,b) for i in needed for b in ('none','all')}:raise ValueError('INCOMPLETE_SOURCE_PRICE_SCOPE')
    results=[];n=rules['liquidity_sessions']
    for ident in instruments:
        bars=series[(ident,'none')];days=sorted(bars)[-n:]
        liquid=None
        if len(days)==n and all(bars[d]['volume'] is not None for d in days):
            average=sum(dec(bars[d]['close'])*dec(bars[d]['volume']) for d in days)/n
            liquid=average>=dec(rules['min_average_daily_traded_value_usd'])
        comparison=[compare_run(db,run_id,ident,'ARCX:SPY',w) for w in (5,20,60)]
        results.append(dict(instrument=ident,latest_session=max(bars),liquidity_sessions=len(days),
                            liquidity_pass=liquid,comparison_windows_computed=all(r['status']=='RESEARCH_ONLY' for r in comparison),
                            total_return_verified=False))
    return dict(status='COMPLETE',instruments=results,lineage=sorted(lineage),
                adjustment_validation='UNVERIFIED',price_run_id=run_id,
                independent_comparison=latest_check(db,run_id,asof))


def issuer_evidence(db,issuers,asof):
    cutoff=iso(asof);out=[]
    source=db.execute("SELECT payload FROM sec_runs WHERE mode='SOURCE' ORDER BY rowid DESC LIMIT 1").fetchone()
    if not source:raise ValueError('CURRENT_SEC_COLLECTION_REQUIRED')
    run=json.loads(source[0])
    if run['status']!='COMPLETE' or iso(run['completed_at'])>cutoff or iso(run['completed_at']).date()!=cutoff.date():
        raise ValueError('STALE_OR_INCOMPLETE_SEC_COLLECTION')
    if not set(issuers.values())<={r['cik'] for r in run['results'] if r['filings_status']==r['facts_status']=='COMPLETE'}:
        raise ValueError('SEC_COLLECTION_SCOPE_MISMATCH')
    for instrument,cik in issuers.items():
        filings=[]
        for payload,seen in db.execute("SELECT payload,first_seen FROM sec_filings WHERE mode='SOURCE' AND cik=?",(cik,)):
            record=json.loads(payload)
            if iso(seen)>cutoff:continue
            if record['ticker']!=instrument.split(':')[-1] or record['cik']!=cik:raise ValueError('ISSUER_IDENTITY_MISMATCH')
            if date.fromisoformat(record['filed'])>cutoff.date() or record.get('accepted_at') and iso(record['accepted_at'])>cutoff:
                raise ValueError('FUTURE_ISSUER_FILING')
            filings.append(record)
        reports=[f for f in filings if f['form'] in ('10-K','10-Q')]
        if not reports:raise ValueError('CURRENT_ISSUER_REPORT_MISSING')
        filing=max(reports,key=lambda x:(x['report_period'],x['filed'],x['accession']))
        reviews=[]
        for rid,payload,h in db.execute("SELECT id,payload,sha256 FROM sec_document_reviews WHERE mode='SOURCE' AND cik=? AND accession=?",(cik,filing['accession'])):
            review=json.loads(payload)
            if digest(review)!=h:raise ValueError('ORIGINAL_REVIEW_INTEGRITY')
            if review['id']!=rid or review['cik']!=cik or review['accession']!=filing['accession']:raise ValueError('ORIGINAL_REVIEW_IDENTITY')
            if iso(review['retrieved_at'])<=cutoff:reviews.append(review)
        if len(reviews)!=1 or reviews[0]['status']!='COMPLETE':raise ValueError('CURRENT_ORIGINAL_RECONCILIATION_REQUIRED')
        review=reviews[0]
        reported={rid:json.loads(payload) for rid,payload in db.execute("SELECT id,payload FROM sec_facts WHERE mode='SOURCE' AND cik=? AND accession=?",(cik,filing['accession']))}
        from filing_verification import reconcile
        identity=digest(['SOURCE',cik,filing['accession'],review['parser_version'],review['document_sha256'],digest(reported)])
        if (not reported or review['id']!=identity or review['original_url']!=filing['original_url']
            or reconcile(review,reported)!=review['reconciliation']):
            raise ValueError('ORIGINAL_REVIEW_NO_LONGER_MATCHES_FACTS')
        if review['issues'] or review['reconciliation']['missing'] or review['reconciliation']['conflicting']:
            raise ValueError('ORIGINAL_FACT_CHECK_FAILED')
        later=[f['accession'] for f in filings if f['filed']>filing['filed']]
        out.append(dict(instrument=instrument,cik=cik,accession=filing['accession'],
                        form=filing['form'],report_period=filing['report_period'],review_id=review['id'],
                        document_sha256=review['document_sha256'],matched_facts=len(review['reconciliation']['matched']),
                        later_filings=sorted(later),later_filings_materiality_reviewed=False,
                        annual_and_quarterly_analysis_complete=False))
    return out


def review(db,request,clock=None):
    required={'account_id','expected_policy_id','expected_snapshot_id','expected_rules_id',
              'price_run_id','issuers','target_weights','instrument_metadata','asof'}
    if not isinstance(request,dict) or set(request)!=required:raise ValueError('Invalid source review request')
    stamp=iso(clock) if clock else datetime.now(timezone.utc);asof=iso(request['asof'])
    if asof>stamp:raise ValueError('Future source review')
    account=status(db,request['account_id'],stamp.isoformat());rules=account.get('decision_rules',{})
    if account['status']!='STARTER_CONFIGURED' or rules.get('status')!='ACTIVE':raise ValueError('Approved practice rules required')
    for requested,current in [('expected_policy_id',account['policy']['id']),('expected_snapshot_id',account['snapshot']['id']),('expected_rules_id',rules['id'])]:
        if request[requested]!=current:raise ConflictError('Practice configuration changed')
    if asof<iso(rules['effective_at']):raise ValueError('Review predates rule approval')
    instruments=sorted(set(request['target_weights'])-{'CASH'})
    if not 1<=len(instruments)<=4 or set(request['issuers'])!=set(instruments):raise ValueError('Exact issuer scope required')
    window=next_window(request['asof'])
    if iso(window['expires_at'])<=stamp:raise ValueError('Source review already expired')
    prices=price_evidence(db,request['price_run_id'],instruments,request['asof'],rules['rules'])
    issuers=issuer_evidence(db,request['issuers'],request['asof'])
    check=check_limits(db,{k:request[k] for k in ('account_id','expected_policy_id','expected_snapshot_id','expected_rules_id','target_weights','instrument_metadata','asof')}|
                       {'deadline':window['expires_at'],'estimated_cost_usd':None},clock=stamp.isoformat())
    violations=list(check['violations']);warnings=[]
    independent=prices['independent_comparison']
    independently_checked={r['instrument']:r for r in independent.get('instruments',[])}
    if independent['status']!='NOT_RUN' and independent.get('closing_price_status')!='VERIFIED':
        violations.append('INDEPENDENT_PRICE_REFERENCE_NOT_RECONCILED')
    for row in prices['instruments']:
        if row['liquidity_pass'] is not True:violations.append(row['instrument']+':LIQUIDITY_MISSING_OR_BELOW_FLOOR')
        if not row['comparison_windows_computed']:violations.append(row['instrument']+':COMPARISON_WINDOW_MISSING')
        reference=independently_checked.get(row['instrument'])
        if reference is not None:
            proof=reference.get('liquidity',{})
            same_policy=(proof.get('sessions')==rules['rules']['liquidity_sessions']
                         and dec(proof.get('floor_usd','0'))==dec(rules['rules']['min_average_daily_traded_value_usd']))
            if not same_policy or proof.get('status')!='PASS':
                violations.append(row['instrument']+':LIQUIDITY_NOT_ESTABLISHED_ACROSS_SOURCES')
    if any(r['volume_mismatch_sessions'] for r in independently_checked.values()):
        warnings.append('VOLUME_DISAGREEMENT_RECORDED_VOLUME_SIGNALS_DISABLED')
    missing=['VERIFIED_PRICE_ADJUSTMENTS_AND_TOTAL_RETURN','VERIFIED_INSTRUMENT_AND_SECTOR_MAPPING',
             'SOURCE_VALUATION_THESIS_AND_ALTERNATIVE_COMPARISON','COMPLETE_ANNUAL_QUARTERLY_AND_LATER_FILING_ANALYSIS']
    if independent.get('closing_price_status')!='VERIFIED':missing.insert(0,'INDEPENDENT_CLOSING_PRICE_VALIDATION')
    reference_material={k:independent[k] for k in ('status','reference_ids','instruments') if k in independent}
    material=digest([account['policy']['id'],account['snapshot']['id'],rules['id'],prices['lineage'],issuers,
                     request['target_weights'],request['instrument_metadata'],reference_material])
    init_reviews(db)
    db.execute('BEGIN IMMEDIATE')
    with db:
        latest=status(db,request['account_id'],stamp.isoformat())
        if latest['policy']['id']!=account['policy']['id'] or latest['snapshot']['id']!=account['snapshot']['id'] or latest['decision_rules'].get('id')!=rules['id']:
            raise ConflictError('Configuration changed during source review')
        existing=checked(db.execute('SELECT id,payload FROM paper_source_reviews WHERE material_key=?',(material,)).fetchone())
        if existing:return existing
        reason='Source checks passed; investment qualification remains incomplete'
        if warnings:
            reason='Closing-price and liquidity checks passed; volume disagreement is retained as a warning. Investment qualification remains incomplete'
        if violations:
            reason=('Independent price or trading-volume check failed'
                    if violations==['INDEPENDENT_PRICE_REFERENCE_NOT_RECONCILED']
                    else 'Allocation or source checks failed')
        receipt=dict(schema_version='0.22',account_id=account['account_id'],account_mode=account['mode'],
                     mode='SOURCE_PAPER_READINESS',asof=request['asof'],outcome='REJECT' if violations else 'CONDITIONAL',
                     proposed_action='NO_NEW_POSITION',proposal_scope='ALLOCATION_VALIDATION_ONLY',
                     policy_id=account['policy']['id'],snapshot_id=account['snapshot']['id'],rules_id=rules['id'],
                     target_weights=check['target_weights'],funding='CASH',window=window,
                     constraints=check['approved_rule_checks'],constraint_receipt_id=check['id'],
                     source_prices=prices,source_issuers=issuers,violations=sorted(set(violations)),warnings=warnings,
                     volume_signal_eligible=False,
                     missing_qualification=missing,
                     trigger='Reassess the proposed allocation only after each missing qualification is satisfied before expiry; otherwise reject this proposal at expiry.',
                     reason=reason,
                     counterargument='Data completeness and acceptable sizing do not establish an advantage over cash or other investments.',
                     decision_eligible=False,execution_authorized=False,changes_account=False,
                     original_price_values_retained_in_receipt=False,material_key=material)
        rid=digest(receipt)
        db.execute('INSERT INTO paper_source_reviews VALUES(?,?,?,?,?)',(rid,account['account_id'],material,window['expires_at'],canonical(receipt)))
        saved=checked(db.execute('SELECT id,payload FROM paper_source_reviews WHERE id=?',(rid,)).fetchone())
        if saved!={'id':rid,**receipt}:raise RuntimeError('Source review readback mismatch')
    return saved


def latest(db,account_id='PAPER-001',asof=None):
    stamp=iso(asof) if asof else datetime.now(timezone.utc)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_source_reviews'").fetchone():return {'status':'NOT_RUN'}
    record=checked(db.execute('SELECT id,payload FROM paper_source_reviews WHERE account_id=? ORDER BY rowid DESC LIMIT 1',(account_id,)).fetchone())
    if not record:return {'status':'NOT_RUN'}
    expired=stamp>=iso(record['window']['expires_at'])
    current=status(db,account_id,stamp.isoformat())
    superseded=(current.get('policy',{}).get('id')!=record['policy_id'] or current.get('snapshot',{}).get('id')!=record['snapshot_id'] or current.get('decision_rules',{}).get('id')!=record['rules_id'])
    return {'status':'SUPERSEDED' if superseded else 'EXPIRED' if expired else 'CURRENT',
            'current_outcome':'REJECT' if expired or superseded else record['outcome'],'record':record,
            'decision_eligible':False,'execution_authorized':False}

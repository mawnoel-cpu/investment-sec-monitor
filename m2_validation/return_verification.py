"""Reconstruct bounded source returns from verified closes and reviewed actions.

Dividend reinvestment at the ex-date close, before tax and transaction costs.
Provider adjusted closes are only a cross-check, never assumed to be this index.
"""
import json
from datetime import date,timedelta
from decimal import Decimal,ROUND_HALF_UP
from urllib.parse import urlparse
from engine import digest,dec,iso
from price_adapter import identity,parse,provider_ready_sessions
from price_verification import latest_check

def verify_returns(db,run_id,review,asof):
    if digest({k:v for k,v in review.items() if k!='id'})!=review.get('id'):
        raise ValueError('Corporate-action review integrity')
    if review.get('mode')!='SOURCE' or iso(review['reviewed_at'])>iso(asof):
        raise ValueError('Corporate-action review unavailable')
    scope=set(review['instruments'])
    if 'ARCX:SPY' not in scope or len(scope)<2:raise ValueError('Benchmark and candidate required')
    check=latest_check(db,run_id,asof)
    checked={r['instrument']:r for r in check.get('instruments',[])}
    if not all(i in checked and checked[i]['closing_price_status']=='VERIFIED' for i in scope):
        raise ValueError('Independently matched closing prices required')
    runrow=db.execute('SELECT mode,status,payload FROM price_runs WHERE id=?',(run_id,)).fetchone()
    if not runrow or tuple(runrow[:2])!=('SOURCE','COMPLETE'):raise ValueError('Complete source prices required')
    run=json.loads(runrow[2]);series={};lineage=[]
    if iso(run['completed_at'])>iso(asof):raise ValueError('Future price run')
    for sid,mode,q,p,stamp,h in db.execute('SELECT id,mode,request,payload,fetched_at,sha256 FROM price_snapshots WHERE run_id=?',(run_id,)):
        req=json.loads(q);item=dict(symbol=req['symbol'],mic=req['mic_code'],currency='USD');instrument=identity(item)
        if instrument not in scope:continue
        payload=json.loads(p)
        if mode!='SOURCE' or sid not in run['snapshots'] or digest(payload)!=h or iso(stamp)>iso(run['completed_at']):
            raise ValueError('Price source integrity')
        expected=provider_ready_sessions(item,req['start_date'],str(date.fromisoformat(req['end_date'])-timedelta(days=1)),stamp)
        bars,missing=parse(payload,item,req['adjust'],expected,stamp)
        latest=max(provider_ready_sessions(item,str(iso(asof).date()-timedelta(days=15)),str(iso(asof).date()),asof))
        if missing or max(bars)!=latest:raise ValueError('Missing or stale return series')
        key=(instrument,req['adjust'])
        if key in series:raise ValueError('Duplicate return series')
        series[key]=bars;lineage.append([sid,h,digest(req)])
    if set(series)!={(i,a) for i in scope for a in ('none','all')}:raise ValueError('Incomplete return scope')
    out={};common=None
    for instrument,action in sorted(review['instruments'].items()):
        raw,adjusted=series[(instrument,'none')],series[(instrument,'all')];days=sorted(raw)
        if set(raw)!=set(adjusted) or common is not None and days!=common:raise ValueError('Unaligned return calendars')
        common=days
        if action['covered_start']>days[0] or action['covered_end']<days[-1] or action['split_events']!=[]:
            raise ValueError('Action coverage or unsupported split')
        if not action.get('sources') or not all(urlparse(s).scheme=='https' and urlparse(s).hostname for s in action['sources']):
            raise ValueError('Action sources required')
        dividends={}
        for row in action['dividends']:
            day=row['ex_date'];amount=dec(row['amount'])
            if day in dividends or amount<=0 or row['currency']!='USD' or day not in raw:
                raise ValueError('Invalid or duplicate dividend')
            dividends[day]=amount
        close={d:dec(raw[d]['close']).quantize(Decimal('.01'),rounding=ROUND_HALF_UP) for d in days}
        adj={d:dec(adjusted[d]['close']) for d in days};index={days[0]:Decimal(1)};residual=Decimal(0)
        for prev,day in zip(days,days[1:]):
            dividend=dividends.get(day,Decimal(0))
            factor=(adj[prev]/close[prev])/(adj[day]/close[day])
            expected_factor=(close[prev]-dividend)/close[prev]
            difference=abs(factor-expected_factor);residual=max(residual,difference)
            # One tenth of a basis point detects missing cash events/splits;
            # it does NOT certify the provider's reinvestment convention.
            if difference>Decimal('0.00001'):raise ValueError('Unexplained adjustment event: '+instrument+' '+day)
            index[day]=index[prev]*(close[day]+dividend)/close[prev]
        windows={}
        for n in (5,20,60):
            if len(days)<=n:raise ValueError('Insufficient return history')
            start=days[-n-1];value=index[days[-1]]/index[start]-1;provider=adj[days[-1]]/adj[start]-1
            windows[str(n)]={'total_return_percent':str(value*100),'provider_difference_basis_points':str((provider-value)*10000),'start':start,'end':days[-1]}
        out[instrument]={'windows':windows,'max_adjustment_residual_basis_points':str(residual*10000),'cash_events':len(dividends),
                         'provider_adjusted_prices_used_for_return':False}
    for instrument,row in out.items():
        for n,w in row['windows'].items():w['benchmark_relative_percentage_points']=str(dec(w['total_return_percent'])-dec(out['ARCX:SPY']['windows'][n]['total_return_percent']))
    result={'mode':'SOURCE','method':'CLOSE_PLUS_CASH_DIVIDEND_EX_DATE_REINVESTMENT','status':'VERIFIED_FOR_REVIEWED_WINDOW',
            'price_run_id':run_id,'reference_check_id':check['id'],'action_review_id':review['id'],'lineage':sorted(lineage),
            'instruments':out,'first_session':common[0],'last_session':common[-1],
            'limitations':'USD, gross of tax/cost; split-free reviewed interval only. A point-in-time research sample, not a validated backtest.',
            'provider_adjustment_semantics':'NOT_USED_AS_TOTAL_RETURN','volume_signal_eligible':False}
    return {'id':digest(result),**result}

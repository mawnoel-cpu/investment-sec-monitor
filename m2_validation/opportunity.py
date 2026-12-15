"""Fixture-only opportunity research; Pareto ordering, not an alpha score."""
from engine import iso
from risk_analytics import number, macro_regime, financial_stress
from financial_diagnostics import diagnose
from valuation import annual_valuation
from sector_strength import rank_sectors, SECTORS
from catalysts import upcoming


def fronts(rows):
    """Non-dominated fronts; larger is better on each declared axis."""
    remaining=list(rows); result=[]
    while remaining:
        def dominates(a,b):
            return all(x>=y for x,y in zip(a['axes'],b['axes'])) and any(x>y for x,y in zip(a['axes'],b['axes']))
        front=[r for r in remaining if not any(dominates(s,r) for s in remaining)]
        result.append(sorted(front,key=lambda r:r['instrument']))
        remaining=[r for r in remaining if r not in front]
    return result


def assess(db, candidates, sector_run_id, macro_run_id, asof, events=()):
    iso(asof)
    if not 2<=len(candidates)<=30: raise ValueError('require 2–30 candidates')
    ids=set(); ciks=set()
    for c in candidates:
        if c['sector'] not in SECTORS or c['instrument'] in ids or c['cik'] in ciks: raise ValueError('invalid sector or duplicate identity')
        ids.add(c['instrument']); ciks.add(c['cik'])
    sector=rank_sectors(db,sector_run_id,asof)
    macro=macro_regime(db,macro_run_id,asof)
    calendar=upcoming(events,asof)
    for x in (sector,macro,calendar):
        if x['mode']!='FIXTURE' or x['decision_eligible'] is not False:raise ValueError('fixture research only')
    sectors={s['sector']:s for s in sector['sectors']}
    groups={}; blocked=[]
    for c in candidates:
        base={k:c[k] for k in ('cik','accession','instrument','sector')}
        try:
            v=annual_valuation(db,c['cik'],c['accession'],c['price_run_id'],c['instrument'],asof,c['start'])
            s=financial_stress(db,c['cik'],c['accession'],asof)
            d=diagnose(db,c['cik'],c['accession'],asof,c['start'])
            for x in (v,s,d):
                if x['mode']!='FIXTURE' or x['decision_eligible'] is not False:raise ValueError('fixture research only')
            if v['period_end']!=s['period'] or v['period_end']!=d['period_end'] or v['price_session']!=sector['last_session']:raise ValueError('period or price session mismatch')
            if s['negative_equity']:raise ValueError('negative equity; separate review required')
            if c['sector']=='XLF':raise ValueError('financial-sector comparability unvalidated')
            axes=[number(v['metrics'][k]) for k in ('annual_earnings_yield_percent','annual_fcf_yield_proxy_percent')]
            axes.append(number(d['metrics']['operating_income_interest_coverage']))
            if any(x<=0 for x in axes):raise ValueError('nonpositive yield or coverage; separate review required')
            row=dict(base,axes=axes,valuation=v,stress=s,diagnostics=d,sector_context=sectors[c['sector']],events=[e for e in calendar['events'] if e['ticker']==c['instrument'].split(':')[-1]])
            groups.setdefault(c['sector'],[]).append(row)
        except (ValueError,TypeError,KeyError,ArithmeticError,RuntimeError) as exc:
            blocked.append(dict(base,reason=str(exc)))
    ranked=[]
    for k,rows in sorted(groups.items()):
        # No cross-sector valuation comparisons, no ranking incomplete groups.
        if len(rows)<2 or any(b['sector']==k for b in blocked) or len({r['valuation']['period_end'] for r in rows})!=1:
            blocked.extend(dict(instrument=r['instrument'],sector=k,reason='incomplete or unmatched comparison group') for r in rows);continue
        for i,front in enumerate(fronts(rows),1):
            for r in front:
                ranked.append(dict(r,axes=[str(x) for x in r['axes']],front=i))
    return {'mode':'FIXTURE','decision_eligible':False,'asof':asof,'sector_run_id':sector_run_id,'macro_run_id':macro_run_id,'macro_context':macro,'ranked':ranked,'blocked':blocked,'method':'Within-sector Pareto fronts on annual earnings yield, FCF yield proxy and operating interest coverage. No weights; macro, sector momentum and catalysts are context only. Caller sector labels unverified. No trade inference.'}

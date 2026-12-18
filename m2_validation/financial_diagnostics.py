"""Fixture-only matched-period diagnostics; no inferred missing values or risk scores."""
from datetime import date
import json
from risk_analytics import number
from macro_adapter import utc


def diagnose(db,cik,accession,asof,start,prior_accession=None,prior_start=None,*,mode='FIXTURE'):
    if mode not in ('FIXTURE','SOURCE'):raise ValueError('Invalid data mode')
    cutoff=utc(asof)
    def load(acc,begin):
        if mode=='SOURCE':
            from filing_verification import verified_facts
            verified_facts(db,cik,acc,asof)
        f=db.execute("SELECT payload,first_seen FROM sec_filings WHERE mode=? AND cik=? AND accession=?",(mode,cik,acc)).fetchone()
        if not f or utc(f[1])>cutoff: raise ValueError('filing unavailable')
        end=json.loads(f[0])['report_period']; days=(date.fromisoformat(end)-date.fromisoformat(begin)).days+1
        if days<=0 or date.fromisoformat(end)>cutoff.date(): raise ValueError('invalid period')
        tags={}
        for p,seen in db.execute("SELECT payload,first_seen FROM sec_facts WHERE mode=? AND cik=? AND accession=?",(mode,cik,acc)):
            r=json.loads(p)
            if utc(seen)>cutoff: raise ValueError('future fact')
            if r['taxonomy']!='us-gaap' or r['end']!=end or r['start']!=begin: continue
            if r['unit']!='USD' and not (r['tag']=='WeightedAverageNumberOfDilutedSharesOutstanding' and r['unit']=='shares'):continue
            k=r['tag']; v=number(r['value'])
            if k in tags and tags[k]!=v:raise ValueError('conflicting fact')
            tags[k]=v
        return end,days,tags
    end,days,t=load(accession,start)
    def alias(*keys):
        vals={t[k] for k in keys if k in t}
        return next(iter(vals)) if len(vals)==1 else None
    ocf=alias('NetCashProvidedByUsedInOperatingActivities'); capex=alias('PaymentsToAcquirePropertyPlantAndEquipment'); op=alias('OperatingIncomeLoss'); interest=alias('InterestExpense','InterestExpenseNonOperating')
    fcf=ocf-capex if ocf is not None and capex is not None and capex>=0 else None
    coverage=op/interest if op is not None and interest is not None and interest>0 else None
    metrics={'operating_cash_flow':ocf,'free_cash_flow_proxy':fcf,'operating_income_interest_coverage':coverage,'net_income_change':None,'diluted_weighted_shares_change_percent':None}
    if prior_accession or prior_start:
        if not prior_accession or not prior_start:raise ValueError('both prior fields required')
        pe,pdays,p=load(prior_accession,prior_start)
        if abs(days-pdays)>7 or not 350<=(date.fromisoformat(end)-date.fromisoformat(pe)).days<=380:raise ValueError('prior period not comparable year over year')
        k='NetIncomeLoss'
        if k in t and k in p:metrics['net_income_change']=t[k]-p[k]
        k='WeightedAverageNumberOfDilutedSharesOutstanding'
        if k in t and k in p and p[k]>0 and t[k]>0:metrics['diluted_weighted_shares_change_percent']=(t[k]/p[k]-1)*100
    return {'mode':mode,'decision_eligible':False,'period_start':start,'period_end':end,'accession':accession,'prior_accession':prior_accession,'metrics':{k:str(v) if v is not None else None for k,v in metrics.items()},'missing_metrics':[k for k,v in metrics.items() if v is None],'refinancing_risk':'UNASSESSED','sector_benchmark':'UNASSESSED','note':'FCF proxy excludes other investing flows; interest coverage is not debt service coverage; weighted shares changes are not proof of issuance.'}

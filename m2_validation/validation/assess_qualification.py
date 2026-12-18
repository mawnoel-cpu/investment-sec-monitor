"""Deterministic M2 evidence assessment and decision disposition.

A source gap is a real analytical result, not a refreshed investment thesis.
This stage produces an explicit CONDITIONAL/REJECT decision on *qualification*,
never a BUY/SELL or a replacement for independently reviewed research.
"""
from datetime import datetime,timezone
from engine import digest
from practice_store import get,put

def assess(queue, prior_publication=None):
    if queue['mode']!='SOURCE_QUALIFICATION_QUEUE':
        raise ValueError('Unexpected qualification input')
    failures=queue.get('source_failures',[])
    changed={k:v for k,v in queue['issuer_document_deltas'].items()
             if any(v[x] for x in ('missing_reviewed_accessions','changed_reviewed_accessions','new_unreviewed_accessions'))}
    price_gaps={k:v['missing_completed_sessions'] for k,v in queue['independent_reference_gaps'].items()
                if v['missing_completed_sessions']}
    unresolved=['NEW_ANALYST_ASSESSMENT_REQUIRED']
    if failures:unresolved.append('SOURCE_COLLECTION_OR_RECONCILIATION_FAILED')
    if changed:unresolved.append('ISSUER_FILINGS_NEED_MATERIALITY_REVIEW')
    if price_gaps:unresolved.append('INDEPENDENT_REFERENCE_COVERAGE_MISSING')
    if queue['prior_review_superseded']:unresolved.append('PRIOR_DECISION_SUPERSEDED')
    # A no-change comparison is not permission to extend a decision's expiry.
    return {'schema_version':1,'mode':'AUTOMATED_QUALIFICATION_DISPOSITION',
            'source_packet_id':queue['source_packet_id'],'source_asof':queue['source_asof'],
            'outcome':'CONDITIONAL' if not failures else 'REJECT',
            'subject':'PAPER_DECISION_PUBLICATION_READINESS',
            'reason':'Fresh substantive analyst review required before a new investment decision' if not failures
                     else 'Source collection or reconciliation incomplete',
            'unresolved_conditions':unresolved,'changed_issuers':sorted(changed),
            'independent_price_gaps':price_gaps,
            'trigger':'Qualified new analyst memo, independent price checks, and passing source decision gates',
            'proposed_action':'No paper portfolio change; do not republish an old recommendation',
            'deadline':'NEXT_US_SESSION_REVIEW_REQUIRED_NOT_AUTOMATICALLY_EXTENDED',
            'current_weights':'UNCHANGED','proposed_weights':'UNCHANGED',
            'funding_source':'NONE','execution_authorized':False,
            'investment_decision_eligible':False,'fresh_investment_recommendation':False}

def run():
    queue=get('research','m2-qualification-queue')
    if not queue:raise RuntimeError('Qualification queue unavailable')
    packet=get('source_packet','m2-current')
    if not packet or digest(packet)!=queue['source_packet_id']:
        raise ValueError('Qualification queue superseded by a newer packet')
    result=assess(queue)
    put('research','m2-automated-assessment',result)
    if get('research','m2-automated-assessment')!=result:
        raise RuntimeError('Automated assessment readback failure')
    print('M2_AUTOMATED_ASSESSMENT',{'outcome':result['outcome'],
          'conditions':result['unresolved_conditions'],
          'fresh_investment_recommendation':False,'private_readback':True})

if __name__=='__main__':run()

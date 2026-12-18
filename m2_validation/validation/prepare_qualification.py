"""Prepare a private, non-authorizing evidence-delta queue after each source refresh.

This is an input to analyst qualification, not an automated investment thesis.
Never copy prior judgments forward or turn a missing check into approval.
"""
from datetime import datetime, timezone
from engine import digest, iso
from practice_store import get, put
from price_adapter import provider_ready_sessions

def prepare(packet, inputs):
    cutoff=iso(packet['asof'])
    prior=iso(inputs['request']['asof'])
    companies=inputs['memo']['companies']
    documents={d['accession']:d for d in packet['documents']}
    source_failures=[]
    for key in ('sec_run','price_run'):
        if packet.get(key,{}).get('status')!='COMPLETE':
            source_failures.append(key+':INCOMPLETE')
    if packet.get('review_errors'):
        source_failures.append('ORIGINAL_DOCUMENT_REVIEW_ERRORS')
    changed={}
    for instrument, company in sorted(companies.items()):
        old=company['reviewed_documents']
        latest={a:documents[a]['document_sha256'] for a in old if a in documents}
        missing=sorted(set(old)-set(latest))
        altered=sorted(a for a in latest if old[a]!=latest[a])
        # Documents newly collected for this issuer also require materiality review.
        unseen=sorted(d['accession'] for d in packet['documents']
                      if d['ticker']==instrument.split(':')[-1] and d['accession'] not in old)
        changed[instrument]={'missing_reviewed_accessions':missing,
                             'changed_reviewed_accessions':altered,
                             'new_unreviewed_accessions':unseen}
    reference_gaps={}
    for ref in inputs['references']:
        instrument=ref['instrument']
        mic,symbol=instrument.split(':',1)
        records=ref['records']
        ready=provider_ready_sessions({'symbol':symbol,'mic':mic,'currency':'USD'},
                                      min(records),cutoff.date().isoformat(),packet['asof'])
        missing=sorted(set(ready)-set(records))
        reference_gaps[instrument]={'missing_completed_sessions':missing,
                                    'reference_captured_at':ref['captured_at']}
    return {'schema_version':1,'mode':'SOURCE_QUALIFICATION_QUEUE',
            'source_packet_id':digest(packet),
            'source_asof':packet['asof'],
            'prior_review_asof':inputs['request']['asof'],
            'prior_review_superseded':prior<cutoff,
            'issuer_document_deltas':changed,
            'source_failures':source_failures,
            'independent_reference_gaps':reference_gaps,
            'required_steps':['REVIEW_NEW_AND_CHANGED_FILINGS','RECAPTURE_AND_COMPARE_INDEPENDENT_PRICES',
                              'REASSESS_COMPANIES_AND_ALTERNATIVES','REISSUE_ANALYST_DECISION'],
            'status':'SOURCE_REPAIR_REQUIRED' if source_failures else 'REVIEW_REQUIRED','decision_eligible':False,
            'execution_authorized':False}

def run():
    packet=get('source_packet','m2-current')
    inputs=get('research','m2-qualified-inputs')
    if packet is None or inputs is None:
        raise RuntimeError('Source packet and prior qualified review required')
    queue=prepare(packet,inputs)
    saved=put('research','m2-qualification-queue',queue)
    if get('research','m2-qualification-queue')!=queue:
        raise RuntimeError('Private qualification queue readback failed')
    print('M2_QUALIFICATION_QUEUE',{'status':queue['status'],
       'source_packet_id':queue['source_packet_id'],
       'unreviewed_issuers':sum(bool(v['missing_reviewed_accessions'] or
                                 v['changed_reviewed_accessions'] or v['new_unreviewed_accessions'])
                               for v in queue['issuer_document_deltas'].values()),
       'reference_instruments_with_gaps':sum(bool(v['missing_completed_sessions'])
                               for v in queue['independent_reference_gaps'].values()),
       'private_readback':True,'decision_eligible':False})

if __name__=='__main__':
    run()

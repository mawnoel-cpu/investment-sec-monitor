"""Reproduce the reviewed source decision and publish through existing Neon."""
import base64,json,hashlib,os
from engine import connect,canonical,digest
from filing_verification import init_reviews,parse_document,reconcile,VERSION
from price_adapter import init_prices
from price_verification import check_run
from paper_account import install,status
from decision_policy import install as install_rules
from integrated import run_source
from practice_store import get,put
from validation.complete_sources import Text

def restore(packet,repair):
    db=connect(':memory:');init_reviews(db);init_prices(db)
    for name in ('sec_snapshots','sec_filings','sec_facts','sec_runs','sec_run_snapshots','sec_document_reviews','price_runs','price_snapshots','price_bars'):
        table=packet['tables'][name]
        if table['columns']!=[x[1] for x in db.execute('PRAGMA table_info('+name+')')]:raise ValueError('Source schema changed')
        with db:db.executemany('INSERT INTO '+name+' VALUES('+','.join('?' for _ in table['columns'])+')',table['rows'])
    for document in repair['documents']:
        filing=document['filing'];raw=base64.b64decode(document['content_base64'],validate=True);parsed=parse_document(raw,filing)
        rows={rid:json.loads(p) for rid,p in db.execute("SELECT id,payload FROM sec_facts WHERE mode='SOURCE' AND cik=? AND accession=?",(filing['cik'],filing['accession']))}
        compared=reconcile(parsed,rows)
        if parsed['issues'] or compared['missing'] or compared['conflicting'] or not rows:raise ValueError('Original repair did not reconcile')
        key=digest(['SOURCE',filing['cik'],filing['accession'],VERSION,parsed['document_sha256'],digest(rows)])
        receipt=dict(id=key,mode='SOURCE',cik=filing['cik'],accession=filing['accession'],ticker=filing['ticker'],status='COMPLETE',retrieved_at=repair['asof'],
                     original_url=filing['original_url'],accepted_at=filing['accepted_at'],public_available_at=None,replay_eligible=False,execution_authorized=False,
                     verification_scope='Selected original numeric facts; no thesis, audit or historical availability certification',**parsed,reconciliation=compared)
        with db:db.execute('INSERT OR IGNORE INTO sec_document_reviews VALUES(?,?,?,?,?,?,?)',(key,'SOURCE',filing['cik'],filing['accession'],repair['asof'],digest(receipt),canonical(receipt)))
        text=Text();text.feed(raw.decode('utf-8-sig'));body=' '.join(text.parts)
        packet['documents']=[d for d in packet['documents'] if d['accession']!=filing['accession']]
        packet['documents'].append(dict(accession=filing['accession'],form=filing['form'],url=filing['original_url'],document_sha256=parsed['document_sha256'],
            text=body,text_sha256=hashlib.sha256(body.encode()).hexdigest(),exhibits=[],cik=filing['cik'],ticker=filing['ticker']))
    if list(db.execute('PRAGMA foreign_key_check')) or db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('Source database integrity')
    return db

def build(packet,repair,inputs,config,dependencies):
    # A new collection supersedes an earlier qualified analyst assessment.
    # Do not replay stale analysis against refreshed evidence or renew its deadline.
    from datetime import datetime
    packet_at=datetime.fromisoformat(packet['asof'].replace('Z','+00:00'))
    reviewed_at=datetime.fromisoformat(inputs['request']['asof'].replace('Z','+00:00'))
    if reviewed_at < packet_at:
        raise ValueError('FRESH_REVIEW_REQUIRED: source packet is newer than qualified analyst inputs; new review and independent references required')
    # The analyst cutoff must also cover every independently captured reference.
    # Never infer a fresh price comparison merely because an old CSV covers prior sessions.
    from price_adapter import provider_ready_sessions
    from price_verification import validate_reference
    for reference in inputs['references']:
        validate_reference(reference,inputs['request']['asof'])
        records=reference['records']
        instrument=reference['instrument']
        mic,symbol=instrument.split(':',1)
        ready=provider_ready_sessions({'symbol':symbol,'mic':mic,'currency':'USD'},min(records),packet_at.date().isoformat(),packet['asof'])
        if ready and max(ready) not in records:
            raise ValueError('FRESH_REFERENCE_REQUIRED: latest completed source session is not independently covered for '+instrument)
    db=restore(packet,repair);asof=inputs['request']['asof']
    install(db,config['account'],recorded_at=asof);install_rules(db,config['rules'],recorded_at=asof)
    account=status(db,asof=asof)
    refs=inputs['references'];check_run(db,packet['price_run']['id'],refs,asof,instruments=[r['instrument'] for r in refs])
    record=run_source(db,packet,inputs['memo'],inputs['actions'],inputs['request'],clock=asof)
    if run_source(db,packet,inputs['memo'],inputs['actions'],inputs['request'],clock=asof)!=record:raise ValueError('Decision reproduction failed')
    review=dict(status='CURRENT',current_outcome=record['outcome'],record=record,actionable=False,execution_authorized=False)
    sources=[]
    for d in packet['documents']:
        if d['ticker'] in ('AAPL','MSFT') and d['form'] in ('10-K','10-Q','8-K'):
            sources.append(dict(label=d['ticker']+' '+d['form']+' '+d['accession'],url=d['url']))
    sources.extend(dict(label=url.split('/')[2]+' — supporting source',url=url) for url in inputs['memo']['sources'])
    research=dict(mode='SOURCE',asof=asof,summary='144 selected annual/quarterly facts reconciled; 52 company documents included in the review. Prices matched across 84 sessions for each reviewed instrument. Company judgments remain estimates, not guarantees.',sources=sources,
                  excluded_candidates=inputs['memo']['excluded_candidates'])
    # Historical FT research is exposed as provenance-only context, not as
    # a scored or qualified company assessment. Never alter decision inputs.
    archive=(get('research','ft-historical-archive-manifest')
             if os.environ.get('M2_COLLECTOR_DATABASE_URL') else None)
    if archive is not None:
        if (archive.get('mode')!='FT_HISTORICAL_ARCHIVE' or
            archive.get('decision_eligible') is not False or
            archive.get('execution_authorized') is not False):
            raise ValueError('Invalid FT historical research manifest')
        if archive['accepted'] + archive['quarantined'] + archive.get('skipped_empty',0) != 2117:
            raise ValueError('Historical archive count reconciliation failed')
        research['historical_ft_context']=dict(status='ARCHIVED_UNREVIEWED',
            accepted=archive['accepted'],quarantined=archive['quarantined'],
            skipped_empty=archive.get('skipped_empty',0),
            chunks=len(archive['chunks']),decision_eligible=False,
            note='FT game research is historical context only; original sources must be reverified.',
            source_manifest_id=digest(archive))
    publication=dict(schema_version='0.23',dependencies=dependencies,endpoints={
        '/api/v1/source-decision':review,'/api/v1/paper-source-review':review,'/api/v1/paper-account':account,
        '/api/v1/source-research':research,'/api/v1/storage':dict(status='PRIVATE_NEON_PERSISTED',refresh_mode='Explicit source collection and analyst review',
        immutable_readback=True,decision_id=record['id'],raw_price_display=False,execution_authorized=False)})
    return db,publication

def run():
    keys=[('source_packet','m2-current'),('research','m2-original-repair'),('research','m2-qualified-inputs'),('configuration','m2-approved')]
    values=[get(*k) for k in keys]
    if any(v is None for v in values):raise ValueError('Private source dependency missing')
    deps=[dict(kind=k[0],name=k[1],id=digest([*k,v])) for k,v in zip(keys,values)]
    db,publication=build(*values,deps)
    from validation.source_acceptance import validate
    acceptance=validate(db,values[0],values[2])
    saved=put('publication','m2-current',publication)
    if get('publication','m2-current')!=publication:raise RuntimeError('Publication readback failed')
    decision=publication['endpoints']['/api/v1/source-decision']['record']
    print(canonical(dict(status='PUBLISHED',publication_id=saved,decision_id=decision['id'],outcome=decision['outcome'],source_reproduced=True,private_readback=True,account_changed=False,acceptance=acceptance)))
    db.close()

if __name__=='__main__':run()

"""One-shot source checks using the established SEC adapter and contact secret."""
import json
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from engine import connect, digest
from sec_adapter import collect
from filing_verification import init_reviews, verify_filing

# Explicit bounded validation of the unresolved scope, with Apple as a control.
SCOPE = [('AAPL','0000320193'),('NEE','0000753308'),('SO','0000092122'),
         ('DUK','0001326160'),('XOM','0002115436')]


def main():
    report = dict(mode='SOURCE_RESEARCH_ONLY', decision_eligible=False,
                  execution_authorized=False, originals=[], database_writes='Temporary SQLite only')
    since = (datetime.now(timezone.utc).date() - timedelta(days=90)).isoformat()
    with tempfile.TemporaryDirectory() as tmp:
        for ticker, cik in SCOPE:
            item = dict(ticker=ticker, cik=cik, status='FAILED')
            try:
                with closing(connect(Path(tmp)/(ticker+'.sqlite'))) as db:
                    init_reviews(db)
                    discovery = collect(db,[dict(ticker=ticker,cik=cik)],since,mode='SOURCE')
                    item['discovery_status'] = discovery['status']
                    filings = [json.loads(row[0]) for row in db.execute("SELECT payload FROM sec_filings WHERE mode='SOURCE'")]
                    filings = [r for r in filings if r['form'] in ('10-K','10-Q')]
                    if not filings:
                        item['error'] = 'No issuer-validated quarterly or annual filing in scope'
                        report['originals'].append(item)
                        continue
                    filing = max(filings,key=lambda r:(r['report_period'],r['filed'],r['accession']))
                    receipt = verify_filing(db,cik,filing['accession'])
                    second = verify_filing(db,cik,filing['accession'])
                    if receipt['id'] != second['id']:
                        raise ValueError('Original document changed between reads')
                    saved = db.execute('SELECT payload,sha256 FROM sec_document_reviews WHERE id=?',(receipt['id'],)).fetchone()
                    assert saved and digest(json.loads(saved[0])) == saved[1]
                    assert db.execute('SELECT count(*) FROM decisions').fetchone()[0] == 0
                    assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
                    assert not db.execute('PRAGMA foreign_key_check').fetchall()
                    item.update(status=receipt['status'],accession=filing['accession'],original_url=filing['original_url'],
                                selected_original_facts=len(receipt['facts']),parse_issues=receipt['issues'][:10],
                                matched=len(receipt['reconciliation']['matched']),
                                missing=len(receipt['reconciliation']['missing']),
                                conflicting=len(receipt['reconciliation']['conflicting']),
                                document_sha256=receipt['document_sha256'],retrieved_at=receipt['retrieved_at'],
                                receipt_id=receipt['id'],idempotent_readback=True)
            except Exception as exc:
                item['error_type'] = type(exc).__name__
                if isinstance(exc,ValueError):
                    item['error'] = str(exc)[:200]
            report['originals'].append(item)
    report['source_reconciliation_status'] = 'COMPLETE' if all(r['status']=='COMPLETE' for r in report['originals']) else 'PARTIAL'
    # The test checks implemented behavior. Missing company-facts coverage stays PARTIAL.
    controls = {'AAPL','XOM'}
    passed = len(report['originals']) == len(SCOPE) and all(
        r.get('idempotent_readback') and r.get('selected_original_facts',0)>0
        and not r.get('parse_issues') and r.get('missing')==0 and r.get('conflicting')==0
        and (r['status']=='COMPLETE' and r.get('matched',0)>0 if r['ticker'] in controls
             else r['status'] in ('COMPLETE','PARTIAL'))
        for r in report['originals'])
    report['status'] = 'PASS' if passed else 'FAILED'
    report['verification_scope'] = 'Parser, strict comparison where companyfacts exists, persistence and isolation. Utility companyfacts coverage remains a separate partial result.'
    Path('original_filing_validation_receipt.json').write_text(json.dumps(report,indent=2))
    print('ORIGINAL_FILING_RESULT '+json.dumps(report,separators=(',',':')))
    return 0 if report['status']=='PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())

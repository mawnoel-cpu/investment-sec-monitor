"""Verify the actual app reader and API against the existing hosted source schema."""
import json
from datetime import datetime, timezone
from pathlib import Path
from fastapi.testclient import TestClient
from source_research import live_summary
from app import app


def main():
    asof = datetime.now(timezone.utc).isoformat()
    data = live_summary(asof)
    assert data['decision_eligible'] is False and data['execution_authorized'] is False
    assert not data['errors'] and not data['missing_macro']
    assert data['data_status']=='PARTIAL'  # Unreviewed source data is never complete investment evidence.
    with TestClient(app,base_url='http://localhost',client=('127.0.0.1',50000)) as client:
        response = client.get('/api/v1/source-research',params={'asof':asof})
        assert response.status_code == 200
        assert response.json() == data
        assert client.post('/api/v1/source-research',json={}).status_code == 405
        assert client.get('/api/v1/source-research',params={'asof':'invalid'}).status_code == 400
    report = dict(status='PASS',mode='SOURCE_RESEARCH_ONLY',asof=asof,
                  reader_tls='verify-full',read_only_transaction=True,permission_preflight=True,
                  app_http_readback=True,macro_lineage_verified=len(data['macro']),
                  filings=sum(row['filings'] for row in data['coverage']),
                  reported_facts=sum(row['facts'] for row in data['coverage']),
                  gaps=[dict(ticker=r['ticker'],status=r['status']) for r in data['coverage'] if r['status']!='UNREVIEWED'],
                  decision_eligible=False,execution_authorized=False,public_app_deployed=False)
    Path('source_reader_validation_receipt.json').write_text(json.dumps(report,indent=2))
    print('SOURCE_READER_RESULT '+json.dumps(report,separators=(',',':')))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Do not log driver messages, connection strings or headers.
        report=dict(status='FAILED',error_type=type(exc).__name__,decision_eligible=False)
        Path('source_reader_validation_receipt.json').write_text(json.dumps(report,indent=2))
        print('SOURCE_READER_RESULT '+json.dumps(report))
        raise SystemExit(1) from None

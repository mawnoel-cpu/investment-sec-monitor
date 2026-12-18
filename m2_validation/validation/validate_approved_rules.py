"""Check a private approved opening account; writes validation receipts only."""
import argparse
import json
import os
import secrets
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from fastapi.testclient import TestClient
import app
from engine import connect,digest
from paper_account import status
from decision_policy import next_window


def run(path):
    stamp=datetime.now(timezone.utc).isoformat()
    with closing(connect(str(path))) as db:before=status(db,asof=stamp)
    assert before['mode']=='PAPER_SETUP' and before['decision_rules']['status']=='ACTIVE'
    assert before['decision_rules']['approval']['authority']=='USER'
    rules=before['decision_rules'];token=secrets.token_urlsafe(32)
    request=dict(account_id=before['account_id'],expected_policy_id=before['policy']['id'],
                 expected_snapshot_id=before['snapshot']['id'],expected_rules_id=rules['id'],asof=stamp,
                 deadline=next_window(stamp)['expires_at'],target_weights={'XNGS:AAPL':'10','XNYS:XOM':'10','CASH':'80'},
                 instrument_metadata={'XNGS:AAPL':dict(sector='XLK',asset_type='COMMON_STOCK',listing_country='US'),
                                      'XNYS:XOM':dict(sector='XLE',asset_type='COMMON_STOCK',listing_country='US')},
                 estimated_cost_usd=None)
    env={'M2_API_TOKEN':token,'M2_READ_DATABASE_URL':'','M2_ANALYTICS_DATABASE_URL':'','M2_ALLOWED_HOSTS':'localhost'}
    with patch.object(app,'DB',str(path)),patch.dict(os.environ,env):
        with TestClient(app.app,base_url='http://localhost',client=('127.0.0.1',50000)) as client:
            assert client.get('/api/v1/paper-account').status_code==401
            assert client.get('/api/v1/paper-source-review').status_code==401
            headers={'Authorization':'Bearer '+token}
            response=client.post('/api/v1/paper-limit-check',json=request,headers=headers)
            assert response.status_code==200,response.text
            passed=response.json()
            assert passed['constraint_status']=='PASS' and passed['approved_rule_checks']['cost_usd']=='20.00'
            repeat=client.post('/api/v1/paper-limit-check',json=request,headers=headers).json()
            assert repeat==passed
            rejected=client.post('/api/v1/paper-limit-check',headers=headers,json={**request,
                'target_weights':{'XNGS:AAPL':'90','XNYS:XOM':'0','CASH':'10'}}).json()
            assert {'POSITION_CAP_BREACH','ACCOUNT_STRESS_LIMIT_BREACH'}<=set(rejected['violations'])
            assert client.post('/api/v1/paper-limit-check',headers=headers,json={**request,'estimated_cost_usd':'0.00'}).status_code==400
            assert client.post('/api/v1/paper-limit-check',headers=headers,json={**request,'expected_rules_id':'stale'}).status_code==409
            latest=client.get('/api/v1/paper-source-review',headers=headers)
            assert latest.status_code==200
    with closing(connect(str(path))) as db:
        after=status(db)
        assert before['snapshot']==after['snapshot']
        for receipt in (passed,rejected):
            payload=json.loads(db.execute('SELECT payload FROM paper_limit_checks WHERE id=?',(receipt['id'],)).fetchone()[0])
            assert digest(payload)==receipt['id'] and not payload['decision_eligible']
        assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
    return dict(schema_version='0.20',status='PASS',asof=stamp,account_id=before['account_id'],
                policy_id=before['policy']['id'],snapshot_id=before['snapshot']['id'],rules_id=rules['id'],
                http_auth_enforced=True,cost_model_enforced=True,stress_limit_enforced=True,
                caller_cost_override_rejected=True,stale_rule_rejected=True,
                validation_receipt_ids=[passed['id'],rejected['id']],receipt_readback=True,
                repeat_idempotent=True,account_unchanged=True,
                source_review_status=latest.json()['status'],
                scope='Private approved opening account; allocation validation only',
                qualified_recommendation_generated=False,execution_authorized=False)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--db',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();report=run(args.db.resolve())
    args.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))

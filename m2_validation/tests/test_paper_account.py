import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient

import app
from engine import connect
from paper_account import install,status,check_limits,ConflictError,IntegrityError
from validation.paper_fixture import fixture_config

T='2026-12-16T10:00:00+00:00'
LATER='2026-12-16T11:00:00+00:00'

class PaperTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'paper.sqlite'
        self.db=connect(self.path);self.addCleanup(self.db.close)
        self.config=fixture_config(T)
        self.state=install(self.db,self.config,recorded_at=T)

    def request(self,weights=None):
        weights=weights or {'CASH':'90','XNGS:AAPL':'10'}
        return dict(account_id='PAPER-001',expected_policy_id=self.state['policy']['id'],
                    expected_snapshot_id=self.state['snapshot']['id'],asof=T,deadline=LATER,
                    target_weights=weights,
                    instrument_metadata={k:dict(sector='XLK',asset_type='COMMON_STOCK',listing_country='US') for k in weights if k!='CASH'},
                    estimated_cost_usd='5.00')

    def check(self,q=None):return check_limits(self.db,q or self.request(),clock=LATER)

    def test_opening_balance_and_idempotent_reopen(self):
        again=install(self.db,self.config,recorded_at=T)
        self.assertEqual(again,self.state)
        with connect(self.path) as reopened:
            s=status(reopened,asof=T)
            self.assertEqual(s['snapshot']['cash'],'100000.00')
            self.assertEqual(s['snapshot']['positions'],[])
            self.assertEqual(s['snapshot']['weights'],{'CASH':'100'})
            self.assertFalse(s['decision_eligible']);self.assertFalse(s['execution_authorized'])

    def test_get_absent_schema_is_nonmutating(self):
        db=connect(':memory:')
        try:
            self.assertEqual(status(db,asof=T)['status'],'NOT_CONFIGURED')
            self.assertEqual(db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0],0)
        finally:db.close()

    def test_limit_check_persists_without_changing_account(self):
        before=self.state['snapshot'];r=self.check()
        self.assertEqual(r['constraint_status'],'PASS')
        self.assertEqual(r['estimated_post_cost_nav'],'99995.00')
        self.assertEqual(r['target_values']['XNGS:AAPL'],'9999.50')
        self.assertFalse(r['decision_eligible']);self.assertFalse(r['execution_authorized'])
        self.assertFalse(r['changes_account'])
        self.assertIn('VALIDATED_PRICES_AND_ADJUSTMENTS',r['missing_gates'])
        self.assertEqual(status(self.db,asof=T)['snapshot'],before)
        self.assertEqual(self.check()['id'],r['id'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM paper_limit_checks').fetchone()[0],1)
        with connect(self.path) as db:
            self.assertEqual(json.loads(db.execute('SELECT payload FROM paper_limit_checks').fetchone()[0])['policy_id'],self.state['policy']['id'])

    def test_position_cap_cannot_be_overridden(self):
        q=self.request({'CASH':'89.999999','XNGS:AAPL':'10.000001'})
        self.assertIn('POSITION_CAP_BREACH',self.check(q)['violations'])
        q['limits']={'max_position_percent':99}
        self.assertRaises(ValueError,self.check,q)

    def test_sector_cap_across_three_stocks(self):
        q=self.request({'CASH':'70','XNGS:AAPL':'10','XNGS:MSFT':'10','XNGS:NVDA':'10'})
        r=self.check(q)
        self.assertIn('SECTOR_CAP_BREACH',r['violations'])
        self.assertEqual(r['sector_weights']['XLK'],'30')
        q['target_weights'].update({'CASH':'75','XNGS:NVDA':'5'})
        self.assertEqual(self.check(q)['constraint_status'],'PASS')

    def test_cash_floor(self):
        q=self.request({'CASH':'9','XNGS:AAPL':'91'})
        self.assertIn('CASH_FLOOR_BREACH',self.check(q)['violations'])

    def test_leverage_negative_and_invalid_sum_rejected(self):
        for weights in ({'CASH':'-10','XNGS:AAPL':'110'},{'CASH':'100','XNGS:AAPL':'10'}):
            with self.subTest(weights=weights):self.assertRaises(ValueError,self.check,self.request(weights))

    def test_missing_or_unapproved_instrument_metadata(self):
        q=self.request();q['instrument_metadata']={}
        self.assertRaises(ValueError,self.check,q)
        for key,value in [('asset_type','OPTION'),('asset_type','ETF'),('listing_country','CA'),('sector','UNKNOWN')]:
            q=self.request();q['instrument_metadata']['XNGS:AAPL'][key]=value
            with self.subTest(key=key,value=value):self.assertEqual(self.check(q)['constraint_status'],'FAIL')

    def test_unknown_cost_is_not_zero(self):
        q=self.request();q['estimated_cost_usd']=None
        r=self.check(q)
        self.assertIn('MISSING_COST_ESTIMATE',r['violations'])
        self.assertIsNone(r['target_values'])

    def test_invalid_money_rejected(self):
        for value in ['NaN','Infinity','-1','100000.00','0.001',True,1.1]:
            q=self.request();q['estimated_cost_usd']=value
            with self.subTest(value=value):self.assertRaises((ValueError,ArithmeticError),self.check,q)

    def test_horizon_and_asof_enforced(self):
        for key,value in [('deadline','2027-03-17T10:00:01Z'),('deadline','2026-12-15T00:00:00Z'),('asof','2026-12-16T12:00:00Z')]:
            q=self.request();q[key]=value
            with self.subTest(key=key):self.assertRaises(ValueError,self.check,q)

    def test_stale_ids_are_conflicts(self):
        for key in ('expected_policy_id','expected_snapshot_id'):
            q=self.request();q[key]='stale'
            with self.subTest(key=key):self.assertRaises(ConflictError,self.check,q)
        self.assertEqual(self.db.execute('SELECT count(*) FROM paper_limit_checks').fetchone()[0],0)

    def test_new_version_preserves_origin_and_invalidates_old_check(self):
        cfg=copy.deepcopy(self.config)
        cfg.update(version=2,previous_policy_id=self.state['policy']['id'],effective_at=LATER)
        cfg['settings']['max_position_percent']='8'
        updated=install(self.db,cfg,recorded_at=LATER)
        self.assertEqual(updated['snapshot'],self.state['snapshot'])
        self.assertRaises(ConflictError,self.check)
        q=self.request();q.update(expected_policy_id=updated['policy']['id'],asof=LATER,deadline=LATER)
        self.assertIn('POSITION_CAP_BREACH',self.check(q)['violations'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM paper_policies').fetchone()[0],2)

    def test_unapproved_or_conflicting_configuration_rejected(self):
        for change in ('approval','version','cash','future'):
            cfg=copy.deepcopy(self.config)
            if change=='approval':cfg['approval']['scope']='LIVE_TRADES'
            if change=='version':cfg['settings']['max_position_percent']='20'
            if change=='cash':cfg['settings']['initial_cash']='200000.00'
            if change=='future':cfg['effective_at']=LATER
            with self.subTest(change=change):self.assertRaises(ValueError,install,self.db,cfg,T)

    def test_corrupt_policy_fails_closed(self):
        self.db.execute("UPDATE paper_policies SET payload=replace(payload,'100000.00','200000.00')");self.db.commit()
        self.assertRaises(IntegrityError,status,self.db,'PAPER-001',T)

    def test_http_auth_conflict_and_readback(self):
        from engine import iso
        q=self.request();q['asof']=LATER;q['deadline']=LATER
        token='synthetic-token-01234567890123456789'
        with patch.object(app,'DB',self.path),patch('paper_account.now',return_value=iso(LATER)),patch.dict(os.environ,{'M2_API_TOKEN':token,'M2_READ_DATABASE_URL':'','M2_ALLOWED_HOSTS':'localhost'}):
            c=TestClient(app.app,base_url='http://localhost',client=('127.0.0.1',50000))
            self.assertEqual(c.get('/api/v1/paper-account').status_code,401)
            headers={'Authorization':'Bearer '+token}
            self.assertEqual(c.get('/api/v1/paper-account',headers=headers).json()['snapshot']['cash'],'100000.00')
            response=c.post('/api/v1/paper-limit-check',json=q,headers=headers)
            self.assertEqual(response.status_code,200,response.text)
            self.assertFalse(response.json()['changes_account'])
            q['expected_policy_id']='old'
            self.assertEqual(c.post('/api/v1/paper-limit-check',json=q,headers=headers).status_code,409)
            self.assertEqual(c.post('/api/v1/paper-account',json={},headers=headers).status_code,405)

    def test_hosted_fixture_backend_cannot_host_paper_account(self):
        with patch.dict(os.environ,{'M2_API_TOKEN':'','M2_READ_DATABASE_URL':'configured','M2_ALLOWED_HOSTS':'localhost'}):
            c=TestClient(app.app,base_url='http://localhost',client=('127.0.0.1',50000))
            self.assertEqual(c.get('/api/v1/paper-account').status_code,503)
            self.assertEqual(c.post('/api/v1/paper-limit-check',json=self.request()).status_code,503)

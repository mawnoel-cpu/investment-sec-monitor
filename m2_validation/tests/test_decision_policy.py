import copy
import json
import unittest
from decimal import Decimal
from engine import connect
from paper_account import install as install_account,status,check_limits,ConflictError,IntegrityError
from decision_policy import install,model_cost,next_window,constraints,RULES
from validation.paper_fixture import fixture_config
from validation.rules_fixture import fixture_rules

T='2026-12-17T12:00:00+00:00'
LATER='2026-12-17T13:00:00+00:00'


class DecisionRulesTests(unittest.TestCase):
    def setUp(self):
        self.db=connect(':memory:');self.addCleanup(self.db.close)
        self.account=install_account(self.db,fixture_config(T),recorded_at=T)
        self.config=fixture_rules(self.account['policy']['id'],T)
        self.rules=install(self.db,self.config,T)

    def request(self,weights=None):
        weights=weights or {'XNGS:AAPL':'10','CASH':'90'}
        return dict(account_id='PAPER-001',expected_policy_id=self.account['policy']['id'],
                    expected_snapshot_id=self.account['snapshot']['id'],expected_rules_id=self.rules['id'],
                    asof=T,deadline=next_window(T)['expires_at'],target_weights=weights,
                    instrument_metadata={k:dict(sector='XLK',asset_type='COMMON_STOCK',listing_country='US') for k in weights if k!='CASH'},
                    estimated_cost_usd=None)

    def test_record_idempotence_and_account_preservation(self):
        self.assertEqual(install(self.db,self.config,T),self.rules)
        result=status(self.db,asof=T)
        self.assertEqual(result['snapshot'],self.account['snapshot'])
        self.assertEqual(result['decision_rules']['status'],'ACTIVE')
        self.assertNotIn('APPROVED_COST_AND_LIQUIDITY_POLICY',result['missing_gates'])
        self.assertIn('VALIDATED_PRICES_AND_ADJUSTMENTS',result['missing_gates'])

    def test_authority_conflict_and_changes_rejected(self):
        for key,value in [('authority','USER'),('scope','LIVE_TRADING')]:
            cfg=copy.deepcopy(self.config);cfg['approval'][key]=value
            self.assertRaises(ValueError,install,self.db,cfg,T)
        cfg=copy.deepcopy(self.config);cfg['rules']['cost_per_side_percent']='0'
        self.assertRaises(ValueError,install,self.db,cfg,T)

    def test_future_rules_and_stale_starter(self):
        cfg=copy.deepcopy(self.config);cfg['effective_at']=LATER
        self.assertRaises(ValueError,install,self.db,cfg,T)
        cfg=copy.deepcopy(self.config);cfg['starter_policy_id']='stale'
        self.assertRaises(ValueError,install,self.db,cfg,T)

    def test_cost_uses_post_cost_nav_and_sensitivity(self):
        r=check_limits(self.db,self.request(),clock=T)
        self.assertEqual(r['constraint_status'],'PASS')
        self.assertEqual(r['approved_rule_checks']['cost_usd'],'10.00')
        self.assertEqual(r['approved_rule_checks']['sensitivity_cost_usd'],'24.99')
        self.assertEqual(r['estimated_post_cost_nav'],'99990.00')
        self.assertFalse(r['decision_eligible'])
        self.assertEqual(model_cost('100000',{'A':'20','CASH':'80'},'.10'),Decimal('20.00'))

    def test_caller_cannot_override_cost_or_rule_id(self):
        q=self.request();q['estimated_cost_usd']='0.00'
        self.assertRaises(ValueError,check_limits,self.db,q,T)
        q=self.request();q['expected_rules_id']='stale'
        self.assertRaises(ConflictError,check_limits,self.db,q,T)
        q=self.request();del q['expected_rules_id']
        self.assertRaises(ConflictError,check_limits,self.db,q,T)

    def test_stress_binds_in_addition_to_cash_floor(self):
        q=self.request({'XNGS:AAPL':'90','CASH':'10'})
        r=check_limits(self.db,q,clock=T)
        self.assertIn('ACCOUNT_STRESS_LIMIT_BREACH',r['violations'])
        self.assertEqual(r['approved_rule_checks']['stress_loss_percent'],'27.0')

    def test_deadline_holidays_and_same_day_before_open(self):
        self.assertEqual(next_window(T)['session'],'2026-12-17')
        self.assertEqual(next_window('2026-12-17T16:00:00Z')['session'],'2026-12-18')
        self.assertEqual(next_window('2026-12-24T22:00:00Z')['session'],'2026-12-28')
        q=self.request();q['deadline']=LATER
        self.assertRaises(ValueError,check_limits,self.db,q,T)

    def test_corruption_and_policy_change_close_gate(self):
        cfg=fixture_config(T);cfg.update(version=2,previous_policy_id=self.account['policy']['id'],effective_at=LATER)
        cfg['settings']['max_position_percent']='8'
        install_account(self.db,cfg,recorded_at=LATER)
        self.assertEqual(status(self.db,asof=LATER)['decision_rules']['status'],'REAPPROVAL_REQUIRED')
        self.assertRaises(ConflictError,check_limits,self.db,self.request(),LATER)
        self.db.execute("UPDATE paper_decision_policies SET payload=replace(payload,'0.10','0.00')");self.db.commit()
        self.assertRaises(IntegrityError,status,self.db,'PAPER-001',LATER)

    def test_drawdown_is_only_claimed_for_opening_account(self):
        r=constraints(self.account['snapshot'],{'XNGS:AAPL':'10','CASH':'90'},RULES)
        self.assertEqual(r['drawdown_percent'],'0')
        modified=copy.deepcopy(self.account['snapshot']);modified['positions']=[{'instrument':'AAPL'}]
        self.assertRaises(ValueError,constraints,modified,{'CASH':'100'},RULES)

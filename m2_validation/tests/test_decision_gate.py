import unittest
from decision_gate import review
class TestDecisionGate(unittest.TestCase):
 def setUp(self):
  self.t='2026-12-15T20:00:00Z';self.a=dict(mode='FIXTURE',decision_eligible=False,asof=self.t,ranked=[dict(instrument='B')],blocked=[]);self.p=dict(mode='FIXTURE',asof=self.t,weights={'A':20,'CASH':80});self.q=dict(weights={'A':10,'B':10,'CASH':80},earliest_execution=self.t,deadline='2026-12-16T20:00:00Z',**{k:'fixture rationale' for k in ('thesis','alternative','opportunity_cost','trigger','counterargument','invalidation')});self.l=dict(max_position_percent=25,min_cash_percent=10,max_turnover_percent=20)
 def run_review(self):return review(self.a,self.p,self.q,self.l,self.t)
 def test_rotation(self):
  r=self.run_review();self.assertEqual(r['proposed_action'],'ROTATION');self.assertEqual(r['funding'],{'A':'10'});self.assertFalse(r['execution_authorized'])
 def test_hold(self):
  self.q['weights']=self.p['weights'];self.assertEqual(self.run_review()['outcome'],'HOLD')
 def test_limits(self):
  self.l['max_position_percent']=9;self.assertRaises(ValueError,self.run_review)
 def test_unranked(self):
  self.a['ranked']=[];self.assertRaises(ValueError,self.run_review)
 def test_live(self):
  self.a['mode']='SOURCE';self.assertRaises(ValueError,self.run_review)
 def test_dates(self):
  self.q['deadline']='2026-12-14T20:00:00Z';self.assertRaises(ValueError,self.run_review)
 def test_cash(self):
  self.q['weights']['CASH']=79;self.assertRaises(ValueError,self.run_review)
 def test_turnover(self):
  self.l['max_turnover_percent']=5;self.assertRaises(ValueError,self.run_review)

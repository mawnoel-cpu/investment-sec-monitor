import unittest
from unittest.mock import MagicMock,patch
from validation.build_financial_analysis import analyse
class FinancialAnalysisTests(unittest.TestCase):
 def test_missing_originals_blocks_without_invention(self):
  db=MagicMock()
  db.execute.return_value=[]
  packet={'asof':'2026-12-18T20:00:00+00:00','price_run':{'id':'run'}}
  report=analyse(db,packet)
  self.assertEqual(report['status'],'PARTIAL')
  self.assertEqual(len(report['companies']),4)
  self.assertTrue(all(x['status']=='BLOCKED' for x in report['companies'].values()))
  self.assertFalse(report['decision_eligible'])
  self.assertFalse(report['execution_authorized'])
  xom=report['companies']['XNYS:XOM']
  self.assertEqual(xom['required_reconciliation']['predecessor_cik'],'0000034088')
  self.assertEqual(xom['required_reconciliation']['successor_cik'],'0002115436')
  self.assertEqual(xom['required_reconciliation']['effective_date'],'2026-07-01')
  self.assertEqual(xom['status'],'BLOCKED')
 def test_capex_alias_and_annual_metric_contract(self):
  from sec_adapter import TAGS
  import inspect
  from valuation import annual_valuation,trailing_valuation
  self.assertIn('PaymentsToAcquireProductiveAssets',TAGS)
  self.assertIn("capex=tags.get('PaymentsToAcquirePropertyPlantAndEquipment')",inspect.getsource(annual_valuation))
  self.assertIn("'PaymentsToAcquireProductiveAssets'",inspect.getsource(trailing_valuation))
 def test_no_future_filing_accepted(self):
  db=MagicMock()
  filing={'form':'10-K','filed':'2026-12-19','report_period':'2026-09-30','accession':'future'}
  db.execute.return_value=[(__import__('json').dumps(filing),)]
  packet={'asof':'2026-12-18T20:00:00+00:00','price_run':{'id':'run'}}
  report=analyse(db,packet)
  self.assertTrue(all(x['status']=='BLOCKED' for x in report['companies'].values()))
if __name__=='__main__':unittest.main()

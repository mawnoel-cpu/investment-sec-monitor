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
class TrailingAccountingTests(unittest.TestCase):
 def setUp(self):
  self.annual={'form':'10-K','report_period':'2025-12-31'}
  self.latest={'form':'10-Q','report_period':'2026-09-30'}
  def facts(start,end,eps,ocf,capex):
   return [dict(tag=tag,unit=unit,start=start,end=end,value=str(value)) for tag,unit,value in (
    ('EarningsPerShareDiluted','USD/shares',eps),
    ('NetCashProvidedByUsedInOperatingActivities','USD',ocf),
    ('PaymentsToAcquireProductiveAssets','USD',capex),
    ('WeightedAverageNumberOfDilutedSharesOutstanding','shares',10))]
  self.annual_facts=facts('2025-01-01','2025-12-31',4,200,80)
  self.latest_facts=facts('2026-01-01','2026-09-30',3,180,60)+facts('2025-01-01','2025-09-30',2,130,40)
 def calculate(self,annual_cik='0000034088'):
  from valuation import trailing_valuation
  with patch('filing_verification.verified_facts',side_effect=[(self.annual,self.annual_facts,'annual-review'),(self.latest,self.latest_facts,'quarter-review')]) as verified, \
       patch('valuation.annual_valuation',return_value={'raw_close':'100','period_start':'2025-01-01'}) as annual_price:
   result=trailing_valuation(None,'0002115436','annual','quarter','prices','XNYS:XOM','2026-12-18T20:00:00+00:00',annual_cik=annual_cik)
  self.assertEqual(verified.call_args_list[0].args[1],annual_cik)
  self.assertEqual(verified.call_args_list[1].args[1],'0002115436')
  self.assertEqual(annual_price.call_args.args[1],annual_cik)
  return result
 def test_verified_predecessor_and_successor_use_comparable_ytd_math(self):
  result=self.calculate()
  self.assertEqual(result['metrics'],{'ttm_pe_proxy':'20','ttm_earnings_yield_percent':'5.00','ttm_fcf_yield_proxy_percent':'15.00'})
  self.assertEqual(result['ttm_values']['PaymentsToAcquirePropertyPlantAndEquipment'],'100')
  self.assertEqual(result['review_ids'],['annual-review','quarter-review'])
 def test_missing_prior_year_comparison_cannot_be_assessed(self):
  self.latest_facts=[f for f in self.latest_facts if f['end']!='2025-09-30']
  with self.assertRaisesRegex(ValueError,'Comparable prior YTD required'):self.calculate()
 def test_missing_current_capex_cannot_be_assessed(self):
  self.latest_facts=[f for f in self.latest_facts if not (f['tag']=='PaymentsToAcquireProductiveAssets' and f['end']=='2026-09-30')]
  with self.assertRaisesRegex(ValueError,'capital_expenditure'):self.calculate()
 def test_unrelated_registrant_cannot_supply_annual_data(self):
  with self.assertRaisesRegex(ValueError,'Unapproved cross-registrant'):self.calculate('0000320193')
 def test_successor_period_before_lineage_boundary_is_rejected(self):
  self.latest['report_period']='2026-06-30'
  with self.assertRaisesRegex(ValueError,'boundary mismatch'):self.calculate()

if __name__=='__main__':unittest.main()

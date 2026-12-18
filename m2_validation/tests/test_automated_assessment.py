import unittest
from validation.assess_qualification import assess
class AssessmentTests(unittest.TestCase):
 def queue(self):
  return {'mode':'SOURCE_QUALIFICATION_QUEUE','source_packet_id':'abc',
          'source_asof':'2026-12-18T20:00:00Z','source_failures':[],
          'issuer_document_deltas':{'XNGS:AAPL':{'missing_reviewed_accessions':[],
           'changed_reviewed_accessions':[],'new_unreviewed_accessions':[]}},
          'independent_reference_gaps':{'XNGS:AAPL':{'missing_completed_sessions':[]}},
          'prior_review_superseded':True}
 def test_no_changes_cannot_renew_investment_decision(self):
  r=assess(self.queue())
  self.assertEqual(r['outcome'],'CONDITIONAL')
  self.assertFalse(r['fresh_investment_recommendation'])
  self.assertFalse(r['execution_authorized'])
  self.assertIn('PRIOR_DECISION_SUPERSEDED',r['unresolved_conditions'])
 def test_source_failure_rejects_publication(self):
  q=self.queue();q['source_failures']=['price_run:INCOMPLETE']
  r=assess(q)
  self.assertEqual(r['outcome'],'REJECT')
  self.assertFalse(r['investment_decision_eligible'])
 def test_new_filing_blocks_without_fake_recommendation(self):
  q=self.queue();q['issuer_document_deltas']['XNGS:AAPL']['new_unreviewed_accessions']=['filing']
  r=assess(q)
  self.assertEqual(r['changed_issuers'],['XNGS:AAPL'])
  self.assertIn('ISSUER_FILINGS_NEED_MATERIALITY_REVIEW',r['unresolved_conditions'])
if __name__=='__main__':unittest.main()

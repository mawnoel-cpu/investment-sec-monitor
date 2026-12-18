import unittest
from unittest.mock import patch
from validation.prepare_qualification import prepare

class QualificationQueueTests(unittest.TestCase):
    def setUp(self):
        self.packet={'asof':'2026-12-18T20:00:00+00:00',
          'sec_run':{'status':'COMPLETE'},'price_run':{'status':'COMPLETE'},'review_errors':[],
          'documents':[{'ticker':'AAPL','accession':'old','document_sha256':'changed'},
                       {'ticker':'AAPL','accession':'new','document_sha256':'newhash'}]}
        self.inputs={'request':{'asof':'2026-12-18T12:00:00+00:00'},
          'memo':{'companies':{'XNGS:AAPL':{'reviewed_documents':{'old':'original','absent':'hash'}}}},
          'references':[{'instrument':'XNGS:AAPL','records':{'2026-12-16':{}},
                         'captured_at':'2026-12-17T10:00:00+00:00'}]}
    @patch('validation.prepare_qualification.provider_ready_sessions',
           return_value=['2026-12-16','2026-12-17'])
    def test_new_collection_requires_real_review(self,_):
        q=prepare(self.packet,self.inputs)
        self.assertTrue(q['prior_review_superseded'])
        self.assertEqual(q['status'],'REVIEW_REQUIRED')
        self.assertFalse(q['decision_eligible'])
        self.assertFalse(q['execution_authorized'])
        self.assertEqual(q['issuer_document_deltas']['XNGS:AAPL']['new_unreviewed_accessions'],['new'])
        self.assertEqual(q['issuer_document_deltas']['XNGS:AAPL']['changed_reviewed_accessions'],['old'])
        self.assertEqual(q['issuer_document_deltas']['XNGS:AAPL']['missing_reviewed_accessions'],['absent'])
        self.assertEqual(q['independent_reference_gaps']['XNGS:AAPL']['missing_completed_sessions'],['2026-12-17'])
    def test_incomplete_source_is_explicitly_blocked(self):
        self.packet['price_run']['status']='PARTIAL'
        self.packet['review_errors']=[{'stage':'original'}]
        with patch('validation.prepare_qualification.provider_ready_sessions',return_value=[]):
            q=prepare(self.packet,self.inputs)
        self.assertEqual(q['status'],'SOURCE_REPAIR_REQUIRED')
        self.assertIn('price_run:INCOMPLETE',q['source_failures'])
        self.assertIn('ORIGINAL_DOCUMENT_REVIEW_ERRORS',q['source_failures'])
        self.assertFalse(q['decision_eligible'])

    def test_no_references_does_not_authorize(self):
        self.inputs['references']=[]
        with patch('validation.prepare_qualification.provider_ready_sessions'):
            q=prepare(self.packet,self.inputs)
        self.assertFalse(q['decision_eligible'])

if __name__=='__main__':unittest.main()

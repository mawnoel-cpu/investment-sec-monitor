"""FT evidence remains traceable research context, never an M2 trade signal."""
import json
import unittest
from engine import connect,canonical,digest
from gmail_adapter import init_gmail,research_context

class HistoricalResearchBridgeTests(unittest.TestCase):
    def setUp(self):
        self.db=connect(':memory:')
        init_gmail(self.db)
        self.addCleanup(self.db.close)
        self.item=dict(evidence_id='GMAIL.abcdef1234',topic='AAPL',observed_date='2026-11-01',
            source_url='https://example.org/original',publisher='Example',title='Sample',
            research_summary='Historical observation',counterpoint='Possible revision',
            legacy_quality='Qualified',calibration_at_import='0.8',limitations=['Not reverified'],
            decision_eligible=False,decision_weight='0')
        self.db.execute("INSERT INTO gmail_import_runs VALUES(?,?,?,?)",('test','ARCHIVE','COMPLETE','{}'))
        self.db.execute("INSERT INTO gmail_research VALUES(?,?,?,?,?,?,?)",
            ('ARCHIVE',self.item['evidence_id'],'abcdef1234','unique',digest(self.item),canonical(self.item),'test'))
        self.db.commit()

    def test_historical_handoff_is_bounded_and_non_authorizing(self):
        result=research_context(self.db,ticker='AAPL')
        self.assertEqual(result['count'],1)
        self.assertFalse(result['decision_eligible'])
        self.assertEqual(result['decision_weight'],'0')
        self.assertFalse(result['execution_authorized'])
        self.assertEqual(result['records'][0]['calibration_at_import'],'0.8')
        self.assertEqual(research_context(self.db,ticker='MSFT')['count'],0)

    def test_tampered_and_promoted_records_fail_closed(self):
        self.db.execute("UPDATE gmail_research SET payload='{}'")
        self.assertRaises(ValueError,research_context,self.db)
        self.db.execute("UPDATE gmail_research SET payload=?,sha=?",
            (canonical({**self.item,'decision_eligible':True}),digest({**self.item,'decision_eligible':True})))
        self.assertRaises(ValueError,research_context,self.db)

    def test_invalid_bounds_rejected(self):
        for n in (0,101,True):
            self.assertRaises(ValueError,research_context,self.db,limit=n)

if __name__=='__main__':
    unittest.main()

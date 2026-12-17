"""The free-plan test path must not open an unapproved persistent archive."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import connect
from price_adapter import collect, init_prices, require_memory_only
from test_price_adapter import A, B, START, END, STAMP, Feed


class TransientPrices(unittest.TestCase):
    def test_full_adapter_and_repeat_in_memory(self):
        with connect(':memory:') as db:
            self.addCleanup(db.close)
            init_prices(db)
            with patch('price_adapter.TwelveData', return_value=Feed()):
                first=collect(db,[A,B],START,END,clock=lambda:STAMP,transient=True)
                second=collect(db,[A,B],START,END,clock=lambda:STAMP,transient=True)
            self.assertEqual(first['status'],'COMPLETE')
            self.assertEqual(second['status'],'COMPLETE')
            self.assertEqual(sum(r['new_bars'] for r in second['results']),0)
            self.assertEqual(first['storage_scope'],'TRANSIENT_MEMORY_ONLY')
            self.assertFalse(first['permanent_storage_authorized'])
            self.assertFalse(first['display_authorized'])
            self.assertFalse(first['decision_eligible'])
            self.assertEqual(db.execute('PRAGMA temp_store').fetchone()[0],2)
            self.assertNotIn('close',json.dumps(first))

    def test_file_database_rejected_before_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=connect(Path(tmp)/'prices.sqlite')
            self.addCleanup(db.close)
            init_prices(db)
            with patch('price_adapter.TwelveData') as transport:
                with self.assertRaises(ValueError):
                    collect(db,[A],START,END,clock=lambda:STAMP,transient=True)
                transport.assert_not_called()
            self.assertEqual(db.execute('SELECT count(*) FROM price_runs').fetchone()[0],0)

    def test_unnamed_temporary_file_is_not_memory(self):
        db=sqlite3.connect('')
        self.addCleanup(db.close)
        self.assertEqual(db.execute('PRAGMA database_list').fetchone()[2],'')
        self.assertRaises(ValueError,require_memory_only,db)

    def test_attached_database_rejected(self):
        db=connect(':memory:')
        self.addCleanup(db.close)
        db.execute("ATTACH DATABASE ':memory:' AS extra")
        self.assertRaises(ValueError,require_memory_only,db)

    def test_source_transport_cannot_be_injected(self):
        db=connect(':memory:')
        self.addCleanup(db.close)
        init_prices(db)
        with self.assertRaises(ValueError):
            collect(db,[A],START,END,clock=lambda:STAMP,transient=True,client=Feed())

    def test_fixture_cannot_claim_transient_source_validation(self):
        db=connect(':memory:')
        self.addCleanup(db.close)
        init_prices(db)
        with self.assertRaises(ValueError):
            collect(db,[A],START,END,clock=lambda:STAMP,transient=True,mode='FIXTURE',client=Feed())

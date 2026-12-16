import copy
import json
import unittest
from unittest.mock import patch
from engine import digest, canonical
from source_research import summarize, connection_options

ASOF = '2026-12-15T22:00:00Z'
CAPTURED = '2026-12-15T20:00:00Z'


class DB:
    def __init__(self, coverage=None, rows=None):
        self.rows = [coverage or [], rows or []]
        self.calls = []
    def execute(self, query, params=()):
        self.calls.append((query, params)); return self
    def fetchall(self):
        return self.rows.pop(0)


def row(series, value, observed='2026-12-11', captured=CAPTURED, **overrides):
    record = dict(source='FRED', series=series, value=str(value), unit='Percent', measure='Observation',
                  decision_eligible=False, observed_date=observed, public_available_at=None,
                  source_url='https://fred.stlouisfed.org/series/' + series)
    record.update(overrides)
    identity = f'FRED:{series}:{observed}:Observation'
    batch = dict(collected_at=captured, records={identity:record})
    return (identity, digest(record), canonical(record), digest(batch), digest(batch), canonical(batch))


class TestSource(unittest.TestCase):
    def test_empty_and_missing_issuers_are_explicit(self):
        result = summarize(DB(), ASOF)
        self.assertEqual(result['data_status'], 'FAILED')
        self.assertEqual(len(result['coverage']), 16)
        self.assertTrue(all(r['status']=='MISSING_FILINGS' for r in result['coverage']))
        self.assertIsNone(result['curve_spread_pp'])
        self.assertFalse(result['decision_eligible'])

    def test_history_is_not_current_fact_coverage(self):
        result = summarize(DB([('DUK',14,100,'a','2026-09-30',0)]), ASOF)
        duk = next(r for r in result['coverage'] if r['ticker']=='DUK')
        self.assertEqual(duk['status'], 'MISSING_CURRENT_FACTS')
        self.assertEqual(duk['facts'], 100)
        self.assertEqual(duk['latest_filing_facts'], 0)

    def test_ambiguous_ticker_is_not_silently_merged(self):
        with self.assertRaises(ValueError):
            summarize(DB([('XOM',1,1,'a','2026-09-30',1),('XOM',1,1,'b','2026-09-30',1)]),ASOF)

    def test_aligned_curve_uses_exact_decimals(self):
        result = summarize(DB(rows=[row('DGS2','4.74'),row('DGS10','4.88')]), ASOF)
        self.assertEqual(result['curve_spread_pp'],'0.14')
        self.assertEqual(result['macro']['DGS2']['freshness'],'UNCONFIGURED')
        self.assertFalse(result['replay_eligible'])
        self.assertFalse(result['execution_authorized'])

    def test_unaligned_dates_do_not_produce_curve(self):
        result = summarize(DB(rows=[row('DGS2',3),row('DGS10',4,'2026-12-10')]), ASOF)
        self.assertIsNone(result['curve_spread_pp'])

    def test_future_ingestion_excluded_even_for_old_observation(self):
        result = summarize(DB(rows=[row('DGS2',3,captured='2026-12-16T10:00:00Z')]), ASOF)
        self.assertEqual(result['macro'],{})
        self.assertEqual(result['excluded_after_cutoff'],1)

    def test_future_corruption_does_not_change_earlier_summary(self):
        bad=list(row('DGS2',4,captured='2026-12-16T20:00:00Z'));bad[4]='bad'
        result=summarize(DB(rows=[row('DGS2',3),tuple(bad)]),ASOF)
        self.assertEqual(result['macro']['DGS2']['value'],'3')
        self.assertEqual(result['quarantined_series'],[])

    def test_same_date_later_received_revision_is_separate(self):
        a = row('DGS2',3,captured='2026-12-14T10:00:00Z')
        b = row('DGS2',4)
        self.assertEqual(summarize(DB(rows=[a,b]),ASOF)['macro']['DGS2']['value'],'4')
        early = summarize(DB(rows=[a,b]),'2026-12-14T20:00:00Z')
        self.assertEqual(early['macro']['DGS2']['value'],'3')

    def test_conflicting_latest_does_not_hide_other_series(self):
        result = summarize(DB(rows=[row('DGS2',3),row('DGS2',4),row('DFII10',2)]),ASOF)
        self.assertEqual(result['quarantined_series'],['DGS2'])
        self.assertNotIn('DGS2',result['macro'])
        self.assertIn('DFII10',result['macro'])

    def test_hash_corruption_quarantines_only_affected_series(self):
        bad = list(row('DGS2',3)); bad[4]='bad'
        result=summarize(DB(rows=[tuple(bad),row('DGS10',4)]),ASOF)
        self.assertEqual(result['quarantined_series'],['DGS2'])
        self.assertIn('DGS10',result['macro'])
        self.assertIsNone(result['curve_spread_pp'])

    def test_identity_or_snapshot_link_tampering_is_rejected(self):
        for index in (0,1):
            bad=list(row('DGS2',3)); bad[index]='changed'
            self.assertEqual(summarize(DB(rows=[tuple(bad)]),ASOF)['quarantined_series'],['DGS2'])

    def test_invalid_values_and_scope_never_display(self):
        for value,extra in [('NaN',{}),('Infinity',{}),('3',{'decision_eligible':True}),('3',{'unit':'Basis points'})]:
            self.assertNotIn('DGS2',summarize(DB(rows=[row('DGS2',value,**extra)]),ASOF)['macro'])

    def test_restricted_series_is_not_displayed(self):
        with self.assertRaises(ValueError):
            summarize(DB(rows=[row('BAMLH0A0HYM2',3)]),ASOF)

    def test_explicit_age_policy_and_unknown_availability(self):
        result=summarize(DB(rows=[row('DGS2',3)]),ASOF,{'DGS2':2})
        self.assertEqual(result['macro']['DGS2']['freshness'],'STALE')
        self.assertIsNone(result['macro']['DGS2']['public_available_at'])
        with self.assertRaises(ValueError): summarize(DB(),ASOF,{'DGS2':True})

    def test_cutoff_is_offset_aware_and_parameterized(self):
        db=DB();summarize(db,ASOF)
        self.assertEqual(len(db.calls[0][1]),2)
        self.assertNotIn(ASOF,db.calls[0][0])
        with self.assertRaises(ValueError):summarize(DB(),'2026-12-15T22:00:00')

    def test_row_budget_is_not_silently_truncated(self):
        with self.assertRaises(ValueError):summarize(DB(rows=[row('DGS2',3)]*2001),ASOF)

    def test_connection_role_and_tls_are_enforced(self):
        dsn='host=ep-example.us-east-2.aws.neon.tech user=m2_analytics_reader dbname=neondb password=synthetic sslmode=disable'
        options=connection_options(dsn)
        self.assertEqual(options['sslmode'],'verify-full')
        for bad in (dsn.replace('m2_analytics_reader','neondb_owner'),dsn+' options=-csearch_path=public',dsn.replace('neon.tech','neon.tech.attacker.invalid'),dsn+' port=5433'):
            with self.assertRaises(ValueError):connection_options(bad)

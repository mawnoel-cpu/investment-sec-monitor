"""Entire source path with mocked transports and explicitly synthetic accounts."""
import copy
import json
import unittest
from unittest.mock import patch
from engine import connect,canonical
from paper_account import install as account_install,status
from decision_policy import install as rules_install
from validation.paper_fixture import fixture_config
from validation.rules_fixture import fixture_rules
from price_adapter import init_prices,collect as prices
from sec_adapter import collect as sec
from filing_verification import init_reviews,verify_filing
from source_decision import review,latest
from test_price_adapter import Feed,A,B,START,END,STAMP
from test_sec_adapter import Fake,U,CIK,ACC
from test_filing_verification import document


class LiquidFeed(Feed):
    def fetch(self,query):
        response=super().fetch(query)
        for row in response['values']:row['volume']='1000000'
        return response


class Original:
    def get_filing(self,*args):return document()
    def close(self):pass


class SourceReviewTests(unittest.TestCase):
    def setUp(self):
        self.setup_sources(LiquidFeed())

    def setup_sources(self,feed):
        self.db=connect(':memory:');self.addCleanup(self.db.close)
        init_prices(self.db);init_reviews(self.db)
        with patch('price_adapter.TwelveData',return_value=feed):
            self.prices=prices(self.db,[A,B],START,END,clock=lambda:STAMP,transient=True)
        with patch('sec_adapter.SecClient',return_value=Fake()):
            self.sec=sec(self.db,U,'2026-10-01',clock=lambda:STAMP)
        with patch('filing_verification.SecClient',return_value=Original()):
            verify_filing(self.db,CIK,ACC,clock=lambda:STAMP)
        self.account=account_install(self.db,fixture_config(STAMP),recorded_at=STAMP)
        self.rules=rules_install(self.db,fixture_rules(self.account['policy']['id'],STAMP),STAMP)
        self.q=dict(account_id='PAPER-001',expected_policy_id=self.account['policy']['id'],
                    expected_snapshot_id=self.account['snapshot']['id'],expected_rules_id=self.rules['id'],
                    price_run_id=self.prices['id'],issuers={'XNGS:AAPL':CIK},
                    target_weights={'XNGS:AAPL':'10','CASH':'90'},
                    instrument_metadata={'XNGS:AAPL':dict(sector='XLK',asset_type='COMMON_STOCK',listing_country='US')},asof=STAMP)

    def test_conditional_is_source_backed_but_not_qualified(self):
        r=review(self.db,self.q,clock=STAMP)
        self.assertEqual(r['outcome'],'CONDITIONAL')
        self.assertEqual(r['constraints']['cost_usd'],'10.00')
        self.assertTrue(r['source_prices']['instruments'][0]['liquidity_pass'])
        self.assertEqual(r['source_issuers'][0]['matched_facts'],1)
        self.assertFalse(r['decision_eligible']);self.assertFalse(r['execution_authorized'])
        self.assertEqual(status(self.db,asof=STAMP)['snapshot'],self.account['snapshot'])
        self.assertNotIn('raw_close',json.dumps(r))
        self.assertEqual(self.db.execute('SELECT count(*) FROM decisions').fetchone()[0],0)

    def test_repeat_cannot_extend_expiry(self):
        first=review(self.db,self.q,clock=STAMP)
        later='2026-12-15T18:00:00+00:00'
        second=review(self.db,{**self.q,'asof':later},clock=later)
        self.assertEqual(first,second)
        self.assertEqual(self.db.execute('SELECT count(*) FROM paper_source_reviews').fetchone()[0],1)
        expired=latest(self.db,asof=first['window']['expires_at'])
        self.assertEqual(expired['status'],'EXPIRED');self.assertEqual(expired['current_outcome'],'REJECT')

    def test_low_liquidity_rejects_allocation(self):
        self.setup_sources(Feed())
        self.assertEqual(self.prices['status'],'COMPLETE')
        r=review(self.db,self.q,clock=STAMP)
        self.assertEqual(r['outcome'],'REJECT')
        self.assertIn('XNGS:AAPL:LIQUIDITY_MISSING_OR_BELOW_FLOOR',r['violations'])

    def test_revision_cannot_be_promoted_by_outer_run_status(self):
        with patch('price_adapter.TwelveData',return_value=Feed()):
            changed=prices(self.db,[A,B],START,END,clock=lambda:STAMP,transient=True)
        self.assertEqual(changed['status'],'PARTIAL')
        changed['status']='COMPLETE'
        self.db.execute('UPDATE price_runs SET status=?,payload=? WHERE id=?',('COMPLETE',canonical(changed),changed['id']));self.db.commit()
        self.assertRaises(ValueError,review,self.db,{**self.q,'price_run_id':changed['id']},STAMP)

    def test_missing_stale_and_corrupt_prices_cannot_pass(self):
        for q,clock in [({**self.q,'price_run_id':'missing'},STAMP),({**self.q,'asof':'2026-12-17T17:00:00Z'},'2026-12-17T17:00:00Z')]:
            self.assertRaises(ValueError,review,self.db,q,clock)
        self.db.execute("UPDATE price_snapshots SET sha256='bad'");self.db.commit()
        self.assertRaises(ValueError,review,self.db,self.q,STAMP)

    def test_mutated_original_facts_cannot_pass(self):
        self.db.execute("UPDATE sec_facts SET payload=replace(payload,'123','124')");self.db.commit()
        self.assertRaises(ValueError,review,self.db,self.q,STAMP)

    def test_stale_sec_cannot_pass(self):
        run=json.loads(self.db.execute('SELECT payload FROM sec_runs').fetchone()[0])
        run['completed_at']='2026-12-14T17:00:00Z'
        self.db.execute('UPDATE sec_runs SET payload=?',(canonical(run),));self.db.commit()
        self.assertRaises(ValueError,review,self.db,self.q,STAMP)

    def test_stale_configuration_is_rejected(self):
        from paper_account import ConflictError
        self.assertRaises(ConflictError,review,self.db,{**self.q,'expected_rules_id':'stale'},STAMP)

    def test_unapproved_request_fields_are_rejected(self):
        self.assertRaises(ValueError,review,self.db,{**self.q,'cost_per_side_percent':'0'},STAMP)

    def independent_references(self, volume_override=None, floor='50000000'):
        from price_verification import reference_from_csv
        refs=[]
        for q,p in self.db.execute('SELECT request,payload FROM price_snapshots'):
            req,data=json.loads(q),json.loads(p)
            if req['adjust']!='none':continue
            symbol=req['symbol'];lines=['Date,Close/Last,Volume,Open,High,Low']
            for row in data['values']:
                y,m,d=row['datetime'].split('-')
                volume=(volume_override or {}).get(symbol,row['volume'])
                lines.append(','.join([f'{m}/{d}/{y}',row['close'],volume,row['open'],row['high'],row['low']]))
            category='etf' if symbol=='SPY' else 'stocks'
            refs.append(reference_from_csv(('\n'.join(lines)+'\n').encode(),req['mic_code']+':'+symbol,
                f'https://www.nasdaq.com/market-activity/{category}/{symbol.lower()}/historical',STAMP,
                liquidity_floor_usd=floor))
        return refs

    def test_volume_difference_with_liquidity_supported_by_both_sources_is_warning(self):
        from price_verification import check_run
        checked=check_run(self.db,self.prices['id'],self.independent_references({'AAPL':'2000000'}),STAMP)
        self.assertEqual(checked['status'],'MISMATCH')
        self.assertEqual(checked['closing_price_status'],'VERIFIED')
        self.assertEqual(checked['liquidity_status'],'PASS')
        result=review(self.db,self.q,clock=STAMP)
        self.assertEqual(result['outcome'],'CONDITIONAL');self.assertEqual(result['violations'],[])
        self.assertTrue(result['warnings']);self.assertFalse(result['volume_signal_eligible'])
        self.assertFalse(result['decision_eligible'])
        self.assertEqual(result,review(self.db,self.q,clock=STAMP))

    def test_reference_liquidity_below_floor_still_rejects(self):
        from price_verification import check_run
        check_run(self.db,self.prices['id'],self.independent_references({'AAPL':'1000'}),STAMP)
        result=review(self.db,self.q,clock=STAMP)
        self.assertEqual(result['outcome'],'REJECT')
        self.assertIn('XNGS:AAPL:LIQUIDITY_NOT_ESTABLISHED_ACROSS_SOURCES',result['violations'])

    def test_reference_lower_threshold_cannot_replace_approved_floor(self):
        from price_verification import check_run
        check_run(self.db,self.prices['id'],self.independent_references({'AAPL':'1000'},floor='1'),STAMP)
        result=review(self.db,self.q,clock=STAMP)
        self.assertEqual(result['outcome'],'REJECT')
        self.assertIn('XNGS:AAPL:LIQUIDITY_NOT_ESTABLISHED_ACROSS_SOURCES',result['violations'])

    def test_benchmark_volume_cannot_block_price_only_comparison(self):
        from price_verification import check_run
        check_run(self.db,self.prices['id'],self.independent_references({'SPY':'1'}),STAMP)
        result=review(self.db,self.q,clock=STAMP)
        self.assertEqual(result['outcome'],'CONDITIONAL')
        self.assertTrue(result['warnings']);self.assertEqual(result['violations'],[])

    def test_new_independent_disagreement_replaces_previous_conditional(self):
        from price_verification import reference_from_csv,check_run,fingerprint
        from engine import digest
        first=review(self.db,self.q,clock=STAMP)
        refs=[]
        for q,p in self.db.execute('SELECT request,payload FROM price_snapshots'):
            req,data=json.loads(q),json.loads(p)
            if req['adjust']!='none':continue
            lines=['Date,Close/Last,Volume,Open,High,Low']
            for row in data['values']:
                y,m,d=row['datetime'].split('-')
                lines.append(','.join([f'{m}/{d}/{y}',row['close'],row['volume'],row['open'],row['high'],row['low']]))
            symbol=req['symbol'];category='etf' if symbol=='SPY' else 'stocks'
            refs.append(reference_from_csv(('\n'.join(lines)+'\n').encode(),req['mic_code']+':'+symbol,
                f'https://www.nasdaq.com/market-activity/{category}/{symbol.lower()}/historical',STAMP))
        ref=refs[0];day=min(ref['records'])
        ref['records'][day]['close_sha256']=fingerprint(ref['instrument'],day,'close','1.23')
        ref['id']=digest({k:v for k,v in ref.items() if k!='id'})
        check_run(self.db,self.prices['id'],refs,STAMP)
        second=review(self.db,self.q,clock=STAMP)
        self.assertNotEqual(first['id'],second['id']);self.assertEqual(second['outcome'],'REJECT')
        self.assertIn('INDEPENDENT_PRICE_REFERENCE_NOT_RECONCILED',second['violations'])
        self.assertEqual(second,review(self.db,self.q,clock=STAMP))

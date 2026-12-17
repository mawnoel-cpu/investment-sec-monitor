import unittest,tempfile,json,os
from unittest.mock import patch
from pathlib import Path
from engine import connect
from price_adapter import *
A={'symbol':'AAPL','mic':'XNGS','currency':'USD'}; B={'symbol':'SPY','mic':'ARCX','currency':'USD'}
STAMP='2026-12-15T17:00:00+00:00'; START='2026-08-01'; END='2026-12-14'
class Feed:
    def __init__(self,missing=False,rev=False):self.missing=missing;self.rev=rev
    def fetch(self,q):
        i=A if q['symbol']=='AAPL' else B
        days=list(sessions(i,q['start_date'],(date.fromisoformat(q['end_date'])-timedelta(days=1)).isoformat(),STAMP)); bars=[]
        for n,d in enumerate(days):
            c=100+n*(2 if i==A else 1)+(1 if self.rev and n==0 else 0)
            bars.append(dict(datetime=d,open=str(c),high=str(c+1),low=str(c-1),close=str(c),volume='1000'))
        if self.missing:bars.pop(3)
        return {'status':'ok','meta':{'symbol':i['symbol'],'mic_code':i['mic'],'currency':'USD','interval':'1day','exchange_timezone':'America/New_York'},'values':bars}
class PriceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.path=Path(self.temp.name)/'test.sqlite'; self.db=connect(self.path);init_prices(self.db)
    def tearDown(self):self.db.close();self.temp.cleanup()
    def runfeed(self,feed=None):return collect(self.db,[A,B],START,END,mode='FIXTURE',client=feed or Feed(),clock=lambda:STAMP)
    def test_complete_and_readback(self):
        r=self.runfeed();self.assertEqual(r['status'],'COMPLETE');self.assertEqual(len(r['snapshots']),4);self.assertFalse(r['decision_eligible']);self.db.close();self.db=connect(self.path);self.assertEqual(summary(self.db)['modes']['FIXTURE']['last_run'],r);self.assertEqual(self.db.execute('pragma integrity_check').fetchone()[0],'ok');self.assertEqual(self.db.execute('pragma foreign_key_check').fetchall(),[])
    def test_exclusive_end_request_and_listing(self):
        r=self.runfeed();self.assertEqual(r['status'],'COMPLETE');rows=self.db.execute('select request from price_snapshots').fetchall();qs=[json.loads(x[0]) for x in rows];self.assertTrue(all(q['end_date']=='2026-12-15' for q in qs));self.assertIn('XNGS',{q['mic_code'] for q in qs});self.assertEqual(r['range_contract'],'END_EXCLUSIVE_V1')
    def test_repeat(self):
        self.runfeed();before=summary(self.db)['modes']['FIXTURE']['bars'];r=self.runfeed();self.assertEqual(sum(x['new_bars'] for x in r['results']),0);self.assertEqual(summary(self.db)['modes']['FIXTURE']['bars'],before)
    def test_revision_preserved(self):
        self.runfeed();r=self.runfeed(Feed(rev=True));self.assertEqual(r['status'],'PARTIAL');self.assertEqual(sum(x['revisions'] for x in r['results']),4)
    def test_partial(self):
        r=self.runfeed(Feed(missing=True));self.assertEqual(r['status'],'PARTIAL');self.assertTrue(all(len(x['missing'])==1 for x in r['results']));self.assertRaises(ValueError,compare_run,self.db,r['id'],'XNGS:AAPL','ARCX:SPY')
    def test_relative_strength(self):
        r=self.runfeed();out=compare_run(self.db,r['id'],'XNGS:AAPL','ARCX:SPY',20);self.assertGreater(float(out['rs_pp']),0);self.assertFalse(out['decision_eligible']);self.assertIsNotNone(out['acceleration_pp'])
    def test_holiday(self):self.assertNotIn('2026-11-26',sessions(A,'2026-11-25','2026-11-27',STAMP))
    def test_early_close(self):self.assertEqual(sessions(A,'2026-11-27','2026-11-27','2026-11-27T18:31:00+00:00')['2026-11-27'],'2026-11-27T18:00:00+00:00')
    def test_provider_eod_not_after_same_day_close(self):
        self.assertRaises(ValueError,provider_ready_sessions,A,'2026-12-14','2026-12-14','2026-12-14T22:00:00+00:00')
    def test_provider_eod_after_next_day_buffer(self):
        self.assertIn('2026-12-14',provider_ready_sessions(A,'2026-12-14','2026-12-14','2026-12-15T05:31:00+00:00'))
    def test_provider_eod_weekend(self):
        self.assertRaises(ValueError,provider_ready_sessions,A,'2026-11-27','2026-11-27','2026-11-28T15:00:00+00:00')
        self.assertIn('2026-11-27',provider_ready_sessions(A,'2026-11-27','2026-11-27','2026-11-30T05:31:00+00:00'))
    def test_unclosed(self):self.assertNotIn('2026-12-15',sessions(A,'2026-12-14','2026-12-15',STAMP))
    def test_future_range(self):self.assertRaises(ValueError,sessions,A,START,'2026-12-16',STAMP)
    def test_wrong_currency(self):self.assertRaises(ValueError,identity,dict(A,currency='CAD'))
    def test_source_entitlement(self):
        r=collect(self.db,[A],START,END,clock=lambda:STAMP);self.assertEqual(r['status'],'FAILED');self.assertIn('entitlement',r['errors'][0]);self.assertEqual(summary(self.db)['modes']['SOURCE']['bars'],0)
    def test_missing_key(self):
        with patch.dict(os.environ,{'TWELVE_DATA_API_KEY':''}):r=collect(self.db,[A],START,END,clock=lambda:STAMP,authorized=True)
        self.assertEqual(r['status'],'FAILED');self.assertIn('TWELVE_DATA_API_KEY',r['errors'][0])
    def test_fixture_injection_source(self):self.assertRaises(ValueError,collect,self.db,[A],START,END,client=Feed(),authorized=True,clock=lambda:STAMP)
    def parsed_fixture(self):
        days=sessions(A,START,END,STAMP);q=dict(symbol='AAPL',start_date=min(days),end_date=(date.fromisoformat(max(days))+timedelta(days=1)).isoformat());return Feed().fetch(q),days
    def test_duplicate(self):
        x,days=self.parsed_fixture();x['values'].append(x['values'][0]);self.assertRaises(ValueError,parse,x,A,'none',days,STAMP)
    def test_identity_mismatch(self):
        x,days=self.parsed_fixture();x['meta']['mic_code']='XNYS';self.assertRaises(ValueError,parse,x,A,'none',days,STAMP)
    def test_invalid_ohlc(self):
        x,days=self.parsed_fixture();x['values'][0]['low']='9999';self.assertRaises(ValueError,parse,x,A,'none',days,STAMP)
    def test_non_session(self):
        x,days=self.parsed_fixture();x['values'][0]['datetime']='2026-11-26';self.assertRaises(ValueError,parse,x,A,'none',days,STAMP)
    def test_fixture_isolation(self):self.runfeed();self.assertEqual(summary(self.db)['modes']['SOURCE']['bars'],0);self.assertEqual(self.db.execute('select count(*) from decisions').fetchone()[0],0)
    def test_corrupt_snapshot(self):
        r=self.runfeed();self.db.execute("update price_snapshots set sha256='wrong' where run_id=?",(r['id'],));self.assertRaises(RuntimeError,compare_run,self.db,r['id'],'XNGS:AAPL','ARCX:SPY')
    def test_api_error_no_secret(self):
        class Fail:
            def fetch(self,q):raise RuntimeError('private-key-should-not-be-logged')
        r=self.runfeed(Fail());self.assertEqual(r['status'],'FAILED');self.assertNotIn('private-key',json.dumps(r))
if __name__=='__main__':unittest.main()

class PriceHTTPTests(unittest.TestCase):
    def test_readonly_price_api(self):
        from fastapi.testclient import TestClient
        import app
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'http.sqlite'
            with patch.object(app,'DB',path):
                with TestClient(app.app,base_url='http://localhost',client=('127.0.0.1',50000)) as client:
                    r=client.get('/api/v1/prices');self.assertEqual(r.status_code,200);self.assertFalse(r.json()['decision_eligible']);self.assertEqual(r.json()['modes']['SOURCE']['bars'],0)
                    self.assertEqual(client.get('/api/v1/prices/compare',params=dict(run_id='absent',asset='XNGS:AAPL',benchmark='ARCX:SPY')).status_code,400)
                    self.assertEqual(client.post('/api/v1/prices',json={}).status_code,405)
                    self.assertIn('Market data ingestion',client.get('/').text)

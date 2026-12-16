import copy, unittest, tempfile, os
from pathlib import Path
from unittest.mock import patch
from engine import connect, snapshot
from sec_adapter import collect, init_sec, summary, parse_filings, parse_facts, SecClient, url_filing

CIK='0000320193';ACC='0000320193-26-000001'; T='2026-12-15T17:00:00+00:00';U=[{'ticker':'AAPL','cik':CIK}]
SUB={'cik':320193,'name':'Synthetic Apple-shaped fixture, not issuer data','tickers':['AAPL'],'filings':{'recent':{'accessionNumber':[ACC], 'form':['10-K'],'filingDate':['2026-11-02'],'reportDate':['2026-09-30'],'primaryDocument':['fixture.htm'],'acceptanceDateTime':['2026-11-02T20:01:00Z']},'files':[]}}
FACT={'cik':320193,'facts':{'us-gaap':{'NetIncomeLoss':{'units':{'USD':[{'start':'2025-10-01','end':'2026-09-30','val':123,'accn':ACC,'form':'10-K','filed':'2026-11-02','fy':2026,'fp':'FY'}]}}}}}
class Fake:
    def __init__(self,s=None,f=None,fail=None):self.s=copy.deepcopy(s if s is not None else SUB);self.f=copy.deepcopy(f if f is not None else FACT);self.fail=fail
    def get_json(self,url):
        kind='sub' if '/submissions/' in url else 'facts'
        if kind==self.fail:raise RuntimeError('simulated connection error')
        return self.s if kind=='sub' else self.f
class TestSEC(unittest.TestCase):
    def setUp(self):self.db=connect(':memory:');init_sec(self.db);self.i=0
    def tearDown(self):self.db.close()
    def clock(self):
        from datetime import datetime,timedelta
        self.i+=1;return (datetime.fromisoformat(T)+timedelta(seconds=self.i)).isoformat()
    def run_fixture(self,client=None,**kw):return collect(self.db,U,'2026-10-01',client or Fake(),mode='FIXTURE',clock=self.clock,**kw)
    def test_happy_path(self):
        r=self.run_fixture();self.assertEqual(r['status'],'COMPLETE');self.assertEqual(r['results'][0]['facts'],1);self.assertEqual(len(r['source_snapshots']),2);self.assertEqual(summary(self.db)['modes']['SOURCE']['counts']['sec_filings'],0);self.assertFalse(r['decision_eligible']);self.assertEqual(snapshot(self.db,T),[])
    def test_rerun_idempotent(self):
        self.run_fixture();r=self.run_fixture();self.assertEqual(r['results'][0]['new_filings'],0);self.assertEqual(r['results'][0]['new_facts'],0);self.assertEqual(summary(self.db)['modes']['FIXTURE']['counts']['sec_facts'],1)
    def test_conflicting_filing(self):
        self.run_fixture();s=copy.deepcopy(SUB);s['filings']['recent']['primaryDocument']=['different.htm'];r=self.run_fixture(Fake(s=s));self.assertEqual(r['status'],'FAILED');self.assertEqual(summary(self.db)['modes']['FIXTURE']['counts']['sec_snapshots'],2)
    def test_bad_cik(self):
        s=copy.deepcopy(SUB);s['cik']=111;self.assertEqual(self.run_fixture(Fake(s=s))['status'],'FAILED')
    def test_misaligned(self):
        s=copy.deepcopy(SUB);s['filings']['recent']['form']=[];self.assertEqual(self.run_fixture(Fake(s=s))['status'],'FAILED')
    def test_older_history_gap(self):
        s=copy.deepcopy(SUB);s['filings']['files']=[{'filingTo':'2026-10-15'}];self.assertEqual(self.run_fixture(Fake(s=s))['status'],'PARTIAL')
    def test_future_acceptance(self):
        s=copy.deepcopy(SUB);s['filings']['recent']['acceptanceDateTime']=['2027-01-01T00:00:00Z'];self.assertEqual(self.run_fixture(Fake(s=s))['status'],'FAILED')
    def test_fact_network_failure(self):
        r=self.run_fixture(Fake(fail='facts'));self.assertEqual(r['status'],'PARTIAL');self.assertEqual(r['results'][0]['filings'],1);self.assertEqual(r['results'][0]['facts_status'],'FAILED')
    def test_submissions_network_failure(self):self.assertEqual(self.run_fixture(Fake(fail='sub'))['status'],'FAILED')
    def test_unmatched_fact(self):
        f=copy.deepcopy(FACT);f['facts']['us-gaap']['NetIncomeLoss']['units']['USD'][0]['accn']='0000320193-26-000002';r=self.run_fixture(Fake(f=f));self.assertEqual(r['status'],'PARTIAL');self.assertEqual(r['results'][0]['unmatched_facts'],1)
    def test_fact_date_mismatch(self):
        f=copy.deepcopy(FACT);f['facts']['us-gaap']['NetIncomeLoss']['units']['USD'][0]['filed']='2026-11-03';self.assertEqual(self.run_fixture(Fake(f=f))['status'],'PARTIAL');self.assertEqual(summary(self.db)['modes']['FIXTURE']['counts']['sec_facts'],0)
    def test_facts_only_not_certified(self):
        r=self.run_fixture(include_facts=False);self.assertEqual(r['status'],'COMPLETE');self.assertEqual(r['results'][0]['facts_status'],'NOT_REQUESTED')
    def test_missing_contact(self):
        with patch.dict(os.environ,{'SEC_CONTACT_EMAIL':''}):r=collect(self.db,U,'2026-10-01',clock=self.clock)
        self.assertEqual(r['status'],'FAILED');self.assertIn('SEC_CONTACT_EMAIL',r['errors'][0]);self.assertEqual(len(r['source_snapshots']),0)
    def test_fixture_transport_not_source(self):
        r=collect(self.db,U,'2026-10-01',Fake(),clock=self.clock);self.assertEqual(r['status'],'FAILED');self.assertEqual(len(r['source_snapshots']),0)
    def test_path_injection(self):
        with self.assertRaises(ValueError):url_filing(CIK,ACC,'../x')
        c=SecClient('test@example.invalid');self.assertRaises(ValueError,c.get_json,'https://evil.example/');c.session.close()
    def test_persisted_fact_conflict(self):
        self.run_fixture();f=copy.deepcopy(FACT);f['facts']['us-gaap']['NetIncomeLoss']['units']['USD'][0]['val']=124;r=self.run_fixture(Fake(f=f));self.assertEqual(r['status'],'PARTIAL');self.assertEqual(summary(self.db)['modes']['FIXTURE']['counts']['sec_facts'],1)
    def test_http(self):
        from fastapi.testclient import TestClient
        import app
        with tempfile.TemporaryDirectory() as d:
            old=app.DB;app.DB=Path(d)/'sec.db'
            try:
                db=connect(app.DB);init_sec(db);collect(db,U,'2026-10-01',Fake(),mode='FIXTURE',clock=self.clock);db.close();c=TestClient(app.app,base_url='http://localhost',client=('127.0.0.1',50000));r=c.get('/api/v1/sec');self.assertEqual(r.status_code,200);self.assertFalse(r.json()['decision_eligible']);self.assertEqual(r.json()['modes']['FIXTURE']['counts']['sec_facts'],1);self.assertEqual(c.post('/api/v1/sec',json={}).status_code,405); records=c.get('/api/v1/sec/records/FIXTURE').json();self.assertEqual(len(records['sec_filings']),1);self.assertEqual(records['sec_facts'][0]['record']['value'],123);self.assertFalse(records['sec_facts'][0]['record']['decision_eligible']);self.assertEqual(c.get('/api/v1/sec/records/SOURCE').json()['sec_facts'],[]);self.assertEqual(c.get('/api/v1/sec/records/INVALID').status_code,400)
            finally:app.DB=old
if __name__=='__main__':unittest.main()

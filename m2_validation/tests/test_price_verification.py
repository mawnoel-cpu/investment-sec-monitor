import copy
import json
import unittest
from unittest.mock import patch

from engine import connect,canonical,digest
from price_adapter import init_prices,collect
from price_verification import reference_from_csv,check_run,latest_check,fingerprint
from test_price_adapter import Feed,A,B,START,END,STAMP


class IndependentPriceTests(unittest.TestCase):
    def setUp(self):
        self.db=connect(':memory:');self.addCleanup(self.db.close);init_prices(self.db)
        with patch('price_adapter.TwelveData',return_value=Feed()):
            self.run=collect(self.db,[A,B],START,END,clock=lambda:STAMP,transient=True)
        self.refs=[]
        for q,p in self.db.execute('SELECT request,payload FROM price_snapshots'):
            req,data=json.loads(q),json.loads(p)
            if req['adjust']!='none':continue
            lines=['Date,Close/Last,Volume,Open,High,Low']
            for row in data['values']:
                y,m,d=row['datetime'].split('-')
                lines.append(','.join([f'{m}/{d}/{y}',row['close'],row['volume'],row['open'],row['high'],row['low']]))
            symbol=req['symbol'];category='etf' if symbol=='SPY' else 'stocks'
            self.refs.append(reference_from_csv(('\n'.join(lines)+'\n').encode(),
                 req['mic_code']+':'+symbol,f'https://www.nasdaq.com/market-activity/{category}/{symbol.lower()}/historical',STAMP))

    def test_matching_capture_readback_and_no_values(self):
        result=check_run(self.db,self.run['id'],self.refs,STAMP)
        self.assertEqual(result['status'],'EXACT_MATCH')
        self.assertEqual(result,latest_check(self.db,self.run['id'],STAMP))
        self.assertFalse(result['total_return_verified']);self.assertFalse(result['decision_eligible'])
        self.assertNotIn('"close":',canonical(result));self.assertNotIn('"volume":',canonical(result))

    def test_independent_price_and_volume_disagreements_are_separate(self):
        ref=self.refs[0];day=next(iter(ref['records']))
        ref['records'][day]['close_sha256']=fingerprint(ref['instrument'],day,'close','1.23')
        ref['id']=digest({k:v for k,v in ref.items() if k!='id'})
        r=check_run(self.db,self.run['id'],self.refs,STAMP)
        item=next(x for x in r['instruments'] if x['instrument']==ref['instrument'])
        self.assertEqual(item['close_mismatch_sessions'],[day]);self.assertEqual(item['volume_mismatch_sessions'],[])
        self.assertEqual(r['status'],'MISMATCH')

    def test_missing_reference_session_cannot_pass(self):
        ref=self.refs[0];ref['records'].pop(next(iter(ref['records'])))
        ref['id']=digest({k:v for k,v in ref.items() if k!='id'})
        self.assertEqual(check_run(self.db,self.run['id'],self.refs,STAMP)['status'],'INCOMPLETE')

    def test_future_and_corrupt_reference_fail(self):
        for mutation in ('corrupt','future'):
            refs=copy.deepcopy(self.refs)
            if mutation=='corrupt':refs[0]['id']='bad'
            else:
                refs[0]['captured_at']='2027-01-01T00:00:00Z'
                refs[0]['id']=digest({k:v for k,v in refs[0].items() if k!='id'})
            self.assertRaises(ValueError,check_run,self.db,self.run['id'],refs,STAMP)

    def test_changed_source_invalidates_saved_check(self):
        check_run(self.db,self.run['id'],self.refs,STAMP)
        sid,p=self.db.execute('SELECT id,payload FROM price_snapshots LIMIT 1').fetchone()
        data=json.loads(p);data['values'][0]['close']='1.23'
        self.db.execute('UPDATE price_snapshots SET payload=?,sha256=? WHERE id=?',(canonical(data),digest(data),sid));self.db.commit()
        self.assertRaises(ValueError,latest_check,self.db,self.run['id'],STAMP)

    def test_rehashed_wrong_source_and_unavailable_session_fail(self):
        for mutation in ('wrong_source','future_session'):
            refs=copy.deepcopy(self.refs)
            if mutation=='wrong_source':
                refs[0]['source_url']='https://www.nasdaq.com/market-activity/stocks/incorrect/historical'
            else:
                refs[0]['records']['2027-01-04']=next(iter(refs[0]['records'].values()))
            refs[0]['id']=digest({k:v for k,v in refs[0].items() if k!='id'})
            self.assertRaises(ValueError,check_run,self.db,self.run['id'],refs,STAMP)

    def test_reference_scope_and_receipt_corruption_fail(self):
        self.assertRaises(ValueError,check_run,self.db,self.run['id'],self.refs[:1],STAMP)
        check_run(self.db,self.run['id'],self.refs,STAMP)
        self.db.execute("UPDATE price_reference_checks SET payload='{}'");self.db.commit()
        self.assertRaises(ValueError,latest_check,self.db,self.run['id'],STAMP)

    def test_explicit_subset_does_not_certify_unchecked_instrument(self):
        scope=[self.refs[0]['instrument']]
        r=check_run(self.db,self.run['id'],self.refs[:1],STAMP,instruments=scope)
        self.assertEqual(r['checked_scope'],scope)
        self.assertEqual(len(r['excluded_scope']),1)
        self.assertEqual(r,latest_check(self.db,self.run['id'],STAMP))

    def test_liquidity_proof_must_remain_bound_to_last_sessions(self):
        for mutation in ('wrong_window','changed_input'):
            refs=copy.deepcopy(self.refs);ref=refs[0]
            if mutation=='wrong_window':
                ref['liquidity_evidence']['session_dates']=list(reversed(ref['liquidity_evidence']['session_dates']))
            else:
                ref['records'][max(ref['records'])]['volume_sha256']='0'*64
            ref['id']=digest({k:v for k,v in ref.items() if k!='id'})
            self.assertRaises(ValueError,check_run,self.db,self.run['id'],refs,STAMP)

    def test_csv_headers_duplicates_and_source_identity_fail(self):
        row=b'Date,Close/Last,Volume,Open,High,Low\n12/14/2026,100,1000,99,101,98\n'
        url='https://www.nasdaq.com/market-activity/stocks/aapl/historical'
        self.assertRaises(ValueError,reference_from_csv,row,'XNGS:MSFT',url,STAMP)
        self.assertRaises(ValueError,reference_from_csv,b'Date,Price\n12/14/2026,100\n','XNGS:AAPL',url,STAMP)
        self.assertRaises(ValueError,reference_from_csv,row+b'12/14/2026,100,1000,99,101,98\n','XNGS:AAPL',url,STAMP)

    def test_normalization_does_not_hide_cent_price_or_volume_differences(self):
        args=('XNGS:AAPL','2026-12-14')
        self.assertEqual(fingerprint(*args,'close','100.004'),fingerprint(*args,'close','100.00'))
        self.assertNotEqual(fingerprint(*args,'close','100.005'),fingerprint(*args,'close','100.00'))
        self.assertNotEqual(fingerprint(*args,'volume','1001'),fingerprint(*args,'volume','1000'))
        self.assertRaises(ValueError,fingerprint,*args,'volume','1000.5')


if __name__=='__main__':unittest.main()

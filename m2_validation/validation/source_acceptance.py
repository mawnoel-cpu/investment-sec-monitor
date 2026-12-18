"""Fault injection against the already-collected private source specimen."""
import copy,json
from datetime import timedelta
from engine import connect,canonical,digest,iso
from integrated import run_source

def validate(db,packet,inputs):
    results={}
    def check(name,mutate,fail=True):
        test=connect(':memory:');db.backup(test);p=copy.deepcopy(packet);m=copy.deepcopy(inputs['memo']);a=copy.deepcopy(inputs['actions']);r=copy.deepcopy(inputs['request'])
        try:
            mutate(test,p,m,a,r)
            m['id']=digest({k:v for k,v in m.items() if k!='id'});a['id']=digest({k:v for k,v in a.items() if k!='id'})
            test.commit();run_source(test,p,m,a,r,clock=r['asof'])
            if fail:raise AssertionError(name+' incorrectly passed')
        except (ValueError,RuntimeError,KeyError):
            if not fail:raise
        finally:test.close()
        results[name]='PASS'
    check('missing_original',lambda d,p,m,a,r:d.execute("DELETE FROM sec_document_reviews WHERE cik='0000789019'"))
    check('stale_collection',lambda d,p,m,a,r:r.update(asof=(iso(r['asof'])+timedelta(days=4)).isoformat()))
    check('changed_policy',lambda d,p,m,a,r:r.update(expected_policy_id='0'*64))
    check('position_limit',lambda d,p,m,a,r:m['decision'].update(outcome='ACT',target_weights={'XNGS:AAPL':'11','CASH':'89'}))
    check('cash_floor',lambda d,p,m,a,r:m['decision'].update(outcome='ACT',target_weights={'XNGS:AAPL':'95','CASH':'5'}))
    check('corrupt_price',lambda d,p,m,a,r:d.execute("UPDATE price_snapshots SET payload='{}' WHERE json_extract(request,'$.symbol')='MSFT'"))
    check('missing_dividend',lambda d,p,m,a,r:a['instruments']['XNGS:MSFT'].update(dividends=[]))
    check('missing_later_review',lambda d,p,m,a,r:m['companies']['XNGS:AAPL']['reviewed_documents'].pop('0001140361-26-042798'))
    check('corrupt_document',lambda d,p,m,a,r:p['documents'][0].update(text='changed'))
    check('wrong_instrument_scope',lambda d,p,m,a,r:m['companies']['XNGS:MSFT']['instrument_metadata'].update(asset_type='OPTION'))
    check('unrelated_candidate_gap_isolated',lambda d,p,m,a,r:d.execute("DELETE FROM sec_facts WHERE cik='0000093410'"),fail=False)
    check('unchanged_material_reproduces',lambda d,p,m,a,r:None,fail=False)
    # An unchanged packet cannot buy a new expiry by changing review timestamps.
    m=copy.deepcopy(inputs['memo']);m['reviewed_at']=(iso(m['reviewed_at'])+timedelta(seconds=30)).isoformat();m['id']=digest({k:v for k,v in m.items() if k!='id'})
    request={**inputs['request'],'asof':(iso(inputs['request']['asof'])+timedelta(seconds=60)).isoformat()}
    old=json.loads(db.execute('SELECT payload FROM source_decisions').fetchone()[0]);new=run_source(db,packet,m,inputs['actions'],request,clock=request['asof'])
    if old['window']!=new['window'] or old['material_key']!=new['material_key']:raise AssertionError('Unchanged material extended expiry')
    results['unchanged_material_cannot_extend_deadline']='PASS'
    return results

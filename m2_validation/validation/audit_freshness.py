"""Report freshness of existing private M2 source and decision; never refresh by changing clocks."""
import json
from datetime import datetime,timezone
from practice_store import get

def run():
 packet=get('source_packet','m2-current')
 inputs=get('research','m2-qualified-inputs')
 publication=get('publication','m2-current')
 if any(x is None for x in (packet,inputs,publication)):
  raise RuntimeError('Missing required M2 source or publication')
 now=datetime.now(timezone.utc)
 def dt(s):
  v=datetime.fromisoformat(s.replace('Z','+00:00'))
  if v.tzinfo is None:raise ValueError('Naive timestamp')
  return v.astimezone(timezone.utc)
 review=publication['endpoints']['/api/v1/source-decision']
 record=review['record']
 window=record.get('window',{})
 print('M2_FRESHNESS_AUDIT '+json.dumps({
  'status':'RECHECK_REQUIRED' if now>=dt(window['recheck_at']) else 'WITHIN_RECHECK_WINDOW',
  'source_packet_age_hours':round((now-dt(packet['asof'])).total_seconds()/3600,2),
  'analyst_review_age_hours':round((now-dt(inputs['request']['asof'])).total_seconds()/3600,2),
  'decision_recheck_at':window['recheck_at'],
  'decision_expiry_at':window['expires_at'],
  'price_collection_status':packet['price_run']['status'],
  'sec_collection_status':packet['sec_run']['status'],
  'automatic_refresh_performed':False,
  'execution_authorized':False
 },separators=(',',':')))

if __name__=='__main__':run()

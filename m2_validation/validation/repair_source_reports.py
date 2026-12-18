"""Retrieve only failed original reports; preserve diagnostic evidence privately."""
import base64,json,os
from datetime import datetime,timezone
from filing_verification import parse_document
from practice_store import get,put
from sec_adapter import SecClient

def run():
    packet=get('source_packet','m2-current')
    if 'payload' in packet:packet=packet['payload']
    rows=packet['tables']['sec_filings'];columns=rows['columns']
    filings=[json.loads(dict(zip(columns,r))['payload']) for r in rows['rows']]
    wanted={r['accession'] for r in packet['review_errors']}
    client=SecClient(os.environ['SEC_CONTACT_EMAIL']);out=[]
    try:
        for f in filings:
            if f['accession'] not in wanted:continue
            raw=client._get_bytes(f['original_url'],20_000_000)
            try:parsed=parse_document(raw,f);error=None
            except Exception as exc:parsed=None;error=type(exc).__name__+': '+str(exc)
            out.append(dict(filing=f,content_base64=base64.b64encode(raw).decode(),error=error))
    finally:client.close()
    ident=put('research','m2-original-repair',dict(asof=datetime.now(timezone.utc).isoformat(),documents=out))
    print(json.dumps(dict(private_repair_id=ident,documents=len(out),errors=[x['error'] for x in out])))

if __name__=='__main__':run()

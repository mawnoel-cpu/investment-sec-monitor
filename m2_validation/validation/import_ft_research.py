"""Explicit, bounded FT Evidence archive into existing M2 private artifact store.

No Gmail mutation, no FT workflow restart, no decision promotion.
Requires existing Google read-only service account and Neon collector credentials.
"""
import json,os
from engine import canonical,digest
from gmail_adapter import BOOK,EHEAD,archive_workbook_rows
from practice_store import put,get

def run():
    import gspread
    from google.oauth2.service_account import Credentials
    creds=Credentials.from_service_account_info(
        json.loads(os.environ['GOOGLE_SERVICE_ACCOUNT_JSON']),
        scopes=['https://www.googleapis.com/auth/spreadsheets.readonly'])
    sheet=gspread.authorize(creds).open_by_key(BOOK).worksheet('Evidence')
    if sheet.get('A7:T7')[0]!=EHEAD:
        raise ValueError('FT Evidence schema differs from approved source')
    last=sheet.row_count
    if not 8<=last<=10000:
        raise ValueError('unexpected workbook range')
    total=0;quarantined=0;skipped_empty=0;chunks=[]
    for first in range(8,last+1,100):
        end=min(first+99,last)
        raw=sheet.get(f'A{first}:T{end}')
        rows=[(list(raw[i])+['']*20)[:20] if i<len(raw) else [] for i in range(end-first+1)]
        # Empty unused rows are not treated as missing evidence.
        while rows and not any(str(v).strip() for v in rows[-1]):
            rows.pop()
        if not rows:
            continue
        archive=archive_workbook_rows(rows,first_row=first)
        name=f'ft-evidence-{first:05d}-{first+len(rows)-1:05d}'
        artifact=put('research',name,archive)
        if get('research',name)!=archive:
            raise RuntimeError('FT evidence archive readback mismatch')
        chunks.append(dict(name=name,id=artifact,accepted=archive['accepted_count'],
                           quarantined=archive['quarantined_count'],skipped_empty=archive['skipped_empty']))
        total+=archive['accepted_count'];quarantined+=archive['quarantined_count'];skipped_empty+=archive['skipped_empty']
    receipt=dict(mode='FT_HISTORICAL_ARCHIVE',source_book=BOOK,
                 chunks=chunks,accepted=total,quarantined=quarantined,skipped_empty=skipped_empty,skipped_empty=skipped_empty,
                 decision_eligible=False,execution_authorized=False,
                 note='Historical context only; not connected to qualified M2 decision inputs')
    saved=put('research','ft-historical-archive-manifest',receipt)
    if get('research','ft-historical-archive-manifest')!=receipt:
        raise RuntimeError('FT archive manifest readback mismatch')
    print(canonical(dict(status='ARCHIVED',manifest_id=saved,
                         chunks=len(chunks),accepted=total,quarantined=quarantined,
                         decision_eligible=False)))

if __name__=='__main__':
    run()

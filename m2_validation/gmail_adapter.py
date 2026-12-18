"""Read-only handoff from the existing Gmail Evidence/Queue ledger.
No Gmail search, mutation, clearance, or automatic decision promotion.
"""
import argparse,json,sqlite3,re,uuid,os
from datetime import datetime,timezone,date
from zoneinfo import ZoneInfo
from decimal import Decimal
from engine import canonical,digest,connect,init,iso
BOOK='1ItUi3uYPK4AvuHQ6PHIZTRvQnVhMiLONefTpVLEzGGE'
EHEAD=['Evidence ID','Ticker','Observed period','Evidence / limitation','Source URL','Base weight','Direction','Max age (d)','Age (d)','Quality','Eligible weight','Weighted score','Publisher','Source type','Gmail message ID','Captured at','Extraction','Duplicate key','Original title','Game relevance / counterpoint']
QHEAD=['MESSAGE ID','RECEIVED UTC','PRIORITY','TICKERS','SENDER DOMAIN','SUBJECT','STATUS','ATTEMPTS','UPDATED UTC','DISPOSITION / ISSUE']
CHEAD=['SOURCE / PUBLISHER','CLASS','BASE WT','PILOT CALLS','MATURED','CORRECT','DIR ACC','TIMING /5','SAMPLE CONF','ADJ MULT','CALIBRATED WT','STATUS','CONTRARIAN WINS','CONTRARIAN CALLS','CONTRARIAN ACC','URL / ROUTE','NOTES','LAST CALIBRATED']
ID=re.compile(r'^[0-9a-f]{8,32}$')
def now():return datetime.now(timezone.utc).isoformat()
def dt(s):return datetime.strptime(s,'%d/%m/%Y %H:%M:%S').replace(tzinfo=ZoneInfo('America/Toronto')).astimezone(timezone.utc)
def numeric(v):
    d=Decimal(str(v))
    if not d.is_finite():raise ValueError('nonfinite')
    return d

def init_gmail(db):
    init(db)
    db.executescript('''CREATE TABLE IF NOT EXISTS gmail_import_runs(id TEXT PRIMARY KEY,mode TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS gmail_research(mode TEXT NOT NULL,evidence_id TEXT NOT NULL,message_id TEXT NOT NULL,canonical_key TEXT NOT NULL,sha TEXT NOT NULL,payload TEXT NOT NULL,run_id TEXT NOT NULL REFERENCES gmail_import_runs(id),PRIMARY KEY(mode,evidence_id),UNIQUE(mode,message_id),UNIQUE(mode,canonical_key));''')
def normalize(e,q,cal,stamp):
    if len(e)<21 or len(q)<10:raise ValueError('missing columns')
    mid=e[14]; eid=e[0]
    if not isinstance(mid,str) or not ID.fullmatch(mid) or eid!='GMAIL.'+mid or q[0]!=mid:raise ValueError('identity mismatch')
    if q[6] not in ('VERIFIED','UNVERIFIED'):raise ValueError('queue not research handoff')
    if not re.search(r'\bEvidence\s?'+str(e[20])+r'\b',q[9],re.I):raise ValueError('missing exact row reference')
    observed=datetime.strptime(e[2],'%d/%m/%Y').date(); captured=dt(e[15]); received=iso(q[1]); updated=iso(q[8]); asof=iso(stamp)
    if observed>captured.astimezone(ZoneInfo('America/Toronto')).date() or received>updated or updated>asof:raise ValueError('chronology')
    time_conflict=not received<=captured<=updated
    if e[9] not in ('Valid','Qualified','Context','Unverified') or not all(e[i] for i in (1,3,4,12,16,17,18,19)):raise ValueError('missing research provenance')
    if not e[4].startswith('https://'):raise ValueError('missing HTTPS source')
    base,direction,maxage,eligible,score=map(numeric,[e[5],e[6],e[7],e[10],e[11]])
    if not 0<=base<=1 or not -1<=direction<=1 or maxage<=0 or not 0<=eligible<=1 or abs(score-eligible*direction)>Decimal('0.000001'):raise ValueError('invalid legacy weighting')
    if e[9] in ('Context','Unverified') and eligible!=0:raise ValueError('nonzero context weight')
    c=cal.get(e[12]); weight=None if c is None else str(numeric(c[10]))
    if weight is not None and not 0<=numeric(weight)<=1:raise ValueError('calibration range')
    reasons=['Historical ledger handoff; no original-source re-verification or live mandate approval']
    if time_conflict:reasons.append('Captured time interpreted in workbook timezone conflicts with queue UTC; do not infer corrected timestamp')
    if e[16]!='Full':reasons.append('Partial delivery')
    if c is None:reasons.append('Unknown exact publisher calibration')
    if e[9]=='Qualified':reasons.append('Qualified is not independently verified for new app')
    return {'evidence_id':eid,'message_id':mid,'canonical_key':e[17],'ledger_row':e[20],'topic':e[1],'observed_date':observed.isoformat(),'captured_at':None if time_conflict else captured.isoformat(),'captured_raw':e[15],'timestamp_conflict':time_conflict,'source_url':e[4],'publisher':e[12],'source_type':e[13],'title':e[18],'research_summary':e[3],'counterpoint':e[19],'extraction':e[16],'legacy_quality':e[9],'legacy_base':str(base),'legacy_direction':str(direction),'legacy_max_age_days':str(maxage),'legacy_eligible':str(eligible),'legacy_score':str(score),'calibration_at_import':weight,'calibration_date':c[17] if c else None,'queue_status':q[6],'queue_updated_at':updated.isoformat(),'decision_weight':'0','decision_eligible':False,'public_available_at':None,'limitations':reasons}

def import_batch(db,bundle,mode='ARCHIVE',clock=now):
    if mode not in ('ARCHIVE','FIXTURE'):raise ValueError('mode')
    stamp=clock();rid=str(uuid.uuid4());errors=[];new=dupes=0;quality={};unknown=0;legacy_nonzero=0;partial_nonzero=0;time_conflicts=0
    try:
        if bundle['headers']!=[EHEAD,QHEAD,CHEAD]:raise ValueError('header mismatch')
        if not bundle['evidence']:raise ValueError('empty evidence batch')
        qmap={};cal={}
        for q in bundle['queue']:
            if not q or not q[0]:continue
            if q[0] in qmap:raise ValueError('duplicate queue identity')
            qmap[q[0]]=q
        for c in bundle['calibration']:
            if not c or len(c)<18 or not c[0] or not c[10]:continue
            if c[0] in cal:raise ValueError('duplicate calibration publisher')
            cal[c[0]]=c
        records=[];ids=set();keys=set()
        for e in bundle['evidence']:
            r=normalize(e,qmap[e[14]],cal,stamp)
            if r['message_id'] in ids or r['canonical_key'] in keys:raise ValueError('duplicate batch research identity')
            ids.add(r['message_id']);keys.add(r['canonical_key']);records.append(r)
        with db:
            db.execute('INSERT INTO gmail_import_runs VALUES(?,?,?,?)',(rid,mode,'STARTED','{}'))
            for r in records:
                h=digest(r);old=db.execute('SELECT sha FROM gmail_research WHERE mode=? AND evidence_id=?',(mode,r['evidence_id'])).fetchone()
                if old:
                    if old[0]!=h:raise ValueError('existing evidence conflict; review amendment before import')
                    dupes+=1
                else:
                    db.execute('INSERT INTO gmail_research VALUES(?,?,?,?,?,?,?)',(mode,r['evidence_id'],r['message_id'],r['canonical_key'],h,canonical(r),rid));new+=1
                got=db.execute('SELECT sha,payload FROM gmail_research WHERE mode=? AND evidence_id=?',(mode,r['evidence_id'])).fetchone()
                if got[0]!=h or digest(json.loads(got[1]))!=h:raise RuntimeError('readback mismatch')
                quality[r['legacy_quality']]=quality.get(r['legacy_quality'],0)+1;unknown+=int(r['calibration_at_import'] is None);legacy_nonzero+=int(numeric(r['legacy_eligible'])!=0);partial_nonzero+=int(r['extraction']!='Full' and numeric(r['legacy_eligible'])!=0);time_conflicts+=int(r['timestamp_conflict'])
        status='PARTIAL' if time_conflicts else 'COMPLETE'
    except Exception as exc:
        status='FAILED';new=dupes=unknown=legacy_nonzero=partial_nonzero=time_conflicts=0;quality={};errors=[type(exc).__name__]
    receipt={'id':rid,'mode':mode,'status':status,'started_at':stamp,'completed_at':clock(),'requested':len(bundle.get('evidence',[])),'new':new,'duplicates':dupes,'quality':quality,'unknown_publishers':unknown,'legacy_nonzero':legacy_nonzero,'partial_delivery_nonzero':partial_nonzero,'timestamp_conflicts':time_conflicts,'decision_eligible':False,'decision_weight':'0','clearance_authorized':False,'checkpoint_advanced':False,'errors':errors}
    with db:
        db.execute('INSERT INTO gmail_import_runs VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,payload=excluded.payload',(rid,mode,status,canonical(receipt)))
        if json.loads(db.execute('SELECT payload FROM gmail_import_runs WHERE id=?',(rid,)).fetchone()[0])!=receipt:raise RuntimeError('receipt readback')
    return receipt

def workbook_context_row(row, *, sheet_row):
    """Project a real FT Evidence row without promoting legacy signals.

    Supports FT-prefixed identifiers and Sheets serial dates; keeps raw
    provenance and does not imply Gmail verification or source authenticity.
    """
    from datetime import timedelta
    if type(sheet_row) is not int or sheet_row < 8 or len(row)<20:
        raise ValueError('invalid evidence row')
    row=list(row)
    eid=str(row[0]).strip()
    if not eid or not str(row[3]).strip() or not str(row[1]).strip():
        raise ValueError('incomplete evidence row')
    def as_date(v):
        if isinstance(v,(int,float)) or isinstance(v,str) and v.replace('.','',1).isdigit():
            value=float(v)
            if not 30000<=value<=90000:raise ValueError('invalid Sheets serial date')
            return (datetime(1899,12,30,tzinfo=timezone.utc)+timedelta(days=value)).date().isoformat()
        return datetime.strptime(str(v),'%d/%m/%Y').date().isoformat()
    observed=as_date(row[2]) if str(row[2]).strip() else None
    source=str(row[4]).strip()
    source_kind=('PUBLIC_HTTPS' if source.startswith('https://') else
                 'GMAIL_REFERENCE' if re.fullmatch(r'GMAIL:[0-9a-f]{12,32}',source,re.I) else
                 'LEGACY_REFERENCE')
    # Gmail and legacy references are historical pointers, never verified URLs.
    source_url=source if source_kind=='PUBLIC_HTTPS' else None
    message=str(row[14]).strip()
    if message and not ID.fullmatch(message):
        raise ValueError('invalid Gmail message reference')
    return dict(evidence_id=eid,ledger_row=sheet_row,topic=str(row[1]),observed_date=observed,
                source_url=source_url,source_reference=source,source_kind=source_kind,publisher=str(row[12]),source_type=str(row[13]),
                title=str(row[18]),research_summary=str(row[3]),counterpoint=str(row[19]),
                message_id=message or None,legacy_quality=str(row[9]),
                legacy_base=str(row[5]),legacy_direction=str(row[6]),
                legacy_score=str(row[11]),decision_eligible=False,decision_weight='0',
                public_available_at=None,execution_authorized=False,
                limitations=['Historical workbook context only; Gmail queue and primary source not independently reverified'] +
                ([] if source_kind=='PUBLIC_HTTPS' else ['No independently verified public source URL']) +
                ([] if observed else ['Observed date absent in legacy workbook']))

def archive_workbook_rows(rows, *, first_row):
    """Validate a bounded FT Evidence slice; quarantine unsupported rows.

    The archive is immutable research context, not approved investment evidence.
    """
    if type(first_row) is not int or first_row < 8 or not isinstance(rows,list) or not 1 <= len(rows) <= 100:
        raise ValueError('bounded Evidence slice required')
    accepted=[];quarantined=[];seen=set();skipped_empty=0
    for i,row in enumerate(rows):
        sheet_row=first_row+i
        if not row or (not any(str(v).strip() for v in row[:5]) and
                       not any(str(v).strip() for v in row[12:20])):
            skipped_empty+=1
            continue
        try:
            item=workbook_context_row(row,sheet_row=sheet_row)
            if item['evidence_id'] in seen:
                raise ValueError('duplicate evidence ID in batch')
            seen.add(item['evidence_id'])
            accepted.append(item)
        except (ValueError,TypeError,IndexError,OverflowError) as exc:
            quarantined.append(dict(sheet_row=sheet_row,reason=type(exc).__name__))
    return dict(mode='FT_HISTORICAL_ARCHIVE',first_row=first_row,last_row=first_row+len(rows)-1,
                accepted=accepted,quarantined=quarantined,accepted_count=len(accepted),
                quarantined_count=len(quarantined),skipped_empty=skipped_empty,decision_eligible=False,
                execution_authorized=False,decision_weight='0')

def research_context(db, *, ticker=None, limit=100):
    """Verified historical evidence handoff for M2 research, never a trading signal.

    Historical publisher calibration and FT game weights are descriptive only.
    """
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('bounded research limit required')
    if ticker is not None and (not isinstance(ticker,str) or not re.fullmatch(r'[A-Z][A-Z0-9.]{0,9}',ticker)):
        raise ValueError('invalid research ticker')
    rows=db.execute("SELECT evidence_id,sha,payload FROM gmail_research WHERE mode='ARCHIVE' ORDER BY evidence_id LIMIT ?",(limit+1,)).fetchall()
    if len(rows)>limit:
        raise ValueError('historical evidence exceeds requested bound')
    items=[]
    for eid,sha,raw in rows:
        item=json.loads(raw)
        if item.get('evidence_id')!=eid or digest(item)!=sha or item.get('decision_eligible') is not False or item.get('decision_weight')!='0':
            raise ValueError('historical research integrity or isolation failure')
        if ticker is None or ticker in re.split(r'[,;/\\s]+',str(item.get('topic','')).upper()):
            items.append({k:item.get(k) for k in ('evidence_id','topic','observed_date','source_url','publisher','title','research_summary','counterpoint','legacy_quality','calibration_at_import','limitations')})
    return dict(mode='HISTORICAL_RESEARCH_CONTEXT',records=items,count=len(items),
                decision_eligible=False,decision_weight='0',execution_authorized=False,
                note='Historical FT evidence only. Reverify original source, date and mandate before analytical use.')

def read_workbook(first,last,qfirst,qlast):
    import gspread
    from google.oauth2.service_account import Credentials
    if not (8<=first<=last and last-first<100 and 2<=qfirst<=qlast and qlast-qfirst<500):raise ValueError('bounded ranges required')
    creds=Credentials.from_service_account_info(json.loads(os.environ['GOOGLE_SERVICE_ACCOUNT_JSON']),scopes=['https://www.googleapis.com/auth/spreadsheets.readonly'])
    book=gspread.authorize(creds).open_by_key(BOOK);e=book.worksheet('Evidence');q=book.worksheet('FT GMAIL QUEUE');c=book.worksheet('SOURCE CALIBRATION')
    headers=[e.get('A7:T7')[0],q.get('A1:J1')[0],c.get('A4:R4')[0]]
    ev=e.get(f'A{first}:T{last}');queue=[(list(r)+['']*10)[:10] for r in q.get(f'A{qfirst}:J{qlast}')];cal=[(list(r)+['']*18)[:18] for r in c.get('A5:R100')]
    if len(ev)!=last-first+1:raise ValueError('incomplete evidence range')
    return {'headers':headers,'evidence':[(list(row)+['']*20)[:20]+[first+i] for i,row in enumerate(ev)],'queue':queue,'calibration':cal}

def summary(db):
    return {'decision_eligible':False,'modes':{m:{'records':db.execute('SELECT count(*) FROM gmail_research WHERE mode=?',(m,)).fetchone()[0],'last_run':next((json.loads(r[0]) for r in db.execute('SELECT payload FROM gmail_import_runs WHERE mode=? ORDER BY rowid DESC LIMIT 1',(m,))),None)} for m in ('ARCHIVE','FIXTURE')}}
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--db',required=True);p.add_argument('--evidence-first',type=int,required=True);p.add_argument('--evidence-last',type=int,required=True);p.add_argument('--queue-first',type=int,required=True);p.add_argument('--queue-last',type=int,required=True);a=p.parse_args()
    with connect(a.db) as db:
        init_gmail(db);r=import_batch(db,read_workbook(a.evidence_first,a.evidence_last,a.queue_first,a.queue_last))
    print(canonical(r));raise SystemExit(0 if r['status']=='COMPLETE' else 1)

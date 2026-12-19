"""Expand the existing source path; persist only into the private Neon store.

Public output is limited to counts, hashes and status. No account, API secret,
market value or company research text is written to a CI log or artifact.
"""
import base64, hashlib, json, os, sqlite3, zlib
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urlparse, urljoin
from engine import connect, digest
from sec_adapter import collect, SecClient, url_filing
from filing_verification import init_reviews, verify_filing
from price_adapter import collect as collect_prices, init_prices
from practice_store import put

ISSUERS=[{'ticker':'AAPL','cik':'0000320193'}, {'ticker':'MSFT','cik':'0000789019'},
         {'ticker':'XOM','cik':'0002115436'}, {'ticker':'CVX','cik':'0000093410'}]
UNIVERSE=[dict(symbol='AAPL',mic='XNGS',currency='USD'),dict(symbol='MSFT',mic='XNGS',currency='USD'),
          dict(symbol='XOM',mic='XNYS',currency='USD'),dict(symbol='CVX',mic='XNYS',currency='USD'),
          dict(symbol='SPY',mic='ARCX',currency='USD')]

class Text(HTMLParser):
    def __init__(self):super().__init__(convert_charrefs=True);self.parts=[];self.links=[];self.skip=0
    def handle_starttag(self,tag,attrs):
        if tag in ('script','style','ix:hidden'):self.skip+=1
        if tag=='a':
            href=dict(attrs).get('href','')
            if href:self.links.append(href)
    def handle_endtag(self,tag):
        if tag in ('script','style','ix:hidden'):self.skip=max(0,self.skip-1)
        if tag in ('p','div','tr','table','h1','h2','h3'):self.parts.append('\n')
    def handle_data(self,value):
        if not self.skip and value.strip():self.parts.append(value.strip())

def document(client,filing):
    url=filing['original_url'];u=urlparse(url)
    prefix=f"/Archives/edgar/data/{int(filing['cik'])}/{filing['accession'].replace('-','')}/"
    doc=u.path.removeprefix(prefix)
    if url_filing(filing['cik'],filing['accession'],doc)!=url or not doc.lower().endswith(('.htm','.html','.xml')):
        raise ValueError('Unsupported original document locator')
    # SecClient's bounded, paced official transport; allow XML for Forms 3/4/5.
    raw=client._get_bytes(url,20_000_000)
    parsed=Text();parsed.feed(raw.decode('utf-8-sig'))
    text=' '.join(parsed.parts)
    if len(text)>1_500_000:raise ValueError('Original text exceeds review bound')
    out=dict(accession=filing['accession'],form=filing['form'],url=url,
             document_sha256=hashlib.sha256(raw).hexdigest(),text=text,text_sha256=hashlib.sha256(text.encode()).hexdigest())
    exhibits=[]
    if filing['form'].startswith('8-K'):
        for href in sorted(set(parsed.links)):
            link=urlparse(urljoin(url,href))
            name=link.path.removeprefix(prefix)
            if (link.netloc=='www.sec.gov' and link.path.startswith(prefix) and not link.query
                and not link.fragment and name!=doc and name.lower().endswith(('.htm','.html'))
                and any(x in name.lower() for x in ('ex99','exhibit99','exhibit_99','press','earn'))):
                if len(exhibits)>=8:raise ValueError('Too many earnings exhibits')
                ef={**filing,'original_url':url_filing(filing['cik'],filing['accession'],name),'form':'EXHIBIT'}
                exhibits.append(document(client,ef))
    out['exhibits']=exhibits
    return out

def run():
    stamp=datetime.now(timezone.utc);end=stamp.date();start=end-timedelta(days=120)
    db=connect(':memory:');init_reviews(db);init_prices(db)
    # Current annual and YTD reports, plus prior-year comparative periods.
    sec=collect(db,ISSUERS,(end-timedelta(days=850)).isoformat())
    # Historical XOM is a distinct SEC registrant, collected under its own
    # CIK; never rewrite successor records or merge unverified annual facts.
    predecessor=collect(db,[{'ticker':'XOM','cik':'0000034088'}],(end-timedelta(days=850)).isoformat())
    reviews=[];documents=[];errors=[]
    if predecessor['status']!='COMPLETE':
        errors.append(dict(ticker='XOM',stage='predecessor',error='HISTORICAL_SEC_COLLECTION_INCOMPLETE'))
    client=SecClient(os.environ['SEC_CONTACT_EMAIL'])
    try:
        for issuer in ISSUERS:
            rows=[json.loads(r[0]) for r in db.execute("SELECT payload FROM sec_filings WHERE mode='SOURCE' AND cik=?",(issuer['cik'],))]
            annual=sorted((r for r in rows if r['form'] in ('10-K','10-K/A')),key=lambda r:(r['report_period'],r['filed']),reverse=True)
            quarters=sorted((r for r in rows if r['form'] in ('10-Q','10-Q/A')),key=lambda r:(r['report_period'],r['filed']),reverse=True)
            selected=annual[:1]+quarters[:1]
            if not selected:errors.append(dict(ticker=issuer['ticker'],stage='reports',error='NO_REPORT'));continue
            latest=max(selected,key=lambda r:(r['report_period'],r['filed']))
            later=[r for r in rows if r['filed']>=latest['filed'] and r['accession'] not in {x['accession'] for x in selected}]
            if len(later)>80:errors.append(dict(ticker=issuer['ticker'],stage='later',error='REVIEW_BOUND'));later=[]
            for filing in selected+later:
                try:
                    if filing in selected:
                        checked=verify_filing(db,issuer['cik'],filing['accession']);reviews.append({k:checked[k] for k in ('id','cik','accession','status','reconciliation')})
                    documents.append({**document(client,filing),'cik':issuer['cik'],'ticker':issuer['ticker']})
                except Exception as exc:errors.append(dict(ticker=issuer['ticker'],accession=filing['accession'],stage='original',error=type(exc).__name__))
        # Verify predecessor annual originals separately, preserving their CIK.
        old_rows=[json.loads(r[0]) for r in db.execute("SELECT payload FROM sec_filings WHERE mode='SOURCE' AND cik='0000034088'")]
        old_annual=sorted((r for r in old_rows if r['form']=='10-K'),key=lambda r:(r['report_period'],r['filed']),reverse=True)
        for filing in old_annual[:1]:
            try:
                checked=verify_filing(db,'0000034088',filing['accession'])
                reviews.append({k:checked[k] for k in ('id','cik','accession','status','reconciliation')})
                # Keep the independently verified original receipt and its
                # content hash, not a duplicate megabyte-scale text body.
                # This packet is capped at 25 MB by the existing store.
                original=document(client,filing)
                original['text']=''
                documents.append({**original,'cik':'0000034088','ticker':'XOM'})
            except Exception as exc:
                errors.append(dict(ticker='XOM',accession=filing['accession'],stage='predecessor_original',error=type(exc).__name__))
    finally:client.close()
    print('M2_SOURCE_STAGE originals_complete',flush=True)
    # Personal/internal storage is permitted. Keep this packet private; the
    # deployed UI exposes decisions and checks, not market-data displays.
    prices=collect_prices(db,UNIVERSE,start.isoformat(),end.isoformat(),authorized=True)
    tables={}
    for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        columns=[x[1] for x in db.execute('PRAGMA table_info('+table+')')]
        records=[list(x) for x in db.execute('SELECT * FROM '+table)]
        if records:tables[table]=dict(columns=columns,rows=records)
    # The private store enforces 25 MB. Keep full selected 10-K/10-Q
    # originals and their independent reviews; omit repeated text from
    # ancillary insider/8-K documents while retaining original URLs/hashes.
    # These ancillary documents are provenance, not parsed financial facts.
    for item in documents:
        if item['form'] not in ('10-K','10-Q','10-K/A','10-Q/A'):
            item['text']=''
            item['exhibits']=[]
    packet=dict(schema_version=1,asof=datetime.now(timezone.utc).isoformat(),sec_run=sec,
                price_run=prices,tables=tables,documents=documents,review_errors=errors)
    packet_id=put('source_packet','m2-current',packet)
    public=dict(status='COLLECTED' if prices['status']=='COMPLETE' and sec['status']=='COMPLETE' and not errors else 'PARTIAL',
                private_packet_id=packet_id,sec_status=sec['status'],price_status=prices['status'],
                original_documents=len(documents),reviews=reviews,errors=errors,decision_eligible=False,
                public_market_values=False,private_readback=True)
    print('M2_COMPLETE_SOURCE '+json.dumps(public,separators=(',',':')),flush=True)
    return public

if __name__=='__main__':
    try:run()
    except Exception as exc:
        import traceback
        locations=[dict(file=os.path.basename(f.filename),line=f.lineno,function=f.name) for f in traceback.extract_tb(exc.__traceback__)]
        print('M2_COMPLETE_SOURCE_FAILURE_LOCATION '+json.dumps(locations),flush=True)
        raise SystemExit('M2_COMPLETE_SOURCE_FAILED '+type(exc).__name__) from None

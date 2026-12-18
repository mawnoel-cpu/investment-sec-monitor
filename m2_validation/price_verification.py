"""Compare existing provider snapshots with a separately captured reference.

Reference CSVs are reduced to dated fingerprints before they leave scratch.
An exact match is evidence about this sample, not a licence, corporate-action
certification, or independent assurance about the upstream vendors' lineage.
"""
import csv
import hashlib
import io
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import urlparse

from engine import canonical, dec, digest, iso
from price_adapter import identity, parse, provider_ready_sessions

VERSION = 'independent-price-check-2'
LIQUIDITY_METHOD = 'MEAN_UNADJUSTED_CLOSE_TIMES_VOLUME'


def fingerprint(instrument, session, field, value):
    number = dec(value)
    if field == 'close':
        if number <= 0:
            raise ValueError('Invalid reference close')
        normalized = format(number.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP), '.2f')
    elif field == 'volume':
        if number < 0 or number != number.to_integral_value():
            raise ValueError('Invalid reference volume')
        normalized = format(number, '.0f')
    else:
        raise ValueError('Unsupported reference field')
    return digest([VERSION, instrument, session, field, normalized])


def validate_source_identity(instrument, source_url):
    mic, symbol = instrument.split(':')
    identity(dict(symbol=symbol, mic=mic, currency='USD'))
    path = urlparse(source_url)
    if (path.scheme != 'https' or path.hostname != 'www.nasdaq.com'
        or path.path not in (f'/market-activity/stocks/{symbol.lower()}/historical',
                             f'/market-activity/etf/{symbol.lower()}/historical')
        or path.username or path.password or path.fragment):
        raise ValueError('Reference identity or source mismatch')
    return dict(symbol=symbol, mic=mic, currency='USD')


def reference_from_csv(content, instrument, source_url, captured_at,
                       liquidity_sessions=20, liquidity_floor_usd='50000000'):
    """Operator import of a downloaded Nasdaq CSV, not a second collector."""
    item = validate_source_identity(instrument, source_url)
    stamp = iso(captured_at)
    if not isinstance(content, bytes) or not 0 < len(content) < 2_000_000:
        raise ValueError('Reference byte budget')
    reader = csv.DictReader(io.StringIO(content.decode('utf-8-sig')))
    if reader.fieldnames != ['Date', 'Close/Last', 'Volume', 'Open', 'High', 'Low']:
        raise ValueError('Unexpected reference columns')
    if type(liquidity_sessions) is not int or not 1 <= liquidity_sessions <= 370 or dec(liquidity_floor_usd) <= 0:
        raise ValueError('Invalid liquidity comparison policy')
    records, dollar_volume = {}, {}
    for row in reader:
        if len(records) >= 370 or None in row:
            raise ValueError('Reference row budget or shape')
        session = datetime.strptime(row['Date'], '%m/%d/%Y').date().isoformat()
        if session in records or date.fromisoformat(session) >= stamp.date():
            raise ValueError('Duplicate or unfinished reference session')
        clean = lambda value: value.strip().replace('$', '').replace(',', '')
        records[session] = {
            field + '_sha256': fingerprint(instrument, session, field, clean(row[column]))
            for field, column in [('close', 'Close/Last'), ('volume', 'Volume')]
        }
        dollar_volume[session] = dec(clean(row['Close/Last'])) * dec(clean(row['Volume']))
    if not records:
        raise ValueError('Empty reference')
    expected = provider_ready_sessions(item, min(records), max(records), captured_at)
    if set(expected) != set(records):
        raise ValueError('Incomplete reference calendar')
    days = sorted(records)[-liquidity_sessions:]
    liquidity = dict(method=LIQUIDITY_METHOD, sessions=liquidity_sessions,
        floor_usd=str(dec(liquidity_floor_usd)), session_dates=days,
        reference_pass=(sum(dollar_volume[d] for d in days)/liquidity_sessions >= dec(liquidity_floor_usd))
                       if len(days)==liquidity_sessions else None,
        input_fingerprints_sha256=digest([[d, records[d]] for d in days]))
    payload = dict(schema_version=VERSION, instrument=instrument, currency='USD',
                   source='NASDAQ_HISTORICAL_QUOTES_CSV', source_url=source_url,
                   captured_at=stamp.isoformat(), source_file_sha256=hashlib.sha256(content).hexdigest(),
                   capture_method='OPERATOR_DOWNLOAD_FROM_RENDERED_SOURCE_PAGE',
                   normalization='CLOSE_CENTS_HALF_UP_AND_INTEGER_VOLUME',
                   records=dict(sorted(records.items())),
                   liquidity_evidence=liquidity,
                   adjustment_semantics_verified=False, upstream_independence_verified=False)
    return dict(id=digest(payload), **payload)


def validate_reference(reference, asof):
    if not isinstance(reference, dict):
        raise ValueError('Invalid reference')
    payload = {k:v for k,v in reference.items() if k != 'id'}
    if digest(payload) != reference.get('id') or reference.get('schema_version') != VERSION:
        raise ValueError('Reference integrity')
    if iso(reference['captured_at']) > iso(asof):
        raise ValueError('Reference unavailable at cutoff')
    if reference.get('source') != 'NASDAQ_HISTORICAL_QUOTES_CSV' or reference.get('currency') != 'USD':
        raise ValueError('Reference scope')
    if reference.get('normalization') != 'CLOSE_CENTS_HALF_UP_AND_INTEGER_VOLUME':
        raise ValueError('Reference normalization')
    item = validate_source_identity(reference['instrument'], reference['source_url'])
    if (reference.get('capture_method') != 'OPERATOR_DOWNLOAD_FROM_RENDERED_SOURCE_PAGE'
        or not re.fullmatch('[a-f0-9]{64}', reference.get('source_file_sha256', ''))):
        raise ValueError('Reference capture provenance')
    records = reference['records']
    if not isinstance(records, dict) or not 1 <= len(records) <= 370:
        raise ValueError('Reference coverage')
    for session, row in records.items():
        date.fromisoformat(session)
        if set(row) != {'close_sha256','volume_sha256'} or any(
            not isinstance(v,str) or not re.fullmatch('[a-f0-9]{64}',v) for v in row.values()):
            raise ValueError('Invalid reference fingerprints')
    available = provider_ready_sessions(item, min(records), max(records), reference['captured_at'])
    if not set(records) <= set(available):
        raise ValueError('Reference contains unavailable sessions')
    proof = reference.get('liquidity_evidence', {})
    n = proof.get('sessions')
    if (proof.get('method') != LIQUIDITY_METHOD or type(n) is not int or not 1 <= n <= 370
        or dec(proof.get('floor_usd', '0')) <= 0):
        raise ValueError('Invalid reference liquidity policy')
    days = sorted(records)[-n:]
    if (proof.get('session_dates') != days
        or proof.get('input_fingerprints_sha256') != digest([[d,records[d]] for d in days])
        or (type(proof.get('reference_pass')) is not bool if len(days)==n else proof.get('reference_pass') is not None)):
        raise ValueError('Reference liquidity evidence is not bound to its window')
    return reference


def init_checks(db):
    db.execute('''CREATE TABLE IF NOT EXISTS price_reference_checks(
       id TEXT PRIMARY KEY,run_id TEXT NOT NULL REFERENCES price_runs(id),
       checked_at TEXT NOT NULL,payload TEXT NOT NULL)''')
    db.commit()


def check_run(db, run_id, references, asof, *, instruments=None):
    cutoff = iso(asof)
    row = db.execute('SELECT mode,status,payload FROM price_runs WHERE id=?',(run_id,)).fetchone()
    if not row or tuple(row[:2]) != ('SOURCE','COMPLETE'):
        raise ValueError('Complete source run required')
    run = json.loads(row[2])
    if (run['id'] != run_id or run['mode'] != 'SOURCE' or run['status'] != 'COMPLETE'
        or run.get('range_contract') != 'END_EXCLUSIVE_V1' or iso(run['completed_at']) > cutoff
        or run['errors'] or not run['results'] or any(
            r['status'] != 'COMPLETE' or r['missing'] or r['revisions'] or r['bars'] != r['expected_sessions']
            for r in run['results'])):
        raise ValueError('Invalid source run')
    refs = {}
    for reference in references:
        validate_reference(reference, asof)
        instrument = reference['instrument']
        if instrument in refs:
            raise ValueError('Duplicate reference instrument')
        refs[instrument] = reference
    universe={r['instrument'] for r in run['results']}
    scope=universe if instruments is None else set(instruments)
    if not scope or not scope<=universe or set(refs) != scope:
        raise ValueError('Exact reference scope required')
    result, lineage, seen = [], [], set()
    for sid,mode,q,p,stamp,h in db.execute(
        'SELECT id,mode,request,payload,fetched_at,sha256 FROM price_snapshots WHERE run_id=?',(run_id,)):
        req, data = json.loads(q), json.loads(p)
        if mode != 'SOURCE' or sid not in run['snapshots'] or digest(data) != h or iso(stamp) > iso(run['completed_at']):
            raise ValueError('Source snapshot integrity')
        item = dict(symbol=req['symbol'],mic=req['mic_code'],currency='USD')
        instrument = identity(item)
        if instrument not in scope:continue
        key = (instrument, req['adjust'])
        if key in seen or instrument not in refs or req['adjust'] not in ('none','all'):
            raise ValueError('Unexpected or duplicate source series')
        seen.add(key)
        lineage.append([sid, h, digest(req), stamp])
        if req['adjust'] != 'none':
            continue
        expected = provider_ready_sessions(item,req['start_date'],
            str(date.fromisoformat(req['end_date'])-timedelta(days=1)),stamp)
        bars, missing = parse(data,item,'none',expected,stamp)
        if missing:
            raise ValueError('Incomplete source sessions')
        reference = refs[instrument]
        absent = sorted(set(bars) - reference['records'].keys())
        failures = {'close':[], 'volume':[]}
        for session, bar in bars.items():
            if session in absent:
                continue
            for field in failures:
                if bar[field] is None or fingerprint(instrument,session,field,bar[field]) != reference['records'][session][field+'_sha256']:
                    failures[field].append(session)
        proof = reference['liquidity_evidence']
        n = proof['sessions']; days = sorted(bars)[-n:]
        aligned = len(days)==n and days==proof['session_dates']
        provider_pass = None
        if aligned and all(bars[d]['volume'] is not None for d in days):
            provider_pass = sum(dec(bars[d]['close'])*dec(bars[d]['volume']) for d in days)/n >= dec(proof['floor_usd'])
        liquidity = dict(method=LIQUIDITY_METHOD, sessions=n, floor_usd=proof['floor_usd'],
            session_dates=days, aligned_window=aligned, reference_pass=proof['reference_pass'],
            provider_pass=provider_pass,
            status='UNVERIFIED' if not aligned or provider_pass is None or proof['reference_pass'] is None
                   else 'PASS' if provider_pass and proof['reference_pass'] else 'FAIL')
        result.append(dict(instrument=instrument,reference_id=reference['id'],
            source_url=reference['source_url'],reference_captured_at=reference['captured_at'],
            sessions_checked=len(bars)-len(absent),first_session=min(bars),last_session=max(bars),
            missing_reference_sessions=absent,close_mismatch_sessions=sorted(failures['close']),
            volume_mismatch_sessions=sorted(failures['volume']),
            closing_price_status='MISMATCH' if failures['close'] else 'INCOMPLETE' if absent else 'VERIFIED',
            liquidity=liquidity, volume_signal_eligible=False,
            status='MISMATCH' if any(failures.values()) else 'INCOMPLETE' if absent else 'EXACT_MATCH'))
    if seen != {(i,a) for i in refs for a in ('none','all')}:
        raise ValueError('Incomplete source snapshot scope')
    payload = dict(schema_version=VERSION,run_id=run_id,checked_at=cutoff.isoformat(),
        status='EXACT_MATCH' if all(r['status']=='EXACT_MATCH' for r in result) else 'MISMATCH' if any(r['status']=='MISMATCH' for r in result) else 'INCOMPLETE',
        instruments=sorted(result,key=lambda r:r['instrument']),provider_lineage=sorted(lineage),
        checked_scope=sorted(scope),excluded_scope=sorted(universe-scope),
        closing_price_status='VERIFIED' if all(r['closing_price_status']=='VERIFIED' for r in result) else 'UNVERIFIED',
        liquidity_status='PASS' if all(r['liquidity']['status']=='PASS' for r in result) else 'UNVERIFIED',
        volume_signal_eligible=False,
        reference_ids=sorted(r['id'] for r in references),decision_eligible=False,
        adjustment_semantics_verified=False,total_return_verified=False,
        scope='Exact closing-price/volume diagnostics plus separate same-window liquidity-floor checks; no volume tolerance inferred',
        market_values_exported=False,upstream_independence_verified=False)
    rid = digest(payload)
    init_checks(db)
    with db:
        db.execute('INSERT OR IGNORE INTO price_reference_checks VALUES(?,?,?,?)',
                   (rid,run_id,payload['checked_at'],canonical(payload)))
        saved = json.loads(db.execute('SELECT payload FROM price_reference_checks WHERE id=?',(rid,)).fetchone()[0])
        if digest(saved) != rid:
            raise RuntimeError('Reference check readback')
    return dict(id=rid,**saved)


def latest_check(db, run_id, asof):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='price_reference_checks'").fetchone():
        return {'status':'NOT_RUN'}
    row = db.execute('SELECT id,payload FROM price_reference_checks WHERE run_id=? AND checked_at<=? ORDER BY checked_at DESC,rowid DESC LIMIT 1',
                     (run_id,iso(asof).isoformat())).fetchone()
    if not row:
        return {'status':'NOT_RUN'}
    record = json.loads(row[1])
    if digest(record) != row[0] or record['run_id'] != run_id:
        raise ValueError('Reference check integrity')
    current = []
    for sid,h,q,stamp,p in db.execute('SELECT id,sha256,request,fetched_at,payload FROM price_snapshots WHERE run_id=?',(run_id,)):
        req=json.loads(q)
        instrument=identity(dict(symbol=req['symbol'],mic=req['mic_code'],currency='USD'))
        if record.get('checked_scope') is not None and instrument not in record['checked_scope']:continue
        if digest(json.loads(p)) != h:
            raise ValueError('Source changed after reference check')
        current.append([sid,h,digest(json.loads(q)),stamp])
    if sorted(current) != record['provider_lineage']:
        raise ValueError('Reference check no longer matches source')
    return dict(id=row[0],**record)

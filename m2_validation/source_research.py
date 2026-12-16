"""Read-only source diagnostics with frozen cutoffs and verified stored lineage.
Source discovery is not a qualified investment signal. Unknown public availability
is retained, and these outputs never enter the fixture decision engine.
"""
import json
import os
import re
import ssl
from datetime import date, datetime, timezone
from decimal import Decimal
from engine import digest, iso

# Existing source_writer.py discovery scope, including its fallback issuers.
EXPECTED_TICKERS = ('AAPL', 'MSFT', 'META', 'AMZN', 'WMT', 'XOM', 'JPM', 'LLY',
                    'CAT', 'LIN', 'NEE', 'PLD', 'CVX', 'SO', 'AMT', 'DUK')
FRED_SERIES = ('DGS2', 'DGS10', 'DFII10', 'DRTSCILM')
MAX_ROWS = 2000
COVERAGE_SQL = """
WITH visible AS (
 SELECT cik,accession,ticker,payload FROM m2_source.sec_filings
 WHERE mode='SOURCE' AND first_seen::timestamptz <= %s
), latest AS (
 SELECT DISTINCT ON (cik) cik,accession,payload FROM visible
 WHERE payload::jsonb->>'form' IN ('10-K','10-Q','10-K/A','10-Q/A','20-F','20-F/A')
 ORDER BY cik,payload::jsonb->>'report_period' DESC NULLS LAST,
          payload::jsonb->>'filed' DESC,accession DESC
)
SELECT f.ticker,count(DISTINCT f.accession),count(DISTINCT x.id),l.accession,
 l.payload::jsonb->>'report_period',count(DISTINCT x.id) FILTER (WHERE x.accession=l.accession)
FROM visible f LEFT JOIN m2_source.sec_facts x
 ON x.mode='SOURCE' AND x.cik=f.cik AND x.accession=f.accession AND x.first_seen::timestamptz <= %s
LEFT JOIN latest l ON l.cik=f.cik
GROUP BY f.ticker,l.accession,l.payload ORDER BY f.ticker LIMIT 101
"""
MACRO_SQL = """
SELECT o.identity,o.vintage,o.payload,b.id,b.sha256,b.payload
FROM m2_source.macro_observations o JOIN m2_source.macro_batches b ON b.id=o.batch_id
JOIN m2_source.macro_runs r ON r.id=b.run_id
WHERE o.mode='SOURCE' AND r.mode='SOURCE' AND b.source='FRED'
 AND (b.payload::jsonb->>'collected_at')::timestamptz <= %s
ORDER BY o.identity,o.vintage LIMIT 2001
"""
PREFLIGHT_SQL = """
SELECT current_user,current_database(),current_setting('transaction_read_only'),
count(*) FILTER (WHERE has_table_privilege(current_user,c.oid,'SELECT')),
count(*) FILTER (WHERE has_table_privilege(current_user,c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER,REFERENCES')),
has_schema_privilege(current_user,'m2_source','CREATE'),
has_schema_privilege(current_user,'m2_research','USAGE'),
pg_has_role(current_user,'neon_superuser','MEMBER')
FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname='m2_source' AND c.relkind='r'
"""


def summarize(db, asof=None, max_age_days=None):
    cutoff = iso(asof) if asof else datetime.now(timezone.utc)
    ages = max_age_days or {}
    if not isinstance(ages, dict) or any(k not in FRED_SERIES or type(v) is not int or v < 0 for k, v in ages.items()):
        raise ValueError('Explicit nonnegative source age settings required')
    rows = db.execute(COVERAGE_SQL, (cutoff, cutoff)).fetchall()
    if len(rows) > 100:
        raise ValueError('Issuer read budget exceeded')
    coverage, seen = [], set()
    for ticker, filings, facts, accession, period, latest_facts in rows:
        if ticker in seen:
            raise ValueError('Ambiguous issuer mapping')
        seen.add(ticker)
        coverage.append(dict(ticker=ticker, filings=int(filings), facts=int(facts),
                             latest_accession=accession, latest_report_period=period,
                             latest_filing_facts=int(latest_facts),
                             status='MISSING_CURRENT_FACTS' if not latest_facts else 'UNREVIEWED'))
    for ticker in sorted(set(EXPECTED_TICKERS) - seen):
        coverage.append(dict(ticker=ticker, filings=0, facts=0, latest_accession=None,
                             latest_report_period=None, latest_filing_facts=0, status='MISSING_FILINGS'))
    macro_rows = db.execute(MACRO_SQL, (cutoff,)).fetchall()
    if len(macro_rows) > MAX_ROWS:
        raise ValueError('Macro read budget exceeded')
    batches, candidates, errors, quarantined = {}, {}, [], set()
    excluded_after_cutoff = 0
    for identity, vintage, payload, bid, sha, batch_payload in macro_rows:
        record = json.loads(payload)
        series = record.get('series')
        if series not in FRED_SERIES:
            raise ValueError('Source series outside retained scope')
        try:
            captured = iso(json.loads(batch_payload)['collected_at'])
            if captured > cutoff:
                excluded_after_cutoff += 1
                continue
            if bid not in batches:
                batch = json.loads(batch_payload)
                if digest(batch) != sha:
                    raise ValueError('BATCH_HASH_MISMATCH')
                batches[bid] = (batch, sha)
            batch, cached_sha = batches[bid]
            if cached_sha != sha or digest(record) != vintage or batch['records'].get(identity) != record:
                raise ValueError('OBSERVATION_LINEAGE_MISMATCH')
            observed = date.fromisoformat(record['observed_date'])
            if record['source'] != 'FRED' or record['unit'] != 'Percent' or record['measure'] != 'Observation' or record['decision_eligible'] is not False:
                raise ValueError('INVALID_RECORD_SCOPE')
            if identity != f'FRED:{series}:{observed}:Observation' or record['source_url'] != f'https://fred.stlouisfed.org/series/{series}':
                raise ValueError('INVALID_RECORD_IDENTITY')
            value = Decimal(str(record['value']))
            if not value.is_finite() or observed > captured.date() or observed > cutoff.date():
                raise ValueError('INVALID_OBSERVATION')
            if record.get('public_available_at') and iso(record['public_available_at']) > captured:
                raise ValueError('INVALID_AVAILABILITY')
            item = dict(date=str(observed), value=str(value), unit='Percent',
                        age_days=(cutoff.date() - observed).days,
                        collected_at=captured.isoformat(), source_url=record['source_url'],
                        public_available_at=record.get('public_available_at'), vintage=vintage,
                        batch_id=bid, integrity='HASH_AND_LINK_VERIFIED', replay_eligible=False,
                        freshness='UNCONFIGURED' if series not in ages else
                        'STALE' if (cutoff.date() - observed).days > ages[series] else 'WITHIN_CONFIGURED_AGE')
            candidates.setdefault(series, []).append((observed, captured, item))
        except (ValueError, KeyError, TypeError, ArithmeticError):
            quarantined.add(series)
            errors.append(dict(series=series, code='INVALID_STORED_LINEAGE_OR_RECORD'))
    macro = {}
    for series, entries in candidates.items():
        if series in quarantined:
            continue
        latest = max((d, captured) for d, captured, _ in entries)
        selected = [item for d, captured, item in entries if (d, captured) == latest]
        if len({Decimal(item['value']) for item in selected}) != 1:
            quarantined.add(series)
            errors.append(dict(series=series, code='CONFLICTING_LATEST_VINTAGE'))
            continue
        macro[series] = sorted(selected, key=lambda item: (item['vintage'], item['batch_id']))[0]
    slope = None
    if all(k in macro for k in ('DGS2', 'DGS10')) and macro['DGS2']['date'] == macro['DGS10']['date']:
        slope = str(Decimal(macro['DGS10']['value']) - Decimal(macro['DGS2']['value']))
    return dict(schema_version='0.17', mode='SOURCE', asof=cutoff.isoformat(),
                decision_eligible=False, execution_authorized=False, replay_eligible=False,
                data_status='PARTIAL' if rows or macro else 'FAILED',
                coverage=sorted(coverage, key=lambda item: item['ticker']), macro=macro,
                curve_spread_pp=slope, missing_macro=sorted(set(FRED_SERIES) - macro.keys()),
                quarantined_series=sorted(quarantined), errors=errors,
                excluded_after_cutoff=excluded_after_cutoff,
                note='Stored source research as observed by the cutoff. Counts are discovery coverage; '
                     'hash checks establish stored integrity, not source authenticity. Original filing '
                     'review and public availability remain separate gates. No trade proposals.')


def connection_options(dsn):
    from psycopg.conninfo import conninfo_to_dict
    d = conninfo_to_dict(dsn)
    if set(d) - {'host', 'port', 'user', 'password', 'dbname', 'sslmode', 'channel_binding'}:
        raise ValueError('Unsupported connection parameters')
    if not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)*\.neon\.tech', d.get('host', '')) or d.get('user') != 'm2_analytics_reader' or d.get('dbname') != 'neondb' or not d.get('password') or d.get('port', '5432') != '5432':
        raise ValueError('Invalid reader connection scope')
    cafile = ssl.get_default_verify_paths().cafile
    if not cafile:
        raise ValueError('TLS trust store unavailable')
    d.update(sslmode='verify-full', sslrootcert=cafile, gssencmode='disable', connect_timeout=15)
    return d


def live_summary(asof=None, max_age_days=None):
    import psycopg
    options = connection_options(os.environ['M2_ANALYTICS_DATABASE_URL'])
    with psycopg.connect(**options, prepare_threshold=None) as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        db.execute("SET LOCAL statement_timeout='10s'")
        check = db.execute(PREFLIGHT_SQL).fetchone()
        if check != ('m2_analytics_reader', 'neondb', 'on', 9, 0, False, False, False):
            raise ValueError('Reader permissions differ from validated scope')
        return summarize(db, asof, max_age_days)

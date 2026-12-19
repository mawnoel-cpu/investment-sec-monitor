"""Bounded original iXBRL checks, separate from decision-eligible evidence.

This is a deliberately narrow parser, not an XBRL validator. Unsupported
transforms and dimensional contexts are disclosed rather than guessed.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
from contextlib import closing
from datetime import date
from decimal import Decimal, localcontext
from urllib.parse import urlparse

from defusedxml.ElementTree import iterparse
from engine import canonical, connect, digest, iso
from sec_adapter import ACC, CIK, TAGS, SecClient, init_sec, now, url_filing

VERSION = 'm2-original-filing-2'
XBRLI = 'http://www.xbrl.org/2003/instance'
IX = {'http://www.xbrl.org/2013/inlineXBRL', 'http://www.xbrl.org/2008/inlineXBRL'}
XSI = 'http://www.w3.org/2001/XMLSchema-instance'
TRANSFORMS = {
    'http://www.xbrl.org/inlineXBRL/transformation/2011-07-31',
    'http://www.xbrl.org/inlineXBRL/transformation/2015-02-26',
    'http://www.xbrl.org/inlineXBRL/transformation/2020-02-12',
    'http://www.xbrl.org/inlineXBRL/transformation/2022-02-16',
}


def split_name(tag):
    if tag.startswith('{'):
        return tag[1:].split('}', 1)
    return '', tag


def qname(value, namespaces):
    bits = value.split(':')
    if len(bits) != 2 or bits[0] not in namespaces:
        raise ValueError('Unbound QName')
    return namespaces[bits[0]], bits[1]


def taxonomy(uri):
    if re.fullmatch(r'https?://fasb.org/us-gaap/\d{4}(?:-\d{2}-\d{2})?', uri):
        return 'us-gaap'
    if re.fullmatch(r'https?://xbrl.ifrs.org/taxonomy/\d{4}-\d{2}-\d{2}/ifrs-full', uri):
        return 'ifrs-full'
    if re.fullmatch(r'https?://xbrl.sec.gov/dei/\d{4}(?:-\d{2}-\d{2})?', uri):
        return 'dei'
    return None


def fact_text(node, _nested=False):
    parts = [node.text or '']
    for child in node:
        uri, name = split_name(child.tag)
        if not (uri in IX and name == 'exclude'):
            if name in ('script', 'style'):
                raise ValueError('Executable markup in fact')
            parts.append(fact_text(child, True))
        parts.append(child.tail or '')
    value=''.join(parts)
    return value if _nested else value.strip()


def numeric(node, namespaces):
    if node.get(f'{{{XSI}}}nil') in ('true', '1'):
        raise ValueError('Nil fact')
    if node.get('continuedAt') or node.get('escape'):
        raise ValueError('Unsupported continued or escaped numeric fact')
    text = fact_text(node)
    fmt = node.get('format')
    if fmt:
        uri, transform = qname(fmt, namespaces)
        if uri not in TRANSFORMS:
            raise ValueError('Unsupported transform namespace')
        if transform in ('fixed-zero', 'zerodash'):
            if transform == 'zerodash' and text not in ('-', '\u2013', '\u2014'):
                raise ValueError('Invalid zero dash')
            text = '0'
        elif transform in ('num-dot-decimal', 'numdotdecimal'):
            # Whitespace/comma separators; decimal point is explicit.
            if not re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:[,\s\u00a0][0-9]{3})+)(?:\.[0-9]+)?|\.[0-9]+', text):
                raise ValueError('Unsupported numeric lexical form')
            text = re.sub(r'[,\s\u00a0]', '', text)
        else:
            raise ValueError('Unsupported numeric transform')
    if len(text) > 100 or not re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)', text):
        raise ValueError('Invalid numeric value')
    scale = node.get('scale', '0')
    decimals = node.get('decimals')
    if not re.fullmatch(r'-?\d{1,2}', scale) or not -12 <= int(scale) <= 12:
        raise ValueError('Unsupported scale')
    if decimals != 'INF' and (decimals is None or not re.fullmatch(r'-?\d{1,2}', decimals)):
        raise ValueError('Missing or unsupported decimals')
    if node.get('sign') not in (None, '-'):
        raise ValueError('Unsupported sign')
    with localcontext() as ctx:
        ctx.prec = 128
        value = Decimal(text) * (Decimal(10) ** int(scale))
        if node.get('sign') == '-':
            if value < 0:
                raise ValueError('Double negative fact')
            value = -value
    return format(value, 'f')


def identity_text(node, namespaces, tag):
    text = fact_text(node)
    if node.get('continuedAt'):
        raise ValueError('Continued identity fact unsupported')
    fmt = node.get('format')
    if not fmt:
        return text
    uri, name = qname(fmt, namespaces)
    if tag != 'DocumentPeriodEndDate' or uri not in TRANSFORMS:
        raise ValueError('Unsupported identity transform: ' + tag + ' ' + name)
    # Supported, unambiguous four-digit-year subsets of the XII registry.
    if name in ('date-monthname-day-year-en', 'datemonthdayyearen'):
        match = re.fullmatch(r'([A-Za-z]+)[\s\u00a0]+(\d{1,2})(?:,|\s)*[\s\u00a0]+(\d{4})', text)
        if not match:
            raise ValueError('Unsupported English report date')
        month, day, year = match.groups()
        months = {m: i for i, m in enumerate(('january','february','march','april','may','june','july','august','september','october','november','december'), 1)}
        months.update({m[:3]: i for m, i in list(months.items())})
        if month.lower() not in months:
            raise ValueError('Unknown report month')
        return date(int(year), months[month.lower()], int(day)).isoformat()
    if name in ('date-month-day-year', 'datemonthdayyear'):
        match = re.fullmatch(r'(\d{1,2})[/ .-](\d{1,2})[/ .-](\d{4})', text)
        if match:
            month, day, year = map(int, match.groups())
            return date(year, month, day).isoformat()
    if name in ('date-year-month-day', 'dateyearmonthday'):
        match = re.fullmatch(r'(\d{4})[/ .-](\d{1,2})[/ .-](\d{1,2})', text)
        if match:
            year, month, day = map(int, match.groups())
            return date(year, month, day).isoformat()
    raise ValueError('Unsupported identity date transform: ' + name)


def measure(node, namespaces):
    uri, name = qname((node.text or '').strip(), namespaces)
    if uri == 'http://www.xbrl.org/2003/iso4217' and re.fullmatch('[A-Z]{3}', name):
        return name
    if uri == XBRLI and name in ('shares', 'pure'):
        return name
    raise ValueError('Unsupported unit')


def parse_document(content, filing):
    cik, accession = filing['cik'], filing['accession']
    if not CIK.fullmatch(cik) or not ACC.fullmatch(accession):
        raise ValueError('Invalid filing identity')
    if filing['form'] not in ('10-Q', '10-K', '10-Q/A', '10-K/A', '20-F', '20-F/A'):
        raise ValueError('Unsupported filing form')
    report = date.fromisoformat(filing['report_period']).isoformat()
    if not isinstance(content, bytes) or not 0 < len(content) <= 20_000_000:
        raise ValueError('Invalid document byte size')
    namespaces = {}
    count = 0
    # Only the inert HTML5 doctype is allowed. No DTD or entity resolution.
    parsed_bytes = re.sub(br'<!DOCTYPE\s+html\s*>', b'', content, flags=re.I)
    parser = iterparse(io.BytesIO(parsed_bytes), events=('start-ns', 'start', 'end'),
                       forbid_dtd=True, forbid_entities=True, forbid_external=True)
    for event, obj in parser:
        if event == 'start-ns':
            prefix, uri = obj
            if prefix in namespaces and namespaces[prefix] != uri:
                raise ValueError('Namespace rebinding unsupported')
            namespaces[prefix] = uri
        elif event == 'start':
            count += 1
            if count > 250_000:
                raise ValueError('Document element budget exceeded')
    root = parser.root
    contexts = {}
    for context in root.iter(f'{{{XBRLI}}}context'):
        cid = context.get('id')
        if not cid or cid in contexts:
            raise ValueError('Duplicate or missing context ID')
        identifiers = context.findall(f'{{{XBRLI}}}entity/{{{XBRLI}}}identifier')
        if len(identifiers) != 1:
            raise ValueError('Ambiguous context entity')
        identifier = identifiers[0]
        entity = (identifier.text or '').strip()
        if identifier.get('scheme') != 'http://www.sec.gov/CIK' or not entity.isdigit():
            contexts[cid] = None
            continue
        if entity.zfill(10) != cik or next(context.iter(f'{{{XBRLI}}}segment'), None) is not None or next(context.iter(f'{{{XBRLI}}}scenario'), None) is not None:
            contexts[cid] = None
            continue
        period = context.find(f'{{{XBRLI}}}period')
        if period is None:
            raise ValueError('Missing context period')
        instant = period.find(f'{{{XBRLI}}}instant')
        start = period.find(f'{{{XBRLI}}}startDate')
        end = period.find(f'{{{XBRLI}}}endDate')
        if instant is not None and len(period) == 1:
            context_value = (None, date.fromisoformat(instant.text.strip()).isoformat())
        elif start is not None and end is not None and len(period) == 2:
            context_value = (date.fromisoformat(start.text.strip()).isoformat(), date.fromisoformat(end.text.strip()).isoformat())
            if context_value[0] > context_value[1]:
                raise ValueError('Reversed duration')
        else:
            raise ValueError('Unsupported context period')
        contexts[cid] = context_value
    units = {}
    for unit in root.iter(f'{{{XBRLI}}}unit'):
        uid = unit.get('id')
        if not uid or uid in units:
            raise ValueError('Duplicate or missing unit ID')
        try:
            direct = unit.findall(f'{{{XBRLI}}}measure')
            if len(direct) == 1 and len(unit) == 1:
                units[uid] = measure(direct[0], namespaces)
            else:
                numerator = unit.findall(f'{{{XBRLI}}}divide/{{{XBRLI}}}unitNumerator/{{{XBRLI}}}measure')
                denominator = unit.findall(f'{{{XBRLI}}}divide/{{{XBRLI}}}unitDenominator/{{{XBRLI}}}measure')
                if len(numerator) != 1 or len(denominator) != 1:
                    raise ValueError('Unsupported compound unit')
                units[uid] = measure(numerator[0], namespaces) + '/' + measure(denominator[0], namespaces)
        except ValueError:
            units[uid] = None
    facts, issues, identities = {}, [], {}
    for node in root.iter():
        uri, kind = split_name(node.tag)
        if uri not in IX or kind not in ('nonNumeric', 'nonFraction'):
            continue
        tax_uri, tag = qname(node.get('name', ''), namespaces)
        tax = taxonomy(tax_uri)
        cid = node.get('contextRef')
        if cid not in contexts:
            raise ValueError('Unknown fact context')
        period = contexts[cid]
        if period is None:
            continue
        if kind == 'nonNumeric' and tax == 'dei' and tag in ('EntityCentralIndexKey', 'DocumentPeriodEndDate', 'DocumentType'):
            identities.setdefault(tag, set()).add(identity_text(node, namespaces, tag))
        if kind != 'nonFraction' or tax not in ('us-gaap', 'ifrs-full') or tag not in TAGS:
            continue
        start, end = period
        if end > report:
            issues.append({'tag': tag, 'context_id': cid, 'reason': 'After report period'})
            continue
        unit = units.get(node.get('unitRef'))
        try:
            if unit is None:
                raise ValueError('Unsupported or missing unit')
            value = numeric(node, namespaces)
        except ValueError as exc:
            issues.append({'tag': tag, 'context_id': cid, 'reason': str(exc)})
            continue
        key = digest([cik, accession, tax, tag, unit, start, end])
        row = dict(cik=cik, accession=accession, taxonomy=tax, tag=tag, unit=unit,
                   start=start, end=end, value=value, context_ids=[cid], decimals=node.get('decimals'),
                   original_url=filing['original_url'], decision_eligible=False)
        if key in facts:
            if Decimal(facts[key]['value']) != Decimal(value):
                raise ValueError('Conflicting consolidated original facts')
            facts[key]['context_ids'] = sorted(set(facts[key]['context_ids'] + [cid]))
        else:
            facts[key] = row
    if identities.get('EntityCentralIndexKey') not in ({cik}, {str(int(cik))}):
        raise ValueError('Original document CIK mismatch or absent')
    if identities.get('DocumentPeriodEndDate') != {report} or identities.get('DocumentType') != {filing['form'].removesuffix('/A')}:
        raise ValueError('Original document form or period mismatch')
    if not any(row['end'] == report for row in facts.values()):
        raise ValueError('No current consolidated selected facts')
    return {'facts': facts, 'issues': issues, 'document_sha256': hashlib.sha256(content).hexdigest(),
            'parser_version': VERSION, 'decision_eligible': False}


def reconcile(parsed, reported):
    matches, missing, conflicts = [], [], []
    for rid, record in reported.items():
        key = digest([record[k] for k in ('cik', 'accession', 'taxonomy', 'tag', 'unit', 'start', 'end')])
        original = parsed['facts'].get(key)
        if original is None:
            missing.append(rid)
        elif Decimal(str(record['value'])) != Decimal(original['value']):
            conflicts.append(rid)
        else:
            matches.append(rid)
    return dict(matched=sorted(matches), missing=sorted(missing), conflicting=sorted(conflicts))


def init_reviews(db):
    init_sec(db)
    db.executescript('''CREATE TABLE IF NOT EXISTS sec_document_reviews(
        id TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode IN ('SOURCE','FIXTURE')),
        cik TEXT NOT NULL, accession TEXT NOT NULL, retrieved_at TEXT NOT NULL,
        sha256 TEXT NOT NULL, payload TEXT NOT NULL,
        FOREIGN KEY(mode,cik,accession) REFERENCES sec_filings(mode,cik,accession));''')


def verify_filing(db, cik, accession, *, mode='SOURCE', client=None, clock=now):
    if mode not in ('SOURCE', 'FIXTURE'):
        raise ValueError('Invalid mode')
    if mode == 'SOURCE' and client is not None:
        raise ValueError('SOURCE cannot use fixture transport')
    row = db.execute('SELECT payload,first_seen FROM sec_filings WHERE mode=? AND cik=? AND accession=?', (mode, cik, accession)).fetchone()
    if not row:
        raise ValueError('Stored filing required')
    filing = json.loads(row[0])
    url = urlparse(filing['original_url'])
    prefix = f'/Archives/edgar/data/{int(cik)}/{accession.replace("-", "")}/'
    document = url.path.removeprefix(prefix)
    if filing['cik'] != cik or filing['accession'] != accession or filing['decision_eligible'] is not False or url_filing(cik, accession, document) != filing['original_url']:
        raise ValueError('Stored filing identity or URL mismatch')
    owned = mode == 'SOURCE'
    if owned:
        client = SecClient(os.environ.get('SEC_CONTACT_EMAIL', ''))
    if client is None:
        raise ValueError('Fixture transport required')
    try:
        content = client.get_filing(cik, accession, document)
    finally:
        if owned:
            client.close()
    stamp = clock()
    if iso(stamp) < iso(row[1]) or filing.get('accepted_at') and iso(stamp) < iso(filing['accepted_at']):
        raise ValueError('Retrieval precedes filing discovery or acceptance')
    parsed = parse_document(content, filing)
    reported = {rid: json.loads(payload) for rid, payload in db.execute('SELECT id,payload FROM sec_facts WHERE mode=? AND cik=? AND accession=?', (mode, cik, accession))}
    compared = reconcile(parsed, reported)
    status = 'CONFLICT' if compared['conflicting'] else 'PARTIAL' if compared['missing'] or parsed['issues'] or not reported else 'COMPLETE'
    content_key = digest([mode, cik, accession, VERSION, parsed['document_sha256'], digest(reported)])
    receipt = dict(id=content_key, mode=mode, cik=cik, accession=accession, ticker=filing['ticker'],
                   status=status, retrieved_at=stamp, original_url=filing['original_url'],
                   accepted_at=filing.get('accepted_at'), public_available_at=None,
                   replay_eligible=False, execution_authorized=False,
                   verification_scope='Selected original numeric facts; no thesis, audit or historical availability certification',
                   **parsed, reconciliation=compared)
    # Key represents immutable content. A repeat returns the first verified receipt.
    old = db.execute('SELECT payload,sha256 FROM sec_document_reviews WHERE id=?', (content_key,)).fetchone()
    if old:
        if digest(json.loads(old[0])) != old[1]:
            raise ValueError('Stored review hash mismatch')
        return json.loads(old[0])
    with db:
        payload = canonical(receipt)
        db.execute('INSERT INTO sec_document_reviews VALUES(?,?,?,?,?,?,?)', (content_key, mode, cik, accession, stamp, digest(receipt), payload))
        saved = db.execute('SELECT payload,sha256 FROM sec_document_reviews WHERE id=?', (content_key,)).fetchone()
        if not saved or tuple(saved) != (payload, digest(receipt)):
            raise RuntimeError('Original review readback failed')
    saved = db.execute('SELECT payload,sha256 FROM sec_document_reviews WHERE id=?', (content_key,)).fetchone()
    if not saved or digest(json.loads(saved[0])) != saved[1]:
        raise RuntimeError('Original review postcommit verification failed')
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True)
    parser.add_argument('--cik', required=True)
    parser.add_argument('--accession', required=True)
    args = parser.parse_args()
    with closing(connect(args.db)) as db:
        init_reviews(db)
        receipt = verify_filing(db, args.cik, args.accession)
    print(canonical({k: v for k, v in receipt.items() if k != 'facts'}))
    return 0 if receipt['status'] == 'COMPLETE' else 1


def verified_facts(db,cik,accession,asof):
    """Read current SOURCE facts only after checking original-document lineage."""
    cutoff=iso(asof)
    row=db.execute("SELECT payload,first_seen FROM sec_filings WHERE mode='SOURCE' AND cik=? AND accession=?",(cik,accession)).fetchone()
    if not row or iso(row[1])>cutoff:raise ValueError('Source filing unavailable at cutoff')
    filing=json.loads(row[0])
    reported={rid:json.loads(p) for rid,p,seen in db.execute("SELECT id,payload,first_seen FROM sec_facts WHERE mode='SOURCE' AND cik=? AND accession=?",(cik,accession)) if iso(seen)<=cutoff}
    valid=[]
    for rid,p,h in db.execute("SELECT id,payload,sha256 FROM sec_document_reviews WHERE mode='SOURCE' AND cik=? AND accession=?",(cik,accession)):
        review=json.loads(p)
        if digest(review)!=h:raise ValueError('Original review integrity failure')
        if iso(review['retrieved_at'])>cutoff:continue
        key=digest(['SOURCE',cik,accession,review['parser_version'],review['document_sha256'],digest(reported)])
        if rid!=key or review['id']!=rid or review['original_url']!=filing['original_url']:
            raise ValueError('Original review lineage mismatch')
        if review['status']=='COMPLETE' and not review['issues'] and reconcile(review,reported)==review['reconciliation']:
            valid.append(review)
    if not valid or not reported:raise ValueError('One reconciled original source report required')
    # A source packet and an independently repaired original may both provide
    # valid receipts for the same accession. Accept only if their verified
    # numeric fact sets agree; retain deterministic latest-review lineage.
    if len(valid)>1:
        fact_hashes={digest(v['facts']) for v in valid}
        if len(fact_hashes)!=1:
            raise ValueError('Conflicting independently reconciled originals for accession')
    review=max(valid,key=lambda v:(v['retrieved_at'],v['id']))
    if review['reconciliation']['missing'] or review['reconciliation']['conflicting']:raise ValueError('Unreconciled original facts')
    return filing,list(review['facts'].values()),review['id']


if __name__ == '__main__':
    raise SystemExit(main())

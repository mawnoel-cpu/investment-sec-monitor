import base64
import json
import unittest
import zlib
from unittest.mock import MagicMock, patch

from engine import canonical, digest
import practice_store as store


class PrivateStoreTests(unittest.TestCase):
    def test_oversize_source_roundtrip_preserves_provenance_and_identity(self):
        text = 'Original filing evidence. ' * 1_100_000
        import hashlib
        document = {'text': text, 'text_sha256': hashlib.sha256(text.encode()).hexdigest(),
                    'exhibits': [{'text': 'Subsequent earnings evidence'}]}
        packet = {'documents': [document], 'tables': {}, 'schema_version': 1}
        self.assertGreater(len(canonical(packet).encode()), store.MAX_STORED_BYTES)
        encoded = store.encode_payload('source_packet', packet)
        self.assertLess(len(encoded.encode()), store.MAX_STORED_BYTES)
        restored = store.decode_payload(encoded)
        self.assertEqual(restored, packet)
        self.assertEqual(digest(restored), digest(packet))
        self.assertEqual(digest(['source_packet', 'm2-current', restored]),
                         digest(['source_packet', 'm2-current', packet]))

    def test_legacy_small_artifacts_and_node_publications_stay_compatible(self):
        payload = {'endpoints': {'/api/v1/storage': {'status': 'fixture'}}}
        self.assertEqual(store.decode_payload(canonical(payload)), payload)
        with patch.object(store, 'COMPRESS_THRESHOLD', 1):
            self.assertEqual(store.encode_payload('publication', payload), canonical(payload))
            self.assertEqual(store.encode_payload('configuration', payload), canonical(payload))

    def test_research_compression_is_lossless(self):
        payload = {'original': 'évidence ' * 10000}
        with patch.object(store, 'COMPRESS_THRESHOLD', 1):
            encoded = store.encode_payload('research', payload)
        self.assertEqual(json.loads(encoded)['_m2_storage'], store.ENCODING)
        self.assertEqual(store.decode_payload(encoded), payload)

    def test_corrupt_unknown_trailing_and_oversize_envelopes_fail(self):
        raw = canonical({'x': 'evidence' * 200}).encode()
        compressed = zlib.compress(raw)
        envelope = {'_m2_storage': store.ENCODING, 'bytes': len(raw),
                    'data': base64.b64encode(compressed).decode()}
        cases = [dict(envelope, bytes=1), dict(envelope, bytes=True),
                 dict(envelope, bytes=store.MAX_EXPANDED_BYTES + 1),
                 dict(envelope, _m2_storage='future-format'), dict(envelope, data='!'),
                 dict(envelope, data=base64.b64encode(compressed[:-1]).decode()),
                 dict(envelope, data=base64.b64encode(compressed + b'trailing').decode())]
        for item in cases:
            with self.subTest(item={k:v for k,v in item.items() if k != 'data'}):
                with self.assertRaises((ValueError, zlib.error)):
                    store.decode_payload(canonical(item))

    def test_expanded_and_stored_limits_and_reserved_marker(self):
        with patch.object(store, 'MAX_EXPANDED_BYTES', 5):
            self.assertRaises(ValueError, store.encode_payload, 'research', {'x': 'large'})
        with patch.object(store, 'MAX_STORED_BYTES', 5):
            self.assertRaises(ValueError, store.encode_payload, 'publication', {'x': 'large'})
        self.assertRaises(ValueError, store.encode_payload, 'research', {'_m2_storage': 'reserved'})

    def test_existing_plain_artifact_deduplicates_after_encoding_upgrade(self):
        payload = {'text': 'original ' * 1000}
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = ('source_packet', 'm2-current', canonical(payload), digest(payload))
        with patch.object(store, 'connection') as connection, patch.object(store, 'COMPRESS_THRESHOLD', 1):
            connection.return_value.__enter__.return_value = db
            key = store.put('source_packet', 'm2-current', payload)
        self.assertEqual(key, digest(['source_packet', 'm2-current', payload]))
        insert = next(c for c in db.execute.call_args_list if c.args[0].startswith('INSERT'))
        self.assertIn('ON CONFLICT(id) DO NOTHING', insert.args[0])
        self.assertEqual(store.decode_payload(insert.args[1][3]), payload)

    def test_get_rejects_changed_hash_or_identity_after_decompression(self):
        payload = {'text': 'original ' * 1000}
        with patch.object(store, 'COMPRESS_THRESHOLD', 1):
            body = store.encode_payload('source_packet', payload)
        key = digest(['source_packet', 'm2-current', payload])
        db = MagicMock()
        with patch.object(store, 'connection') as connection:
            connection.return_value.__enter__.return_value = db
            db.execute.return_value.fetchone.return_value = (key, body, digest(payload))
            self.assertEqual(store.get('source_packet', 'm2-current'), payload)
            for row in [(key, body, 'bad'), ('bad', body, digest(payload))]:
                db.execute.return_value.fetchone.return_value = row
                self.assertRaises(RuntimeError, store.get, 'source_packet', 'm2-current')

    def test_store_outage_stops_before_any_source_download(self):
        from validation import complete_sources
        with patch.object(complete_sources, 'assert_available', side_effect=RuntimeError('quota')), \
             patch.object(complete_sources, 'collect') as sec, \
             patch.object(complete_sources, 'collect_prices') as prices:
            self.assertRaises(RuntimeError, complete_sources.run)
        sec.assert_not_called()
        prices.assert_not_called()

    def test_collector_preserves_annual_later_and_exhibit_bodies(self):
        import hashlib
        import os
        from validation import complete_sources as collector
        db = MagicMock()
        def filings(sql, args=()):
            if 'sqlite_master' in sql:
                return []
            cik = args[0] if args else '0000034088'
            records = [dict(cik=cik, accession=cik+'-annual', form='10-K',
                            report_period='2025-12-31', filed='2026-02-01')]
            if args:
                records.append(dict(cik=cik, accession=cik+'-later', form='8-K',
                                    report_period='2026-02-02', filed='2026-02-02'))
            return [(canonical(f),) for f in records]
        db.execute.side_effect = filings
        def document(client, filing):
            text = 'Verified original body '+filing['accession']
            return {**filing, 'text': text,
                    'text_sha256': hashlib.sha256(text.encode()).hexdigest(),
                    'exhibits': [{'text': 'Retained earnings exhibit'}]}
        runs = []
        def collect(db, universe, since):
            result = {'id': digest(universe), 'status': 'COMPLETE'}
            runs.append(result)
            return result
        with patch.dict(os.environ, {'SEC_CONTACT_EMAIL': 'fixture@example.test'}), \
             patch.object(collector, 'assert_available'), \
             patch.object(collector, 'connect', return_value=db), \
             patch.object(collector, 'init_reviews'), patch.object(collector, 'init_prices'), \
             patch.object(collector, 'SecClient'), \
             patch.object(collector, 'collect', side_effect=collect), \
             patch.object(collector, 'collect_prices', return_value={'status': 'COMPLETE'}), \
             patch.object(collector, 'verify_filing', return_value={k: 'fixture' for k in ('id','cik','accession','status','reconciliation')}), \
             patch.object(collector, 'document', side_effect=document), \
             patch.object(collector, 'put', return_value='fixture') as put, patch('builtins.print'):
            collector.run()
        packet = put.call_args.args[2]
        self.assertEqual(packet['sec_run'], runs[-1], 'Historical XOM must not supersede the current SEC universe')
        self.assertEqual(packet['sec_run']['id'], digest(collector.ISSUERS))
        self.assertEqual(len(packet['documents']), 9)
        for document in packet['documents']:
            self.assertTrue(document['text'])
            self.assertEqual(hashlib.sha256(document['text'].encode()).hexdigest(), document['text_sha256'])
            self.assertEqual(document['exhibits'], [{'text': 'Retained earnings exhibit'}])


if __name__ == '__main__':
    unittest.main()

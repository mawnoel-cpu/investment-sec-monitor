import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
import app
from security import MAX_BODY

TOKEN='synthetic-test-token-0123456789-abcdef'


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{'M2_API_TOKEN':'','M2_ALLOWED_HOSTS':'localhost,127.0.0.1,::1','M2_READ_DATABASE_URL':''})
        self.env.start();self.addCleanup(self.env.stop)
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.db=patch.object(app,'DB',Path(self.tmp.name)/'test.sqlite')
        self.db.start();self.addCleanup(self.db.stop)

    def client(self,remote=False,https=False):
        return TestClient(app.app,base_url=('https' if https else 'http')+'://localhost',client=('203.0.113.1' if remote else '127.0.0.1',50000))

    def test_local_access_and_security_headers(self):
        response=self.client().get('/api/v1/access')
        self.assertEqual(response.status_code,200)
        self.assertFalse(response.json()['execution_authorized'])
        self.assertEqual(response.headers['cache-control'],'no-store')
        self.assertEqual(response.headers['x-frame-options'],'DENY')
        self.assertNotIn('unsafe-inline',response.headers['content-security-policy'])
        self.assertTrue(response.headers['x-request-id'])

    def test_remote_requires_configured_access(self):
        self.assertEqual(self.client(remote=True,https=True).get('/api/v1/access').status_code,503)

    def test_token_applies_to_local_api_too(self):
        with patch.dict(os.environ,{'M2_API_TOKEN':TOKEN}):
            c=self.client()
            self.assertEqual(c.get('/api/v1/access').status_code,401)
            self.assertEqual(c.get('/api/v1/access',headers={'Authorization':'Bearer '+TOKEN}).status_code,200)
            self.assertEqual(c.get('/api/v1/access',params={'token':TOKEN}).status_code,401)

    def test_remote_requires_https(self):
        with patch.dict(os.environ,{'M2_API_TOKEN':TOKEN}):
            self.assertEqual(self.client(remote=True).get('/api/v1/access',headers={'Authorization':'Bearer '+TOKEN}).status_code,400)
            self.assertEqual(self.client(remote=True,https=True).get('/api/v1/access',headers={'Authorization':'Bearer '+TOKEN}).status_code,200)

    def test_forwarded_headers_cannot_bypass_boundary(self):
        response=self.client(remote=True).get('/api/v1/access',headers={'X-Forwarded-For':'127.0.0.1','X-Forwarded-Proto':'https'})
        self.assertEqual(response.status_code,503)

    def test_host_and_origin_must_match(self):
        self.assertEqual(self.client().get('/api/v1/access',headers={'Host':'attacker.invalid'}).status_code,400)
        for origin in ('https://attacker.invalid','null','http://localhost:9999','http://localhost@attacker.invalid'):
            self.assertEqual(self.client().post('/api/v1/opportunity-research',headers={'Origin':origin},json={}).status_code,403)
        self.assertEqual(self.client().get('/api/v1/access',headers={'Origin':'http://localhost'}).status_code,200)

    def test_wrong_credentials_do_not_echo_tokens(self):
        with patch.dict(os.environ,{'M2_API_TOKEN':TOKEN}):
            response=self.client().get('/api/v1/access',headers={'Authorization':'Bearer wrong'})
            self.assertEqual(response.status_code,401)
            self.assertNotIn(TOKEN,response.text)
            self.assertNotIn('wrong',response.text)

    def test_short_configured_token_fails_closed(self):
        with patch.dict(os.environ,{'M2_API_TOKEN':'short'}):
            self.assertEqual(self.client().get('/api/v1/access').status_code,503)

    def test_body_limit_for_fixed_and_chunked_content(self):
        c=self.client()
        self.assertEqual(c.post('/api/v1/opportunity-research',content=b'x'*(MAX_BODY+1)).status_code,413)
        self.assertEqual(c.post('/api/v1/opportunity-research',content=iter([b'x'*MAX_BODY,b'x']),headers={'Transfer-Encoding':'chunked'}).status_code,413)

    def test_static_shell_works_without_exposing_data_or_token(self):
        with patch.dict(os.environ,{'M2_API_TOKEN':TOKEN}):
            c=self.client()
            for path in ('/','/static/app.js','/static/style.css'):
                response=c.get(path)
                self.assertEqual(response.status_code,200)
                self.assertNotIn(TOKEN,response.text)
            self.assertNotIn('<script>',c.get('/').text)
            self.assertNotIn('<style>',c.get('/').text)
            self.assertEqual(c.get('/api/v1/storage').status_code,401)

    def test_review_get_does_not_create_schema(self):
        from engine import connect
        with self.client() as c:
            self.assertEqual(c.get('/api/v1/filing-reviews').json()['reviews'],[])
        db=connect(app.DB)
        try:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='sec_document_reviews'").fetchone())
        finally:db.close()

    def test_no_order_endpoint(self):
        self.assertEqual(self.client().post('/api/v1/orders',json={}).status_code,404)

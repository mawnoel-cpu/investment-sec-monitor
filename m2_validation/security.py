"""Single-user research boundary. Production identity and tenancy remain separate gates."""
import ipaddress
import json
import os
import secrets
import uuid
from urllib.parse import urlsplit

MAX_BODY = 262144
PUBLIC_PATHS = frozenset(('/', '/static/app.js', '/static/style.css'))


class ResearchBoundary:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        request_id = str(uuid.uuid4())
        headers = {}
        for key, value in scope['headers']:
            headers.setdefault(key.lower(), []).append(value.decode('latin1'))

        async def secure_send(message):
            if message['type'] == 'http.response.start':
                standard = {
                    b'cache-control': b'no-store', b'x-content-type-options': b'nosniff',
                    b'x-frame-options': b'DENY', b'referrer-policy': b'no-referrer',
                    b'x-request-id': request_id.encode(),
                    b'content-security-policy': b"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
                }
                if scope['scheme'] == 'https':
                    standard[b'strict-transport-security'] = b'max-age=31536000'
                message['headers'] = [(k,v) for k,v in message.get('headers',[]) if k.lower() not in standard] + list(standard.items())
            await send(message)

        async def reject(status, detail):
            body = json.dumps(dict(detail=detail, request_id=request_id)).encode()
            await secure_send(dict(type='http.response.start',status=status,headers=[(b'content-type',b'application/json')]))
            await secure_send(dict(type='http.response.body',body=body))

        host_values = headers.get(b'host', [])
        if len(host_values) != 1 or any(c.isspace() for c in host_values[0]):
            return await reject(400,'Invalid host')
        try:
            authority = urlsplit('//' + host_values[0])
            hostname, port = authority.hostname, authority.port
            if authority.username or authority.password or authority.path or authority.query or authority.fragment:
                raise ValueError('Invalid authority')
        except ValueError:
            return await reject(400,'Invalid host')
        allowed = {x.strip().lower() for x in os.environ.get('M2_ALLOWED_HOSTS','localhost,127.0.0.1,::1').split(',') if x.strip()}
        if hostname not in allowed or '*' in allowed:
            return await reject(400,'Host not allowed')
        try:
            local = ipaddress.ip_address((scope.get('client') or ('',))[0]).is_loopback
        except ValueError:
            local = False
        token = os.environ.get('M2_API_TOKEN','')
        if token and len(token) < 32:
            return await reject(503,'Research access configuration incomplete')
        if not local:
            if not token:
                return await reject(503,'Remote research access is not configured')
            if scope['scheme'] != 'https':
                return await reject(400,'HTTPS required')
        origins = headers.get(b'origin', [])
        if origins:
            try:
                origin = urlsplit(origins[0])
                expected_port = port or (443 if scope['scheme']=='https' else 80)
                actual_port = origin.port or (443 if origin.scheme=='https' else 80)
                valid_origin = len(origins)==1 and origin.scheme==scope['scheme'] and origin.hostname==hostname and actual_port==expected_port and not origin.username and not origin.password and not origin.path and not origin.query and not origin.fragment
            except ValueError:
                valid_origin = False
            if not valid_origin:
                return await reject(403,'Cross-origin research request denied')
        if token and scope['path'] not in PUBLIC_PATHS:
            auth = headers.get(b'authorization', [])
            if len(auth)!=1 or not secrets.compare_digest(auth[0].encode('utf-8'), ('Bearer '+token).encode('utf-8')):
                return await reject(401,'Research access token required')
        # Bound JSON inputs including chunked requests, before invoking domain code.
        if scope['method'] in ('POST','PUT','PATCH'):
            sizes = headers.get(b'content-length', [])
            if len(sizes)>1:
                return await reject(400,'Invalid content length')
            if sizes:
                try:
                    size = int(sizes[0])
                    if size < 0:
                        raise ValueError('negative size')
                except ValueError:
                    return await reject(400,'Invalid content length')
                if size > MAX_BODY:
                    return await reject(413,'Request body exceeds research limit')
            body = bytearray()
            while True:
                event = await receive()
                if event['type'] == 'http.disconnect':
                    return
                body.extend(event.get('body',b''))
                if len(body)>MAX_BODY:
                    return await reject(413,'Request body exceeds research limit')
                if not event.get('more_body',False):
                    break
            delivered = False
            original_receive = receive
            async def buffered_receive():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return dict(type='http.request',body=bytes(body),more_body=False)
                return await original_receive()
            receive = buffered_receive
        await self.app(scope, receive, secure_send)

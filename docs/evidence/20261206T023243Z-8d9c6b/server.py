import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote


MAX_BODY = 65536
MAX_AGE = 2592000
CAPTURED_HEADERS = ('content-type', 'x-webhook-id', 'x-event-type')
EVENT_FIELDS = 'id, inbox_id, external_id, received_at, body_sha256'
SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS inboxes (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        token_sha256 TEXT NOT NULL,
        created_at TEXT NOT NULL
    )''',
    '''CREATE TABLE IF NOT EXISTS events (
        id TEXT PRIMARY KEY,
        inbox_id TEXT NOT NULL REFERENCES inboxes(id),
        external_id TEXT,
        received_at TEXT NOT NULL,
        headers_json TEXT NOT NULL,
        body TEXT NOT NULL,
        body_sha256 TEXT NOT NULL,
        UNIQUE(inbox_id, external_id)
    )''',
    '''CREATE TABLE IF NOT EXISTS retention_policies (
        inbox_id TEXT PRIMARY KEY REFERENCES inboxes(id),
        max_age_seconds INTEGER NOT NULL CHECK(max_age_seconds BETWEEN 1 AND 2592000)
    )''',
)


class HTTPError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def connect(path):
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    return db


def migrate(path):
    with closing(connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0, 1, 2):
            raise RuntimeError('Unsupported database schema version')
        if version != 2:
            for statement in SCHEMA:
                db.execute(statement)
            db.execute('PRAGMA user_version=2')


def utc_now():
    return datetime.now(timezone.utc)


def instant_key(text):
    # Normalize the UTC offset while retaining fractional precision beyond microseconds.
    fraction = re.match(r'^.{10}.\d{2}:\d{2}:\d{2}[.,](\d+)', text)
    tail = fraction[1][6:].rstrip('0') if fraction else ''
    if fraction:
        start, end = fraction.span(1)
        text = text[:start - 1] + '.' + fraction[1][:6] + text[end:]
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    instant = datetime.fromisoformat(text)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    normalized = instant.astimezone(timezone.utc).isoformat(timespec='microseconds')
    return normalized[:-6] + tail


def sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Repeated JSON key')
        result[key] = value
    return result


def invalid_constant(value):
    raise ValueError('Invalid JSON constant')


def json_object(body):
    try:
        value = json.loads(body, object_pairs_hook=unique_object, parse_constant=invalid_constant)
    except (ValueError, RecursionError):
        raise HTTPError(400, 'Invalid JSON') from None
    if not isinstance(value, dict):
        raise HTTPError(400, 'Expected a JSON object')
    return value


def list_limit(query):
    values = parse_qs(query, keep_blank_values=True).get('limit', ['20'])
    if len(values) != 1 or not re.fullmatch(r'[0-9]+', values[0]):
        raise HTTPError(400, 'Invalid limit')
    digits = values[0].lstrip('0')
    if not digits or len(digits) > 3 or int(digits) > 100:
        raise HTTPError(400, 'Invalid limit')
    return int(digits)


def require_inbox(db, inbox_id):
    if db.execute('SELECT 1 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone() is None:
        raise HTTPError(404, 'Not found')


def route(path):
    if path == '/health':
        return 'health', ('GET',), ()
    if path == '/api/inboxes':
        return 'inboxes', ('GET', 'POST'), ()
    match = re.fullmatch(r'/api/inboxes/([^/]+)/(events|retention|expire)', path)
    if match:
        name = match[2]
        methods = {'events': ('GET',), 'retention': ('GET', 'PUT'), 'expire': ('POST',)}
        return name, methods[name], (unquote(match[1]),)
    match = re.fullmatch(r'/api/events/([^/]+)', path)
    if match:
        return 'event', ('GET',), (unquote(match[1]),)
    match = re.fullmatch(r'/hooks/([^/]+)/([^/]+)', path)
    if match:
        return 'hook', ('POST',), (unquote(match[1]), unquote(match[2]))
    raise HTTPError(404, 'Not found')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def __getattr__(self, name):
        if name.startswith('do_'):
            return self.dispatch
        raise AttributeError(name)

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self.respond(code, {'error': 'Invalid HTTP request'})

    def respond(self, status, value, allow=None):
        payload = json.dumps(value, ensure_ascii=True, separators=(',', ':')).encode('utf-8')
        # Force an HTTP status line even for malformed requests parsed as HTTP/0.9.
        if self.request_version == 'HTTP/0.9':
            self.request_version = 'HTTP/1.0'
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Connection', 'close')
        if allow is not None:
            self.send_header('Allow', ', '.join(allow))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(payload)

    def authenticate(self):
        values = self.headers.get_all('Authorization', [])
        if len(values) != 1 or not hmac.compare_digest(values[0].encode('latin-1'), self.server.admin_auth):
            raise HTTPError(401, 'Unauthorized')

    def read_body(self):
        if 'Transfer-Encoding' in self.headers:
            raise HTTPError(400, 'Transfer-Encoding is unsupported')
        lengths = self.headers.get_all('Content-Length', [])
        if not lengths and self.command != 'PUT':
            return ''
        if len(lengths) != 1 or not re.fullmatch(r'[0-9]+', lengths[0].strip(' \t')):
            raise HTTPError(400, 'Invalid Content-Length')
        digits = lengths[0].strip(' \t').lstrip('0') or '0'
        if len(digits) > 5 or int(digits) > MAX_BODY:
            raise HTTPError(413, 'Body too large')
        length = int(digits)
        try:
            data = self.rfile.read(length)
            if len(data) != length:
                raise HTTPError(400, 'Incomplete body')
            return data.decode('utf-8')
        except UnicodeDecodeError:
            raise HTTPError(400, 'Invalid UTF-8') from None
        except OSError:
            raise HTTPError(400, 'Incomplete body') from None

    def dispatch(self):
        self.close_connection = True
        allow = None
        try:
            path, _, query = self.path.partition('?')
            if path.startswith('/api/'):
                self.authenticate()
            if self.command not in ('GET', 'POST', 'PUT'):
                try:
                    _, allow, _ = route(path)
                except HTTPError:
                    pass
                raise HTTPError(405, 'Method not allowed')
            endpoint, methods, args = route(path)
            if self.command not in methods:
                allow = methods
                raise HTTPError(405, 'Method not allowed')
            body = self.read_body()
            if endpoint == 'health':
                status, value = 200, {'status': 'ok', 'schema_version': 2}
            else:
                with closing(connect(self.server.db_path)) as db, db:
                    if self.command in ('POST', 'PUT'):
                        db.execute('BEGIN IMMEDIATE')
                    status, value = getattr(self, 'endpoint_' + endpoint)(db, body, query, *args)
        except HTTPError as error:
            status, value = error.status, {'error': error.message}
        except Exception:
            status, value = 500, {'error': 'Internal server error'}
        self.respond(status, value, allow)

    def endpoint_inboxes(self, db, body, query):
        if self.command == 'GET':
            rows = db.execute('SELECT id, name, created_at FROM inboxes ORDER BY created_at DESC, id DESC')
            return 200, {'inboxes': [dict(row) for row in rows]}
        name = json_object(body).get('name')
        if not isinstance(name, str):
            raise HTTPError(400, 'Invalid name')
        name = name.strip()
        if not 1 <= len(name) <= 80 or any(0xD800 <= ord(char) <= 0xDFFF for char in name):
            raise HTTPError(400, 'Invalid name')
        inbox_id = secrets.token_hex(16)
        token = secrets.token_urlsafe(32)
        created_at = utc_now().isoformat(timespec='microseconds')
        db.execute('INSERT INTO inboxes (id, name, token_sha256, created_at) VALUES (?, ?, ?, ?)',
                   (inbox_id, name, sha256(token), created_at))
        return 201, {'id': inbox_id, 'name': name, 'created_at': created_at, 'token': token}

    def endpoint_hook(self, db, body, query, inbox_id, token):
        row = db.execute('SELECT token_sha256 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone()
        if row is None or not hmac.compare_digest(row['token_sha256'], sha256(token)):
            raise HTTPError(404, 'Not found')
        headers = {name: self.headers[name] for name in CAPTURED_HEADERS if name in self.headers}
        external_id = headers.get('x-webhook-id') or None
        if external_id is not None:
            existing = db.execute('SELECT id, body FROM events WHERE inbox_id = ? AND external_id = ?',
                                  (inbox_id, external_id)).fetchone()
            if existing is not None:
                if existing['body'] != body:
                    raise HTTPError(409, 'Idempotency key already used with a different body')
                return 200, {'id': existing['id'], 'duplicate': True}
        event_id = secrets.token_hex(16)
        db.execute('''INSERT INTO events
                      (id, inbox_id, external_id, received_at, headers_json, body, body_sha256)
                      VALUES (?, ?, ?, ?, ?, ?, ?)''',
                   (event_id, inbox_id, external_id, utc_now().isoformat(timespec='microseconds'),
                    json.dumps(headers), body, sha256(body)))
        return 201, {'id': event_id, 'duplicate': False}

    def endpoint_events(self, db, body, query, inbox_id):
        require_inbox(db, inbox_id)
        limit = list_limit(query)
        rows = db.execute(f'''SELECT {EVENT_FIELDS} FROM events WHERE inbox_id = ?
                             ORDER BY received_at DESC, id DESC LIMIT ?''', (inbox_id, limit))
        return 200, {'events': [dict(row) for row in rows]}

    def endpoint_event(self, db, body, query, event_id):
        row = db.execute(f'SELECT {EVENT_FIELDS}, body, headers_json FROM events WHERE id = ?',
                         (event_id,)).fetchone()
        if row is None:
            raise HTTPError(404, 'Not found')
        event = dict(row)
        event['headers'] = json.loads(event.pop('headers_json'))
        return 200, event

    def endpoint_retention(self, db, body, query, inbox_id):
        if self.command == 'GET':
            row = db.execute('''SELECT p.max_age_seconds FROM inboxes AS i
                                LEFT JOIN retention_policies AS p ON p.inbox_id = i.id
                                WHERE i.id = ?''', (inbox_id,)).fetchone()
            if row is None:
                raise HTTPError(404, 'Not found')
            return 200, dict(row)
        require_inbox(db, inbox_id)
        policy = json_object(body)
        if policy.keys() != {'max_age_seconds'}:
            raise HTTPError(400, 'Expected only max_age_seconds')
        age = policy['max_age_seconds']
        if age is None:
            db.execute('DELETE FROM retention_policies WHERE inbox_id = ?', (inbox_id,))
        else:
            if type(age) is not int or not 1 <= age <= MAX_AGE:
                raise HTTPError(400, 'Invalid max_age_seconds')
            db.execute('''INSERT INTO retention_policies (inbox_id, max_age_seconds) VALUES (?, ?)
                          ON CONFLICT(inbox_id) DO UPDATE SET max_age_seconds = excluded.max_age_seconds''',
                       (inbox_id, age))
        return 200, policy

    def endpoint_expire(self, db, body, query, inbox_id):
        require_inbox(db, inbox_id)
        options = json_object(body) if body else {}
        limit = options.get('limit', 100)
        if options.keys() - {'limit'} or type(limit) is not int or not 1 <= limit <= 100:
            raise HTTPError(400, 'Invalid expiration options')
        policy = db.execute('SELECT max_age_seconds FROM retention_policies WHERE inbox_id = ?',
                            (inbox_id,)).fetchone()
        if policy is None:
            return 200, {'deleted': 0}
        cutoff = utc_now() - timedelta(seconds=policy['max_age_seconds'])
        db.create_function('instant_key', 1, instant_key, deterministic=True)
        cursor = db.execute('''DELETE FROM events WHERE id IN (
                               SELECT id FROM events WHERE inbox_id = ? AND instant_key(received_at) <= ?
                               ORDER BY instant_key(received_at) ASC, id ASC LIMIT ?
                           )''', (inbox_id, instant_key(cutoff.isoformat()), limit))
        return 200, {'deleted': cursor.rowcount}


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass


def main():
    token = os.environ.get('PHOENIX_ADMIN_TOKEN')
    if not token:
        raise SystemExit('PHOENIX_ADMIN_TOKEN is required')
    try:
        port = int(os.environ.get('PORT', '8787'))
        path = os.environ.get('PHOENIX_DB_PATH', 'phoenix.sqlite')
        migrate(path)
        with Server(('127.0.0.1', port), Handler) as server:
            server.db_path = path
            server.admin_auth = ('Bearer ' + token).encode('utf-8')
            server.serve_forever()
    except KeyboardInterrupt:
        return
    except RuntimeError:
        raise SystemExit('Unsupported database schema version') from None
    except (ValueError, OverflowError, OSError, sqlite3.Error):
        raise SystemExit('Unable to start Phoenix') from None


if __name__ == '__main__':
    main()

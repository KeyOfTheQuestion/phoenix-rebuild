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


MAX_BODY = 65_536
MAX_AGE = 2_592_000
CAPTURED_HEADERS = ('content-type', 'x-webhook-id', 'x-event-type')
DECIMAL = re.compile(r'[0-9]+')
FRACTION = re.compile(r'([.,])([0-9]+)(?=\+|-|$)')
EVENT_COLUMNS = 'id, inbox_id, external_id, received_at, body_sha256'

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


def connect(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    return db


def migrate(path):
    with closing(connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == 2:
            return
        if version not in (0, 1):
            raise RuntimeError('Unsupported database schema version')
        for statement in SCHEMA:
            db.execute(statement)
        db.execute('PRAGMA user_version=2')


def utc_now():
    return datetime.now(timezone.utc)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Repeated JSON key')
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError('Invalid JSON constant')


def json_object(text):
    try:
        value = json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise HTTPError(400, 'Invalid JSON') from None
    if not isinstance(value, dict):
        raise HTTPError(400, 'Expected a JSON object')
    return value


def bounded_integer(value, maximum):
    return type(value) is int and 1 <= value <= maximum


def query_limit(query):
    values = parse_qs(query, keep_blank_values=True).get('limit')
    if values is None:
        return 20
    if len(values) != 1 or DECIMAL.fullmatch(values[0]) is None:
        raise HTTPError(400, 'Invalid limit')
    digits = values[0].lstrip('0')
    if not digits or len(digits) > 3 or int(digits) > 100:
        raise HTTPError(400, 'Invalid limit')
    return int(digits)


def instant_key(timestamp):
    if timestamp.endswith('Z'):
        timestamp = timestamp[:-1] + '+00:00'
    fraction_match = FRACTION.search(timestamp)
    fraction = ''
    if fraction_match is not None:
        fraction = fraction_match.group(2).rstrip('0')
        timestamp = timestamp[:fraction_match.start()] + timestamp[fraction_match.end():]
    instant = datetime.fromisoformat(timestamp)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return instant.astimezone(timezone.utc), fraction


def require_inbox(db, inbox_id):
    if db.execute('SELECT 1 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone() is None:
        raise HTTPError(404, 'Inbox not found')


def read_policy(db, inbox_id):
    row = db.execute(
        'SELECT max_age_seconds FROM retention_policies WHERE inbox_id = ?', (inbox_id,)
    ).fetchone()
    return None if row is None else row['max_age_seconds']


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'

    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def log_message(self, format, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self.respond(code, {'error': self.responses.get(code, ('HTTP error',))[0]})

    def __getattr__(self, name):
        if name.startswith('do_'):
            return self.handle_request
        raise AttributeError(name)

    def respond(self, status, result, allowed=None):
        payload = json.dumps(result, ensure_ascii=True, separators=(',', ':')).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Connection', 'close')
        if allowed is not None:
            self.send_header('Allow', ', '.join(allowed))
        self.end_headers()
        self.close_connection = True
        if getattr(self, 'command', None) != 'HEAD':
            self.wfile.write(payload)

    def authorize(self):
        values = self.headers.get_all('Authorization', [])
        if len(values) != 1 or not hmac.compare_digest(
            values[0].encode('latin-1'), self.server.admin_authorization
        ):
            raise HTTPError(401, 'Unauthorized')

    def read_body(self, required):
        if self.headers.get_all('Transfer-Encoding') is not None:
            raise HTTPError(400, 'Transfer-Encoding is unsupported')
        lengths = self.headers.get_all('Content-Length', [])
        if not lengths and not required:
            return b'', ''
        if len(lengths) != 1 or DECIMAL.fullmatch(lengths[0].strip(' \t')) is None:
            raise HTTPError(400, 'Invalid Content-Length')
        digits = lengths[0].strip(' \t').lstrip('0')
        if len(digits) > 5 or int(digits or '0') > MAX_BODY:
            raise HTTPError(413, 'Request body too large')
        length = int(digits or '0')
        try:
            raw = self.rfile.read(length)
        except OSError:
            raise HTTPError(400, 'Incomplete request body') from None
        if len(raw) != length:
            raise HTTPError(400, 'Incomplete request body')
        try:
            return raw, raw.decode('utf-8')
        except UnicodeDecodeError:
            raise HTTPError(400, 'Invalid UTF-8') from None

    def handle_request(self):
        self.close_connection = True
        try:
            status, result, allowed = self.dispatch()
        except HTTPError as error:
            status, result, allowed = error.status, {'error': str(error)}, None
        except Exception:
            status, result, allowed = 500, {'error': 'Internal server error'}, None
        try:
            self.respond(status, result, allowed)
        except OSError:
            pass

    def dispatch(self):
        path, _, query = self.path.partition('?')
        if path.startswith('/api/'):
            self.authorize()

        segments = path.split('/')
        arguments = ()
        if path == '/health':
            routes = {'GET': self.health}
        elif path == '/api/inboxes':
            routes = {'GET': self.list_inboxes, 'POST': self.create_inbox}
        elif len(segments) == 4 and segments[1] == 'hooks' and all(segments[2:]):
            routes = {'POST': self.receive_hook}
            arguments = tuple(unquote(segment) for segment in segments[2:])
        elif len(segments) == 4 and segments[1:3] == ['api', 'events'] and segments[3]:
            routes = {'GET': self.event_detail}
            arguments = (unquote(segments[3]),)
        elif len(segments) == 5 and segments[1:3] == ['api', 'inboxes'] and segments[3]:
            routes = {
                'events': {'GET': self.list_events},
                'retention': {'GET': self.get_retention, 'PUT': self.put_retention},
                'expire': {'POST': self.expire},
            }.get(segments[4], {})
            arguments = (unquote(segments[3]),)
        else:
            routes = {}

        if not routes:
            raise HTTPError(404, 'Resource not found')
        handler = routes.get(self.command)
        if handler is None:
            return 405, {'error': 'Method not allowed'}, routes

        body_required = handler in (self.create_inbox, self.put_retention)
        raw, body = self.read_body(body_required)
        if handler == self.health:
            status, result = handler()
        else:
            with closing(connect(self.server.db_path)) as db, db:
                if self.command == 'GET':
                    db.execute('BEGIN')
                else:
                    db.execute('BEGIN IMMEDIATE')
                status, result = handler(db, arguments, query, raw, body)
        return status, result, None

    def health(self):
        return 200, {'status': 'ok', 'schema_version': 2}

    def create_inbox(self, db, arguments, query, raw, body):
        name = json_object(body).get('name')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise HTTPError(400, 'Invalid name')
        name = name.strip()
        try:
            name.encode('utf-8')
        except UnicodeEncodeError:
            raise HTTPError(400, 'Invalid name') from None
        inbox_id = secrets.token_urlsafe(24)
        token = secrets.token_urlsafe(32)
        created_at = utc_now().isoformat(timespec='microseconds')
        db.execute(
            'INSERT INTO inboxes (id, name, token_sha256, created_at) VALUES (?, ?, ?, ?)',
            (inbox_id, name, sha256(token.encode('ascii')), created_at),
        )
        return 201, {'id': inbox_id, 'name': name, 'created_at': created_at, 'token': token}

    def list_inboxes(self, db, arguments, query, raw, body):
        rows = db.execute('SELECT id, name, created_at FROM inboxes ORDER BY created_at DESC, id DESC')
        return 200, {'inboxes': [dict(row) for row in rows]}

    def receive_hook(self, db, arguments, query, raw, body):
        inbox_id, token = arguments
        row = db.execute('SELECT token_sha256 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone()
        token_digest = sha256(token.encode('utf-8'))
        if row is None or not hmac.compare_digest(row['token_sha256'], token_digest):
            raise HTTPError(404, 'Inbox not found')

        headers = {key: self.headers[key] for key in CAPTURED_HEADERS if key in self.headers}
        external_id = headers.get('x-webhook-id') or None
        if external_id is not None:
            existing = db.execute(
                'SELECT id, body FROM events WHERE inbox_id = ? AND external_id = ?',
                (inbox_id, external_id),
            ).fetchone()
            if existing is not None:
                if existing['body'] != body:
                    raise HTTPError(409, 'Webhook ID already used with a different body')
                return 200, {'id': existing['id'], 'duplicate': True}

        event_id = secrets.token_urlsafe(24)
        db.execute(
            '''INSERT INTO events (id, inbox_id, external_id, received_at, headers_json, body, body_sha256)
               VALUES (?, ?, ?, ?, ?, ?, ?)''',
            (event_id, inbox_id, external_id, utc_now().isoformat(timespec='microseconds'),
             json.dumps(headers), body, sha256(raw)),
        )
        return 201, {'id': event_id, 'duplicate': False}

    def list_events(self, db, arguments, query, raw, body):
        inbox_id, = arguments
        require_inbox(db, inbox_id)
        limit = query_limit(query)
        rows = db.execute(
            f'''SELECT {EVENT_COLUMNS} FROM events WHERE inbox_id = ?
                ORDER BY received_at DESC, id DESC LIMIT ?''',
            (inbox_id, limit),
        )
        return 200, {'events': [dict(row) for row in rows]}

    def event_detail(self, db, arguments, query, raw, body):
        row = db.execute(
            f'SELECT {EVENT_COLUMNS}, body, headers_json FROM events WHERE id = ?', arguments
        ).fetchone()
        if row is None:
            raise HTTPError(404, 'Event not found')
        result = dict(row)
        result['headers'] = json.loads(result.pop('headers_json'))
        return 200, result

    def get_retention(self, db, arguments, query, raw, body):
        inbox_id, = arguments
        require_inbox(db, inbox_id)
        return 200, {'max_age_seconds': read_policy(db, inbox_id)}

    def put_retention(self, db, arguments, query, raw, body):
        inbox_id, = arguments
        require_inbox(db, inbox_id)
        policy = json_object(body)
        if policy.keys() != {'max_age_seconds'}:
            raise HTTPError(400, 'Expected exactly max_age_seconds')
        age = policy['max_age_seconds']
        if age is None:
            db.execute('DELETE FROM retention_policies WHERE inbox_id = ?', (inbox_id,))
        elif bounded_integer(age, MAX_AGE):
            db.execute(
                '''INSERT INTO retention_policies (inbox_id, max_age_seconds) VALUES (?, ?)
                   ON CONFLICT(inbox_id) DO UPDATE SET max_age_seconds = excluded.max_age_seconds''',
                (inbox_id, age),
            )
        else:
            raise HTTPError(400, 'Invalid max_age_seconds')
        return 200, policy

    def expire(self, db, arguments, query, raw, body):
        inbox_id, = arguments
        require_inbox(db, inbox_id)
        options = json_object(body) if body else {}
        limit = options.get('limit', 100)
        if options.keys() - {'limit'} or not bounded_integer(limit, 100):
            raise HTTPError(400, 'Invalid expiration options')
        age = read_policy(db, inbox_id)
        if age is None:
            return 200, {'deleted': 0}

        cutoff = instant_key((utc_now() - timedelta(seconds=age)).isoformat())
        rows = db.execute('SELECT id, received_at FROM events WHERE inbox_id = ?', (inbox_id,))
        from heapq import nsmallest

        def eligible_events():
            for row in rows:
                instant = instant_key(row['received_at'])
                if instant <= cutoff:
                    yield instant, row['id']

        oldest = nsmallest(limit, eligible_events())
        deleted = db.executemany(
            'DELETE FROM events WHERE inbox_id = ? AND id = ?',
            ((inbox_id, event_id) for _, event_id in oldest),
        ).rowcount
        return 200, {'deleted': deleted}


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass


def main():
    token = os.environ.get('PHOENIX_ADMIN_TOKEN')
    if not token:
        raise SystemExit('PHOENIX_ADMIN_TOKEN is required')
    db_path = os.environ.get('PHOENIX_DB_PATH', 'phoenix.sqlite')
    try:
        port = int(os.environ.get('PORT', '8787'))
        migrate(db_path)
        server = Server(('127.0.0.1', port), Handler)
    except (ValueError, OverflowError, OSError, sqlite3.Error, RuntimeError):
        raise SystemExit('Phoenix startup failed') from None
    with server:
        server.db_path = db_path
        server.admin_authorization = ('Bearer ' + token).encode('utf-8')
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()

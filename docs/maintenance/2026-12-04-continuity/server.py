import hashlib
import heapq
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs


MAX_BODY_BYTES = 65536
MAX_AGE_SECONDS = 2592000
CAPTURED_HEADERS = ('content-type', 'x-webhook-id', 'x-event-type')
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


class RequestError(Exception):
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
            raise ValueError('Unsupported database schema version')
        for statement in SCHEMA:
            db.execute(statement)
        db.execute('PRAGMA user_version=2')


def now_utc():
    return datetime.now(timezone.utc)


def received_instant(text):
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    return datetime.fromisoformat(text)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError('Invalid JSON constant')


def json_object(body):
    try:
        value = json.loads(body, object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise RequestError(400, 'Invalid JSON') from None
    if not isinstance(value, dict):
        raise RequestError(400, 'Expected a JSON object')
    return value


def require_inbox(db, inbox_id):
    row = db.execute('SELECT 1 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone()
    if row is None:
        raise RequestError(404, 'Inbox not found')


def read_policy(db, inbox_id):
    row = db.execute(
        'SELECT max_age_seconds FROM retention_policies WHERE inbox_id = ?', (inbox_id,)
    ).fetchone()
    return None if row is None else row['max_age_seconds']


def list_limit(query):
    values = parse_qs(query, keep_blank_values=True).get('limit', [])
    if not values:
        return 20
    if len(values) != 1 or not re.fullmatch(r'[0-9]+', values[0]):
        raise RequestError(400, 'Invalid limit')
    digits = values[0].lstrip('0')
    if not digits or len(digits) > 3 or int(digits) > 100:
        raise RequestError(400, 'Invalid limit')
    return int(digits)


def create_inbox(db, body):
    name = json_object(body).get('name')
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise RequestError(400, 'Invalid inbox name')
    name = name.strip()
    name.encode('utf-8')
    inbox_id = secrets.token_urlsafe(24)
    token = secrets.token_urlsafe(32)
    created_at = now_utc().isoformat(timespec='microseconds')
    db.execute(
        'INSERT INTO inboxes (id, name, token_sha256, created_at) VALUES (?, ?, ?, ?)',
        (inbox_id, name, sha256(token.encode('ascii')), created_at),
    )
    return 201, {'id': inbox_id, 'name': name, 'created_at': created_at, 'token': token}


def receive_hook(db, inbox_id, token, body, headers):
    db.execute('BEGIN IMMEDIATE')
    inbox = db.execute(
        'SELECT token_sha256 FROM inboxes WHERE id = ?', (inbox_id,)
    ).fetchone()
    digest = sha256(token.encode('utf-8'))
    if inbox is None or not hmac.compare_digest(inbox['token_sha256'], digest):
        raise RequestError(404, 'Inbox not found')
    external_id = headers.get('x-webhook-id') or None
    if external_id is not None:
        previous = db.execute(
            'SELECT id, body FROM events WHERE inbox_id = ? AND external_id = ?',
            (inbox_id, external_id),
        ).fetchone()
        if previous is not None:
            if previous['body'] != body:
                raise RequestError(409, 'Webhook ID already used with a different body')
            return 200, {'id': previous['id'], 'duplicate': True}
    event_id = secrets.token_urlsafe(24)
    db.execute(
        '''INSERT INTO events
           (id, inbox_id, external_id, received_at, headers_json, body, body_sha256)
           VALUES (?, ?, ?, ?, ?, ?, ?)''',
        (event_id, inbox_id, external_id, now_utc().isoformat(timespec='microseconds'),
         json.dumps(headers), body, sha256(body.encode('utf-8'))),
    )
    return 201, {'id': event_id, 'duplicate': False}


def update_policy(db, inbox_id, body):
    db.execute('BEGIN IMMEDIATE')
    require_inbox(db, inbox_id)
    policy = json_object(body)
    if policy.keys() != {'max_age_seconds'}:
        raise RequestError(400, 'Expected exactly max_age_seconds')
    age = policy['max_age_seconds']
    if age is None:
        db.execute('DELETE FROM retention_policies WHERE inbox_id = ?', (inbox_id,))
    elif type(age) is int and 1 <= age <= MAX_AGE_SECONDS:
        db.execute(
            '''INSERT INTO retention_policies (inbox_id, max_age_seconds) VALUES (?, ?)
               ON CONFLICT(inbox_id) DO UPDATE SET max_age_seconds = excluded.max_age_seconds''',
            (inbox_id, age),
        )
    else:
        raise RequestError(400, 'Invalid max_age_seconds')
    return 200, policy


def eligible_events(rows, cutoff):
    for row in rows:
        instant = received_instant(row['received_at'])
        if instant <= cutoff:
            yield instant, row['id']


def expire_events(db, inbox_id, body):
    db.execute('BEGIN IMMEDIATE')
    require_inbox(db, inbox_id)
    options = json_object(body) if body else {}
    limit = options.get('limit', 100)
    if options.keys() - {'limit'} or type(limit) is not int or not 1 <= limit <= 100:
        raise RequestError(400, 'Invalid expiration options')
    age = read_policy(db, inbox_id)
    if age is None:
        return 200, {'deleted': 0}
    cutoff = now_utc() - timedelta(seconds=age)
    with closing(db.execute(
        'SELECT id, received_at FROM events WHERE inbox_id = ?', (inbox_id,)
    )) as rows:
        oldest = heapq.nsmallest(limit, eligible_events(rows, cutoff))
    deleted = db.executemany(
        'DELETE FROM events WHERE inbox_id = ? AND id = ?',
        ((inbox_id, event_id) for _, event_id in oldest),
    ).rowcount
    return 200, {'deleted': deleted}


ROUTES = (
    (re.compile(r'/health'), ('GET',), 'health'),
    (re.compile(r'/api/inboxes'), ('GET', 'POST'), 'inboxes'),
    (re.compile(r'/hooks/([^/]+)/([^/]+)'), ('POST',), 'hook'),
    (re.compile(r'/api/inboxes/([^/]+)/events'), ('GET',), 'events'),
    (re.compile(r'/api/events/([^/]+)'), ('GET',), 'event'),
    (re.compile(r'/api/inboxes/([^/]+)/retention'), ('GET', 'PUT'), 'retention'),
    (re.compile(r'/api/inboxes/([^/]+)/expire'), ('POST',), 'expire'),
)


class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def log_message(self, format, *args):
        pass

    def send_json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=True, separators=(',', ':')).encode('utf-8')
        self.close_connection = True
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Connection', 'close')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        if self.request_version == 'HTTP/0.9':
            self.request_version = 'HTTP/1.0'
        self.send_json(code, {'error': self.responses.get(code, ('HTTP error',))[0]})

    def __getattr__(self, name):
        if name.startswith('do_'):
            return self.dispatch
        raise AttributeError(name)

    def read_body(self):
        if self.headers.get_all('Transfer-Encoding') is not None:
            raise RequestError(400, 'Transfer-Encoding is unsupported')
        lengths = self.headers.get_all('Content-Length')
        if lengths is None:
            if self.command == 'PUT':
                raise RequestError(400, 'Content-Length is required')
            return ''
        if len(lengths) != 1 or not re.fullmatch(r'[0-9]+', lengths[0].strip(' \t')):
            raise RequestError(400, 'Invalid Content-Length')
        digits = lengths[0].strip(' \t').lstrip('0') or '0'
        if len(digits) > 5 or int(digits) > MAX_BODY_BYTES:
            raise RequestError(413, 'Request body is too large')
        length = int(digits)
        try:
            data = self.rfile.read(length)
        except OSError:
            raise RequestError(400, 'Incomplete request body') from None
        if len(data) != length:
            raise RequestError(400, 'Incomplete request body')
        return data.decode('utf-8')

    def dispatch(self):
        try:
            status, payload = self.handle_request()
        except RequestError as error:
            status, payload = error.status, {'error': str(error)}
        except UnicodeError:
            status, payload = 400, {'error': 'Invalid UTF-8'}
        except Exception:
            status, payload = 500, {'error': 'Internal server error'}
        self.send_json(status, payload)

    def handle_request(self):
        path, _, query = self.path.partition('?')
        if path.startswith('/api/'):
            credentials = self.headers.get_all('Authorization', [])
            if len(credentials) != 1 or not hmac.compare_digest(
                credentials[0].encode('latin-1'), self.server.admin_header
            ):
                raise RequestError(401, 'Unauthorized')
        if self.command not in ('GET', 'POST', 'PUT'):
            raise RequestError(405, 'Method not allowed')
        for pattern, methods, route in ROUTES:
            match = pattern.fullmatch(path)
            if match is not None:
                if self.command not in methods:
                    raise RequestError(405, 'Method not allowed')
                body = self.read_body()
                if route == 'health':
                    return 200, {'status': 'ok', 'schema_version': 2}
                with closing(connect(self.server.db_path)) as db, db:
                    return self.run_route(db, route, match.groups(), query, body)
        raise RequestError(404, 'Resource not found')

    def run_route(self, db, route, args, query, body):
        if route == 'inboxes':
            if self.command == 'POST':
                return create_inbox(db, body)
            rows = db.execute('SELECT id, name, created_at FROM inboxes ORDER BY created_at DESC, id DESC')
            return 200, {'inboxes': [dict(row) for row in rows]}
        if route == 'hook':
            headers = {name: self.headers[name] for name in CAPTURED_HEADERS if name in self.headers}
            return receive_hook(db, args[0], args[1], body, headers)
        if route == 'events':
            require_inbox(db, args[0])
            rows = db.execute(
                f'''SELECT {EVENT_COLUMNS} FROM events WHERE inbox_id = ?
                    ORDER BY received_at DESC, id DESC LIMIT ?''',
                (args[0], list_limit(query)),
            )
            return 200, {'events': [dict(row) for row in rows]}
        if route == 'event':
            row = db.execute(
                f'SELECT {EVENT_COLUMNS}, body, headers_json FROM events WHERE id = ?', args
            ).fetchone()
            if row is None:
                raise RequestError(404, 'Event not found')
            event = dict(row)
            event['headers'] = json.loads(event.pop('headers_json'))
            return 200, event
        if route == 'retention':
            if self.command == 'PUT':
                return update_policy(db, args[0], body)
            require_inbox(db, args[0])
            return 200, {'max_age_seconds': read_policy(db, args[0])}
        return expire_events(db, args[0], body)


class Server(ThreadingHTTPServer):
    def __init__(self, port, db_path, admin_token):
        self.db_path = db_path
        self.admin_header = b'Bearer ' + admin_token.encode('utf-8')
        super().__init__(('127.0.0.1', port), Handler)

    def handle_error(self, request, client_address):
        pass


def main():
    admin_token = os.environ.get('PHOENIX_ADMIN_TOKEN')
    if not admin_token:
        sys.exit('PHOENIX_ADMIN_TOKEN is required')
    db_path = os.environ.get('PHOENIX_DB_PATH', 'phoenix.sqlite')
    try:
        port = int(os.environ.get('PORT', '8787'))
        if not 0 <= port <= 65535:
            raise ValueError('Invalid port')
        migrate(db_path)
        with Server(port, db_path, admin_token) as server:
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, sqlite3.Error):
        sys.exit('Unable to start Phoenix. Check the port and database schema.')


if __name__ == '__main__':
    main()

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from heapq import nsmallest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs


MAX_BODY_BYTES = 65536
MAX_POLICY_AGE = 2592000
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
            raise RuntimeError('Unsupported schema version')
        for statement in SCHEMA:
            db.execute(statement)
        db.execute('PRAGMA user_version=2')


def utc_now():
    return datetime.now(timezone.utc)


def timestamp():
    return utc_now().isoformat(timespec='microseconds')


def sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def new_id():
    return secrets.token_urlsafe(24)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def invalid_constant(value):
    raise ValueError('Invalid JSON constant')


def json_object(body):
    try:
        result = json.loads(body, object_pairs_hook=unique_object,
                            parse_constant=invalid_constant)
    except (ValueError, RecursionError):
        raise RequestError(400, 'Invalid JSON') from None
    if not isinstance(result, dict):
        raise RequestError(400, 'Expected a JSON object')
    return result


def require_inbox(db, inbox_id):
    if db.execute('SELECT 1 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone() is None:
        raise RequestError(404, 'Inbox not found')


def read_policy(db, inbox_id):
    row = db.execute('SELECT max_age_seconds FROM retention_policies WHERE inbox_id = ?',
                     (inbox_id,)).fetchone()
    return None if row is None else row['max_age_seconds']


def list_limit(query):
    values = parse_qs(query, keep_blank_values=True).get('limit')
    if values is None:
        return 20
    if len(values) != 1 or re.fullmatch(r'[0-9]+', values[0]) is None:
        raise RequestError(400, 'Invalid limit')
    digits = values[0].lstrip('0')
    if not digits or len(digits) > 3 or int(digits) > 100:
        raise RequestError(400, 'Invalid limit')
    return int(digits)


def eligible_events(rows, cutoff):
    for row in rows:
        value = row['received_at']
        if value.endswith('Z'):
            value = value[:-1] + '+00:00'
        instant = datetime.fromisoformat(value)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        if instant <= cutoff:
            yield instant, row['id']


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def respond(self, status, payload):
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
        self.respond(code, {'error': self.responses.get(code, ('HTTP error',))[0]})

    def __getattr__(self, name):
        if name.startswith('do_'):
            return self.dispatch
        raise AttributeError(name)

    def read_body(self, length_required):
        if self.headers.get_all('Transfer-Encoding') is not None:
            raise RequestError(400, 'Transfer-Encoding is unsupported')
        lengths = self.headers.get_all('Content-Length')
        if lengths is None:
            if length_required:
                raise RequestError(400, 'Content-Length is required')
            return ''
        if len(lengths) != 1 or re.fullmatch(r'[0-9]+', lengths[0].strip(' \t')) is None:
            raise RequestError(400, 'Invalid Content-Length')
        digits = lengths[0].strip(' \t').lstrip('0')
        if len(digits) > 5:
            raise RequestError(413, 'Body too large')
        length = int(digits or '0')
        if length > MAX_BODY_BYTES:
            raise RequestError(413, 'Body too large')
        try:
            raw = self.rfile.read(length)
        except TimeoutError:
            raise RequestError(400, 'Incomplete body') from None
        if len(raw) != length:
            raise RequestError(400, 'Incomplete body')
        try:
            return raw.decode('utf-8')
        except UnicodeDecodeError:
            raise RequestError(400, 'Invalid UTF-8') from None

    def authenticate(self):
        values = self.headers.get_all('Authorization', [])
        if len(values) != 1 or not hmac.compare_digest(
                values[0].encode('latin-1'), self.server.admin_authorization):
            raise RequestError(401, 'Unauthorized')

    def dispatch(self):
        try:
            status, payload = self.route()
        except RequestError as error:
            status, payload = error.status, {'error': str(error)}
        except Exception:
            status, payload = 500, {'error': 'Internal server error'}
        try:
            self.respond(status, payload)
        except OSError:
            pass

    def route(self):
        path, _, query = self.path.partition('?')
        if path.startswith('/api/'):
            self.authenticate()

        routes = (
            (r'/health', {'GET': self.health}),
            (r'/api/inboxes', {'GET': self.inboxes, 'POST': self.create_inbox}),
            (r'/hooks/([^/]+)/([^/]+)', {'POST': self.receive_hook}),
            (r'/api/inboxes/([^/]+)/events', {'GET': self.list_events}),
            (r'/api/events/([^/]+)', {'GET': self.get_event}),
            (r'/api/inboxes/([^/]+)/retention', {'GET': self.get_retention,
                                               'PUT': self.set_retention}),
            (r'/api/inboxes/([^/]+)/expire', {'POST': self.expire}),
        )
        for pattern, methods in routes:
            match = re.fullmatch(pattern, path)
            if match is None:
                continue
            action = methods.get(self.command)
            if action is None:
                raise RequestError(405, 'Method not allowed')
            requires_length = self.command == 'PUT' or action == self.create_inbox
            body = self.read_body(requires_length)
            if action == self.health:
                return 200, {'status': 'ok', 'schema_version': 2}
            with closing(connect(self.server.db_path)) as db, db:
                return action(db, body, query, *match.groups())

        if self.command not in ('GET', 'POST', 'PUT'):
            raise RequestError(405, 'Method not allowed')
        raise RequestError(404, 'Route not found')

    def health(self, db, body, query):
        return 200, {'status': 'ok', 'schema_version': 2}

    def inboxes(self, db, body, query):
        rows = db.execute('SELECT id, name, created_at FROM inboxes ORDER BY created_at DESC, id DESC')
        return 200, {'inboxes': [dict(row) for row in rows]}

    def create_inbox(self, db, body, query):
        name = json_object(body).get('name')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise RequestError(400, 'Invalid name')
        name = name.strip()
        try:
            name.encode('utf-8')
        except UnicodeEncodeError:
            raise RequestError(400, 'Invalid name') from None
        inbox_id, token, created_at = new_id(), secrets.token_urlsafe(32), timestamp()
        db.execute('INSERT INTO inboxes (id, name, token_sha256, created_at) VALUES (?, ?, ?, ?)',
                   (inbox_id, name, sha256(token), created_at))
        return 201, {'id': inbox_id, 'name': name, 'created_at': created_at, 'token': token}

    def receive_hook(self, db, body, query, inbox_id, token):
        row = db.execute('SELECT token_sha256 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone()
        if row is None or not hmac.compare_digest(row['token_sha256'], sha256(token)):
            raise RequestError(404, 'Inbox not found')
        headers = {name: self.headers[name] for name in CAPTURED_HEADERS if name in self.headers}
        external_id = headers.get('x-webhook-id') or None
        db.execute('BEGIN IMMEDIATE')
        if external_id is not None:
            existing = db.execute('SELECT id, body FROM events WHERE inbox_id = ? AND external_id = ?',
                                  (inbox_id, external_id)).fetchone()
            if existing is not None:
                if existing['body'] != body:
                    raise RequestError(409, 'Webhook key already used with a different body')
                return 200, {'id': existing['id'], 'duplicate': True}
        event_id = new_id()
        db.execute('''INSERT INTO events
                      (id, inbox_id, external_id, received_at, headers_json, body, body_sha256)
                      VALUES (?, ?, ?, ?, ?, ?, ?)''',
                   (event_id, inbox_id, external_id, timestamp(), json.dumps(headers), body, sha256(body)))
        return 201, {'id': event_id, 'duplicate': False}

    def list_events(self, db, body, query, inbox_id):
        db.execute('BEGIN')
        require_inbox(db, inbox_id)
        limit = list_limit(query)
        rows = db.execute(f'''SELECT {EVENT_FIELDS} FROM events WHERE inbox_id = ?
                              ORDER BY received_at DESC, id DESC LIMIT ?''', (inbox_id, limit))
        return 200, {'events': [dict(row) for row in rows]}

    def get_event(self, db, body, query, event_id):
        row = db.execute(f'SELECT {EVENT_FIELDS}, body, headers_json FROM events WHERE id = ?',
                         (event_id,)).fetchone()
        if row is None:
            raise RequestError(404, 'Event not found')
        event = dict(row)
        event['headers'] = json.loads(event.pop('headers_json'))
        return 200, event

    def get_retention(self, db, body, query, inbox_id):
        db.execute('BEGIN')
        require_inbox(db, inbox_id)
        return 200, {'max_age_seconds': read_policy(db, inbox_id)}

    def set_retention(self, db, body, query, inbox_id):
        policy = json_object(body)
        if policy.keys() != {'max_age_seconds'}:
            raise RequestError(400, 'Expected only max_age_seconds')
        age = policy['max_age_seconds']
        if age is not None and (type(age) is not int or not 1 <= age <= MAX_POLICY_AGE):
            raise RequestError(400, 'Invalid max_age_seconds')
        db.execute('BEGIN IMMEDIATE')
        require_inbox(db, inbox_id)
        if age is None:
            db.execute('DELETE FROM retention_policies WHERE inbox_id = ?', (inbox_id,))
        else:
            db.execute('''INSERT INTO retention_policies (inbox_id, max_age_seconds) VALUES (?, ?)
                          ON CONFLICT(inbox_id) DO UPDATE SET max_age_seconds = excluded.max_age_seconds''',
                       (inbox_id, age))
        return 200, policy

    def expire(self, db, body, query, inbox_id):
        options = json_object(body) if body else {}
        limit = options.get('limit', 100)
        if options.keys() - {'limit'} or type(limit) is not int or not 1 <= limit <= 100:
            raise RequestError(400, 'Invalid expiration options')
        db.execute('BEGIN IMMEDIATE')
        require_inbox(db, inbox_id)
        age = read_policy(db, inbox_id)
        if age is None:
            return 200, {'deleted': 0}
        cutoff = utc_now() - timedelta(seconds=age)
        rows = db.execute('SELECT id, received_at FROM events WHERE inbox_id = ?', (inbox_id,))
        batch = nsmallest(limit, eligible_events(rows, cutoff))
        deleted = db.executemany('DELETE FROM events WHERE inbox_id = ? AND id = ?',
                                 ((inbox_id, event_id) for _, event_id in batch)).rowcount
        return 200, {'deleted': deleted}


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass


def main():
    token = os.environ.get('PHOENIX_ADMIN_TOKEN')
    if not token:
        sys.exit('PHOENIX_ADMIN_TOKEN is required')
    path = os.environ.get('PHOENIX_DB_PATH', 'phoenix.sqlite')
    try:
        port = int(os.environ.get('PORT', '8787'))
        migrate(path)
        with Server(('127.0.0.1', port), Handler) as server:
            server.db_path = path
            server.admin_authorization = ('Bearer ' + token).encode('utf-8')
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except RuntimeError:
        sys.exit('Unsupported database schema version')
    except (ValueError, OverflowError, OSError, sqlite3.Error):
        sys.exit('Unable to start Phoenix')


if __name__ == '__main__':
    main()

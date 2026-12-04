import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote


MAX_BODY = 65536
MAX_AGE = 2592000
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
EVENT_FIELDS = 'id, inbox_id, external_id, received_at, body_sha256'
CAPTURED_HEADERS = ('content-type', 'x-webhook-id', 'x-event-type')
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
ROUTES = (
    (re.compile(r'/health'), {'GET': 'health'}),
    (re.compile(r'/api/inboxes'), {'GET': 'list_inboxes', 'POST': 'create_inbox'}),
    (re.compile(r'/hooks/([^/]+)/([^/]+)'), {'POST': 'receive_hook'}),
    (re.compile(r'/api/inboxes/([^/]+)/events'), {'GET': 'list_events'}),
    (re.compile(r'/api/events/([^/]+)'), {'GET': 'get_event'}),
    (re.compile(r'/api/inboxes/([^/]+)/retention'), {'GET': 'get_retention', 'PUT': 'put_retention'}),
    (re.compile(r'/api/inboxes/([^/]+)/expire'), {'POST': 'expire_events'}),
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


def utc_now():
    return datetime.now(timezone.utc)


def microseconds_since_epoch(instant):
    delta = instant - EPOCH
    return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds


def stored_instant(value):
    try:
        if value.endswith('Z'):
            value = value[:-1] + '+00:00'
        instant = datetime.fromisoformat(value)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        return microseconds_since_epoch(instant)
    except (AttributeError, ValueError, OverflowError):
        return None


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError('Invalid JSON constant')


def json_object(text):
    try:
        result = json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise RequestError(400, 'Invalid JSON') from None
    if not isinstance(result, dict):
        raise RequestError(400, 'Expected a JSON object')
    return result


def decimal(value, maximum, invalid_status=400, large_status=400):
    if re.fullmatch(r'[0-9]+', value) is None:
        raise RequestError(invalid_status, 'Invalid decimal value')
    digits = value.lstrip('0') or '0'
    ceiling = str(maximum)
    if len(digits) > len(ceiling) or (len(digits) == len(ceiling) and digits > ceiling):
        raise RequestError(large_status, 'Value exceeds the allowed maximum')
    return int(digits)


def require_inbox(db, inbox_id):
    if db.execute('SELECT 1 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone() is None:
        raise RequestError(404, 'Inbox not found')


class PhoenixServer(ThreadingHTTPServer):
    def __init__(self, address, db_path, admin_token):
        self.db_path = db_path
        self.admin_auth = ('Bearer ' + admin_token).encode('utf-8')
        super().__init__(address, Handler)

    def handle_error(self, request, client_address):
        pass


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def __getattr__(self, name):
        if name.startswith('do_'):
            return self.dispatch
        raise AttributeError(name)

    def send_error(self, code, message=None, explain=None):
        try:
            message = HTTPStatus(code).phrase
        except ValueError:
            message = 'HTTP error'
        if self.request_version == 'HTTP/0.9':
            self.request_version = 'HTTP/1.0'
        self.send_json(code, {'error': message})

    def send_json(self, status, value, allow=None):
        payload = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        self.close_connection = True
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Connection', 'close')
        if allow is not None:
            self.send_header('Allow', allow)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(payload)

    def read_body(self):
        if self.headers.get_all('Transfer-Encoding') is not None:
            raise RequestError(400, 'Transfer-Encoding is unsupported')
        lengths = self.headers.get_all('Content-Length', [])
        if not lengths:
            if self.command == 'PUT':
                raise RequestError(400, 'Content-Length is required')
            return b'', ''
        if len(lengths) != 1:
            raise RequestError(400, 'Invalid Content-Length')
        length = decimal(lengths[0].strip(' \t'), MAX_BODY, large_status=413)
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise RequestError(400, 'Incomplete request body')
        try:
            return raw, raw.decode('utf-8')
        except UnicodeDecodeError:
            raise RequestError(400, 'Invalid UTF-8') from None

    def authenticate(self):
        credentials = self.headers.get_all('Authorization', [])
        if len(credentials) != 1 or not hmac.compare_digest(
            credentials[0].encode('latin-1'), self.server.admin_auth
        ):
            raise RequestError(401, 'Unauthorized')

    def dispatch(self):
        self.close_connection = True
        path, _, query = self.path.partition('?')
        allow = None
        try:
            if path.startswith('/api/'):
                self.authenticate()
            for pattern, methods in ROUTES:
                match = pattern.fullmatch(path)
                if match is not None:
                    break
            else:
                if self.command not in ('GET', 'POST', 'PUT'):
                    raise RequestError(405, 'Method not allowed')
                raise RequestError(404, 'Resource not found')
            action = methods.get(self.command)
            if action is None:
                allow = ', '.join(methods)
                raise RequestError(405, 'Method not allowed')
            self.raw_body, self.text_body = self.read_body()
            self.query = query
            args = tuple(unquote(part, errors='strict') for part in match.groups())
            with closing(connect(self.server.db_path)) as db, db:
                status, value = getattr(self, action)(db, *args)
        except RequestError as exc:
            status, value = exc.status, {'error': str(exc)}
        except UnicodeError:
            status, value = 400, {'error': 'Invalid UTF-8'}
        except Exception:
            status, value = 500, {'error': 'Internal server error'}
        self.send_json(status, value, allow)

    def health(self, db):
        return 200, {'status': 'ok', 'schema_version': 2}

    def create_inbox(self, db):
        name = json_object(self.text_body).get('name')
        if not isinstance(name, str):
            raise RequestError(400, 'Invalid inbox name')
        name = name.strip()
        if not 1 <= len(name) <= 80:
            raise RequestError(400, 'Invalid inbox name')
        inbox_id = secrets.token_urlsafe(18)
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode('ascii')).hexdigest()
        created_at = utc_now().isoformat()
        db.execute(
            'INSERT INTO inboxes (id, name, token_sha256, created_at) VALUES (?, ?, ?, ?)',
            (inbox_id, name, digest, created_at),
        )
        return 201, {'id': inbox_id, 'name': name, 'created_at': created_at, 'token': token}

    def list_inboxes(self, db):
        rows = db.execute('SELECT id, name, created_at FROM inboxes ORDER BY created_at DESC, id DESC')
        return 200, {'inboxes': [dict(row) for row in rows]}

    def receive_hook(self, db, inbox_id, token):
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT token_sha256 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone()
        digest = hashlib.sha256(token.encode('utf-8')).hexdigest()
        if row is None or not hmac.compare_digest(row['token_sha256'], digest):
            raise RequestError(404, 'Inbox not found')
        headers = {name: self.headers[name] for name in CAPTURED_HEADERS if name in self.headers}
        external_id = headers.get('x-webhook-id') or None
        if external_id is not None:
            previous = db.execute(
                'SELECT id, body FROM events WHERE inbox_id = ? AND external_id = ?',
                (inbox_id, external_id),
            ).fetchone()
            if previous is not None:
                if previous['body'] != self.text_body:
                    raise RequestError(409, 'Webhook ID already has a different body')
                return 200, {'id': previous['id'], 'duplicate': True}
        event_id = secrets.token_urlsafe(18)
        db.execute(
            '''INSERT INTO events
               (id, inbox_id, external_id, received_at, headers_json, body, body_sha256)
               VALUES (?, ?, ?, ?, ?, ?, ?)''',
            (event_id, inbox_id, external_id, utc_now().isoformat(), json.dumps(headers),
             self.text_body, hashlib.sha256(self.raw_body).hexdigest()),
        )
        return 201, {'id': event_id, 'duplicate': False}

    def list_events(self, db, inbox_id):
        db.execute('BEGIN')
        require_inbox(db, inbox_id)
        values = parse_qs(self.query, keep_blank_values=True).get('limit', ['20'])
        if len(values) != 1:
            raise RequestError(400, 'Specify limit at most once')
        limit = decimal(values[0], 100)
        if limit == 0:
            raise RequestError(400, 'Limit must be between 1 and 100')
        rows = db.execute(
            f'''SELECT {EVENT_FIELDS} FROM events WHERE inbox_id = ?
                ORDER BY received_at DESC, id DESC LIMIT ?''',
            (inbox_id, limit),
        )
        return 200, {'events': [dict(row) for row in rows]}

    def get_event(self, db, event_id):
        row = db.execute(
            f'SELECT {EVENT_FIELDS}, body, headers_json FROM events WHERE id = ?', (event_id,),
        ).fetchone()
        if row is None:
            raise RequestError(404, 'Event not found')
        event = dict(row)
        event['headers'] = json.loads(event.pop('headers_json'))
        return 200, event

    def get_retention(self, db, inbox_id):
        row = db.execute(
            '''SELECT p.max_age_seconds FROM inboxes AS i
               LEFT JOIN retention_policies AS p ON p.inbox_id = i.id WHERE i.id = ?''',
            (inbox_id,),
        ).fetchone()
        if row is None:
            raise RequestError(404, 'Inbox not found')
        return 200, dict(row)

    def put_retention(self, db, inbox_id):
        policy = json_object(self.text_body)
        if policy.keys() != {'max_age_seconds'}:
            raise RequestError(400, 'Expected exactly max_age_seconds')
        age = policy['max_age_seconds']
        if age is not None and (type(age) is not int or not 1 <= age <= MAX_AGE):
            raise RequestError(400, 'Invalid max_age_seconds')
        db.execute('BEGIN IMMEDIATE')
        require_inbox(db, inbox_id)
        if age is None:
            db.execute('DELETE FROM retention_policies WHERE inbox_id = ?', (inbox_id,))
        else:
            db.execute(
                '''INSERT INTO retention_policies (inbox_id, max_age_seconds) VALUES (?, ?)
                   ON CONFLICT(inbox_id) DO UPDATE SET max_age_seconds = excluded.max_age_seconds''',
                (inbox_id, age),
            )
        return 200, policy

    def expire_events(self, db, inbox_id):
        db.execute('BEGIN IMMEDIATE')
        _, policy = self.get_retention(db, inbox_id)
        options = json_object(self.text_body) if self.text_body else {}
        limit = options.get('limit', 100)
        if options.keys() - {'limit'} or type(limit) is not int or not 1 <= limit <= 100:
            raise RequestError(400, 'Expected an optional integer limit between 1 and 100')
        age = policy['max_age_seconds']
        if age is None:
            return 200, {'deleted': 0}
        cutoff = microseconds_since_epoch(utc_now() - timedelta(seconds=age))
        db.create_function('received_instant', 1, stored_instant, deterministic=True)
        cursor = db.execute(
            '''DELETE FROM events WHERE inbox_id = ? AND id IN (
                   SELECT id FROM events WHERE inbox_id = ? AND received_instant(received_at) <= ?
                   ORDER BY received_instant(received_at) ASC, id ASC LIMIT ?
               )''',
            (inbox_id, inbox_id, cutoff, limit),
        )
        return 200, {'deleted': cursor.rowcount}


def main():
    token = os.environ.get('PHOENIX_ADMIN_TOKEN')
    if not token:
        raise SystemExit('PHOENIX_ADMIN_TOKEN is required')
    path = os.environ.get('PHOENIX_DB_PATH', 'phoenix.sqlite')
    try:
        port = int(os.environ.get('PORT', '8787'))
        migrate(path)
        with PhoenixServer(('127.0.0.1', port), path, token) as server:
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (ValueError, OverflowError, OSError, sqlite3.Error):
        raise SystemExit('Phoenix could not start. Check the port and database configuration.') from None


if __name__ == '__main__':
    main()

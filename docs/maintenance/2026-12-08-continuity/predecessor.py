import hashlib
import heapq
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote


MAX_BODY_BYTES = 65536
MAX_AGE_SECONDS = 2592000
MAX_BATCH_SIZE = 100
CAPTURED_HEADERS = ('content-type', 'x-webhook-id', 'x-event-type')
EVENT_COLUMNS = 'id, inbox_id, external_id, received_at, body_sha256'
DECIMAL_DIGITS = re.compile(r'[0-9]+')
TIMESTAMP_FRACTION = re.compile(r'(\d{2}:\d{2}:\d{2})[.,]([0-9]+)')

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


def utc_now():
    return datetime.now(timezone.utc)


def instant_key(value):
    # Keep fractional precision for ordering, including legacy timestamps.
    match = TIMESTAMP_FRACTION.search(value)
    fraction = ''
    if match:
        fraction = match.group(2).rstrip('0')
        value = value[:match.start(1)] + match.group(1) + value[match.end():]
    if value.endswith('Z'):
        value = value[:-1] + '+00:00'
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return instant.astimezone(timezone.utc), fraction


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def new_id():
    return uuid.uuid4().hex


def require_inbox(db, inbox_id):
    if db.execute('SELECT 1 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone() is None:
        raise RequestError(404, 'Inbox not found')


def policy_age(db, inbox_id):
    row = db.execute(
        'SELECT max_age_seconds FROM retention_policies WHERE inbox_id = ?',
        (inbox_id,),
    ).fetchone()
    return row['max_age_seconds'] if row is not None else None


def unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Repeated JSON key')
        result[key] = value
    return result


def invalid_json_constant(value):
    raise ValueError('Invalid JSON constant')


def json_object(text):
    try:
        value = json.loads(text, object_pairs_hook=unique_json_object,
                           parse_constant=invalid_json_constant)
    except (ValueError, RecursionError):
        raise RequestError(400, 'Invalid JSON') from None
    if not isinstance(value, dict):
        raise RequestError(400, 'Expected a JSON object')
    return value


def decimal_value(text, maximum):
    if not DECIMAL_DIGITS.fullmatch(text):
        raise RequestError(400, 'Expected a decimal integer')
    digits = text.lstrip('0') or '0'
    if len(digits) > len(str(maximum)):
        return maximum + 1
    return int(digits)


def event_list_limit(query):
    values = parse_qs(query, keep_blank_values=True).get('limit', [])
    if not values:
        return 20
    if len(values) != 1:
        raise RequestError(400, 'Specify limit at most once')
    limit = decimal_value(values[0], MAX_BATCH_SIZE)
    if not 1 <= limit <= MAX_BATCH_SIZE:
        raise RequestError(400, 'Limit must be between 1 and 100')
    return limit


class Server(ThreadingHTTPServer):
    def __init__(self, address, db_path, admin_token):
        self.db_path = db_path
        self.admin_authorization = ('Bearer ' + admin_token).encode('utf-8')
        super().__init__(address, Handler)

    def handle_error(self, request, client_address):
        pass


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def log_message(self, format, *args):
        pass

    def __getattr__(self, name):
        if name.startswith('do_'):
            return self.dispatch
        raise AttributeError(name)

    def respond(self, status, payload, allowed=None):
        data = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode('utf-8')
        self.close_connection = True
        if self.request_version == 'HTTP/0.9':
            self.request_version = 'HTTP/1.0'
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Connection', 'close')
        if allowed:
            self.send_header('Allow', ', '.join(allowed))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        self.respond(code, {'error': HTTPStatus(code).phrase})

    def require_admin(self):
        values = self.headers.get_all('Authorization', [])
        candidate = values[0].encode('latin-1') if len(values) == 1 else b''
        if not hmac.compare_digest(candidate, self.server.admin_authorization):
            raise RequestError(401, 'Unauthorized')

    def read_body(self):
        if 'Transfer-Encoding' in self.headers:
            raise RequestError(400, 'Transfer-Encoding is unsupported')
        lengths = self.headers.get_all('Content-Length', [])
        if not lengths:
            if self.command == 'PUT':
                raise RequestError(400, 'Missing Content-Length')
            length = 0
        else:
            if len(lengths) != 1:
                raise RequestError(400, 'Invalid Content-Length')
            length = decimal_value(lengths[0].strip(' \t'), MAX_BODY_BYTES)
            if length > MAX_BODY_BYTES:
                raise RequestError(413, 'Request body exceeds 65536 bytes')
        try:
            body = self.rfile.read(length)
        except TimeoutError:
            raise RequestError(400, 'Incomplete request body') from None
        if len(body) != length:
            raise RequestError(400, 'Incomplete request body')
        try:
            return body.decode('utf-8')
        except UnicodeDecodeError:
            raise RequestError(400, 'Request body is not valid UTF-8') from None

    def route(self, path):
        parts = [unquote(part) for part in path.split('/')[1:]]
        if path == '/health':
            return {'GET': self.health}, ()
        if path == '/api/inboxes':
            return {'GET': self.list_inboxes, 'POST': self.create_inbox}, ()
        if len(parts) == 3 and parts[0] == 'hooks' and all(parts[1:]):
            return {'POST': self.receive_hook}, tuple(parts[1:])
        if len(parts) == 3 and parts[:2] == ['api', 'events'] and parts[2]:
            return {'GET': self.get_event}, (parts[2],)
        if len(parts) == 4 and parts[:2] == ['api', 'inboxes'] and parts[2]:
            methods = {
                'events': {'GET': self.list_events},
                'retention': {'GET': self.get_retention, 'PUT': self.put_retention},
                'expire': {'POST': self.expire_events},
            }.get(parts[3])
            if methods is not None:
                return methods, (parts[2],)
        raise RequestError(404, 'Resource not found')

    def dispatch(self):
        try:
            path, _, query = self.path.partition('?')
            if path.startswith('/api/'):
                self.require_admin()
            methods, arguments = self.route(path)
            endpoint = methods.get(self.command)
            if endpoint is None:
                self.respond(405, {'error': 'Method not allowed'}, allowed=methods)
                return
            body = self.read_body()
            with closing(connect(self.server.db_path)) as db:
                status, payload = endpoint(db, body, query, *arguments)
        except RequestError as error:
            status, payload = error.status, {'error': str(error)}
        except Exception:
            status, payload = 500, {'error': 'Internal server error'}
        self.respond(status, payload)

    def health(self, db, body, query):
        return 200, {'status': 'ok', 'schema_version': 2}

    def create_inbox(self, db, body, query):
        name = json_object(body).get('name')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise RequestError(400, 'Name must have 1 to 80 characters after trimming')
        name = name.strip()
        try:
            name.encode('utf-8')
        except UnicodeEncodeError:
            raise RequestError(400, 'Name contains invalid Unicode') from None
        inbox_id = new_id()
        token = secrets.token_urlsafe(32)
        created_at = utc_now().isoformat()
        with db:
            db.execute(
                '''INSERT INTO inboxes (id, name, token_sha256, created_at)
                   VALUES (?, ?, ?, ?)''',
                (inbox_id, name, sha256(token.encode('ascii')), created_at),
            )
        return 201, {'id': inbox_id, 'name': name, 'created_at': created_at, 'token': token}

    def list_inboxes(self, db, body, query):
        rows = db.execute('SELECT id, name, created_at FROM inboxes ORDER BY created_at DESC, id DESC')
        return 200, {'inboxes': [dict(row) for row in rows]}

    def receive_hook(self, db, body, query, inbox_id, token):
        inbox = db.execute('SELECT token_sha256 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone()
        digest = sha256(token.encode('utf-8'))
        if inbox is None or not hmac.compare_digest(inbox['token_sha256'], digest):
            raise RequestError(404, 'Inbox not found')
        headers = {name: self.headers[name] for name in CAPTURED_HEADERS if name in self.headers}
        external_id = headers.get('x-webhook-id') or None
        with db:
            db.execute('BEGIN IMMEDIATE')
            if external_id is not None:
                existing = db.execute(
                    'SELECT id, body FROM events WHERE inbox_id = ? AND external_id = ?',
                    (inbox_id, external_id),
                ).fetchone()
                if existing is not None:
                    if existing['body'] != body:
                        raise RequestError(409, 'Webhook ID already used with a different body')
                    return 200, {'id': existing['id'], 'duplicate': True}
            event_id = new_id()
            db.execute(
                '''INSERT INTO events
                   (id, inbox_id, external_id, received_at, headers_json, body, body_sha256)
                   VALUES (?, ?, ?, ?, ?, ?, ?)''',
                (event_id, inbox_id, external_id, utc_now().isoformat(), json.dumps(headers),
                 body, sha256(body.encode('utf-8'))),
            )
        return 201, {'id': event_id, 'duplicate': False}

    def list_events(self, db, body, query, inbox_id):
        require_inbox(db, inbox_id)
        limit = event_list_limit(query)
        rows = db.execute(
            f'''SELECT {EVENT_COLUMNS} FROM events WHERE inbox_id = ?
                ORDER BY received_at DESC, id DESC LIMIT ?''',
            (inbox_id, limit),
        )
        return 200, {'events': [dict(row) for row in rows]}

    def get_event(self, db, body, query, event_id):
        row = db.execute(
            f'SELECT {EVENT_COLUMNS}, body, headers_json FROM events WHERE id = ?',
            (event_id,),
        ).fetchone()
        if row is None:
            raise RequestError(404, 'Event not found')
        event = dict(row)
        event['headers'] = json.loads(event.pop('headers_json'))
        return 200, event

    def get_retention(self, db, body, query, inbox_id):
        require_inbox(db, inbox_id)
        return 200, {'max_age_seconds': policy_age(db, inbox_id)}

    def put_retention(self, db, body, query, inbox_id):
        with db:
            db.execute('BEGIN IMMEDIATE')
            require_inbox(db, inbox_id)
            policy = json_object(body)
            if policy.keys() != {'max_age_seconds'}:
                raise RequestError(400, 'Expected exactly the max_age_seconds key')
            age = policy['max_age_seconds']
            if age is not None and (type(age) is not int or not 1 <= age <= MAX_AGE_SECONDS):
                raise RequestError(400, 'max_age_seconds must be null or an integer between 1 and 2592000')
            if age is None:
                db.execute('DELETE FROM retention_policies WHERE inbox_id = ?', (inbox_id,))
            else:
                db.execute(
                    '''INSERT INTO retention_policies (inbox_id, max_age_seconds) VALUES (?, ?)
                       ON CONFLICT(inbox_id) DO UPDATE SET max_age_seconds = excluded.max_age_seconds''',
                    (inbox_id, age),
                )
        return 200, policy

    def expire_events(self, db, body, query, inbox_id):
        with db:
            db.execute('BEGIN IMMEDIATE')
            require_inbox(db, inbox_id)
            options = json_object(body) if body else {}
            limit = options.get('limit', MAX_BATCH_SIZE)
            if options.keys() - {'limit'} or type(limit) is not int or not 1 <= limit <= MAX_BATCH_SIZE:
                raise RequestError(400, 'Expected only an optional integer limit between 1 and 100')
            age = policy_age(db, inbox_id)
            if age is None:
                return 200, {'deleted': 0}
            cutoff = instant_key((utc_now() - timedelta(seconds=age)).isoformat())
            rows = db.execute('SELECT id, received_at FROM events WHERE inbox_id = ?', (inbox_id,))
            ordered = ((instant_key(row['received_at']), row['id']) for row in rows)
            oldest = heapq.nsmallest(limit, (item for item in ordered if item[0] <= cutoff))
            deleted = db.executemany(
                'DELETE FROM events WHERE inbox_id = ? AND id = ?',
                ((inbox_id, event_id) for _, event_id in oldest),
            ).rowcount
        return 200, {'deleted': deleted}


def main():
    token = os.environ.get('PHOENIX_ADMIN_TOKEN')
    if not token:
        sys.exit('PHOENIX_ADMIN_TOKEN is required')
    path = os.environ.get('PHOENIX_DB_PATH', 'phoenix.sqlite')
    try:
        port = int(os.environ.get('PORT', '8787'))
        migrate(path)
        with Server(('127.0.0.1', port), path, token) as server:
            server.serve_forever()
    except KeyboardInterrupt:
        return
    except (OSError, OverflowError, ValueError, sqlite3.Error):
        sys.exit('Phoenix startup failed')


if __name__ == '__main__':
    main()

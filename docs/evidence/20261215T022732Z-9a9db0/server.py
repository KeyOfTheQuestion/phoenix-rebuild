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
from urllib.parse import parse_qs, urlsplit


DB_PATH = os.environ.get('PHOENIX_DB_PATH', 'phoenix.sqlite')
ADMIN_TOKEN = os.environ.get('PHOENIX_ADMIN_TOKEN')
MAX_BODY = 65536
MAX_AGE = 2592000
EVENT_FIELDS = 'id, inbox_id, external_id, received_at, body_sha256'


class HTTPError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def connect_db():
    db = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA busy_timeout=30000')
    return db


def migrate():
    with closing(connect_db()) as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1, 2):
                raise RuntimeError('Unsupported database schema version')
            if version in (0, 1):
                db.execute('''CREATE TABLE IF NOT EXISTS inboxes (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    token_sha256 TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )''')
                db.execute('''CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY,
                    inbox_id TEXT NOT NULL REFERENCES inboxes(id),
                    external_id TEXT,
                    received_at TEXT NOT NULL,
                    headers_json TEXT NOT NULL,
                    body TEXT NOT NULL,
                    body_sha256 TEXT NOT NULL,
                    UNIQUE(inbox_id, external_id)
                )''')
                db.execute('''CREATE TABLE IF NOT EXISTS retention_policies (
                    inbox_id TEXT PRIMARY KEY REFERENCES inboxes(id),
                    max_age_seconds INTEGER NOT NULL CHECK(max_age_seconds BETWEEN 1 AND 2592000)
                )''')
                db.execute('PRAGMA user_version=2')
            db.commit()
        except BaseException:
            db.rollback()
            raise


def new_id():
    return secrets.token_urlsafe(24)


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def instant(value):
    if value.endswith('Z'):
        value = value[:-1] + '+00:00'
    value = re.sub(r'(\d{2}:\d{2}:\d{2})[.,](\d+)',
                   lambda m: m.group(1) + '.' + (m.group(2) + '000000')[:6], value, count=1)
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def reject_constant(value):
    raise ValueError('Invalid JSON constant')


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def json_object(body):
    try:
        value = json.loads(body, parse_constant=reject_constant, object_pairs_hook=unique_object)
    except (ValueError, RecursionError, OverflowError):
        raise HTTPError(400, 'Invalid JSON')
    if type(value) is not dict:
        raise HTTPError(400, 'Expected a JSON object')
    return value


def bounded_integer(value, maximum):
    if type(value) is not int or not 1 <= value <= maximum:
        raise HTTPError(400, 'Integer outside permitted range')
    return value


def query_limit(query):
    values = parse_qs(query, keep_blank_values=True).get('limit')
    if values is None:
        return 20
    if len(values) != 1 or re.fullmatch(r'[0-9]+', values[0]) is None:
        raise HTTPError(400, 'Invalid limit')
    digits = values[0].lstrip('0') or '0'
    if len(digits) > 3:
        raise HTTPError(400, 'Invalid limit')
    return bounded_integer(int(digits), 100)


def require_inbox(db, inbox_id):
    row = db.execute('SELECT 1 FROM inboxes WHERE id=?', (inbox_id,)).fetchone()
    if row is None:
        raise HTTPError(404, 'Inbox not found')


def get_policy(db, inbox_id):
    row = db.execute('''SELECT p.max_age_seconds FROM inboxes AS i
                        LEFT JOIN retention_policies AS p ON p.inbox_id=i.id
                        WHERE i.id=?''', (inbox_id,)).fetchone()
    if row is None:
        raise HTTPError(404, 'Inbox not found')
    return row['max_age_seconds']


def create_inbox(db, body):
    obj = json_object(body)
    name = obj.get('name')
    if not isinstance(name, str):
        raise HTTPError(400, 'Invalid inbox name')
    name = name.strip()
    if not 1 <= len(name) <= 80:
        raise HTTPError(400, 'Invalid inbox name')
    try:
        name.encode('utf-8')
    except UnicodeEncodeError:
        raise HTTPError(400, 'Invalid inbox name')
    inbox_id = new_id()
    token = secrets.token_urlsafe(32)
    created_at = timestamp()
    db.execute('BEGIN IMMEDIATE')
    db.execute('''INSERT INTO inboxes (id, name, token_sha256, created_at)
                  VALUES (?, ?, ?, ?)''',
               (inbox_id, name, digest(token.encode('utf-8')), created_at))
    db.commit()
    return 201, {'id': inbox_id, 'name': name, 'created_at': created_at, 'token': token}


def receive_hook(db, inbox_id, token, body, headers):
    db.execute('BEGIN IMMEDIATE')
    inbox = db.execute('SELECT token_sha256 FROM inboxes WHERE id=?', (inbox_id,)).fetchone()
    supplied = digest(token.encode('utf-8'))
    if inbox is None or not hmac.compare_digest(inbox['token_sha256'], supplied):
        raise HTTPError(404, 'Hook not found')
    captured = {}
    for name in ('content-type', 'x-webhook-id', 'x-event-type'):
        value = headers.get(name)
        if value is not None:
            captured[name] = value
    external_id = captured.get('x-webhook-id') or None
    body_hash = digest(body.encode('utf-8'))
    if external_id is not None:
        previous = db.execute('''SELECT id, body FROM events
                                 WHERE inbox_id=? AND external_id=?''',
                              (inbox_id, external_id)).fetchone()
        if previous is not None:
            if previous['body'] != body:
                raise HTTPError(409, 'Webhook ID already used with a different body')
            db.commit()
            return 200, {'id': previous['id'], 'duplicate': True}
    event_id = new_id()
    db.execute('''INSERT INTO events
                  (id, inbox_id, external_id, received_at, headers_json, body, body_sha256)
                  VALUES (?, ?, ?, ?, ?, ?, ?)''',
               (event_id, inbox_id, external_id, timestamp(),
                json.dumps(captured, separators=(',', ':')), body, body_hash))
    db.commit()
    return 201, {'id': event_id, 'duplicate': False}


def set_policy(db, inbox_id, body):
    obj = json_object(body)
    if set(obj) != {'max_age_seconds'}:
        raise HTTPError(400, 'Expected only max_age_seconds')
    age = obj['max_age_seconds']
    if age is not None:
        bounded_integer(age, MAX_AGE)
    db.execute('BEGIN IMMEDIATE')
    require_inbox(db, inbox_id)
    if age is None:
        db.execute('DELETE FROM retention_policies WHERE inbox_id=?', (inbox_id,))
    else:
        db.execute('''INSERT INTO retention_policies (inbox_id, max_age_seconds)
                      VALUES (?, ?) ON CONFLICT(inbox_id) DO UPDATE SET
                      max_age_seconds=excluded.max_age_seconds''', (inbox_id, age))
    db.commit()
    return 200, {'max_age_seconds': age}


def expire(db, inbox_id, body):
    obj = {} if body == '' else json_object(body)
    if set(obj) - {'limit'}:
        raise HTTPError(400, 'Unexpected expiration parameter')
    limit = bounded_integer(obj.get('limit', 100), 100)
    db.execute('BEGIN IMMEDIATE')
    age = get_policy(db, inbox_id)
    now = datetime.now(timezone.utc)
    deleted = 0
    if age is not None:
        cutoff = now - timedelta(seconds=age)
        eligible = []
        rows = db.execute('SELECT id, received_at FROM events WHERE inbox_id=?', (inbox_id,))
        for row in rows:
            received = instant(row['received_at'])
            if received <= cutoff:
                eligible.append((received, row['id']))
        eligible.sort()
        ids = [item[1] for item in eligible[:limit]]
        if ids:
            placeholders = ','.join('?' for _ in ids)
            cursor = db.execute('DELETE FROM events WHERE inbox_id=? AND id IN (' + placeholders + ')',
                                [inbox_id] + ids)
            deleted = cursor.rowcount
    db.commit()
    return 200, {'deleted': deleted}


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'

    def log_message(self, format, *args):
        pass

    def log_request(self, code='-', size='-'):
        pass

    def log_error(self, format, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def send_json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        self.close_connection = True
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Connection', 'close')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if getattr(self, 'command', None) != 'HEAD':
            self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        if code == 501:
            code = 405
        if getattr(self, 'request_version', None) == 'HTTP/0.9':
            self.request_version = 'HTTP/1.0'
        description = self.responses.get(code, ('Request rejected',))[0]
        self.send_json(code, {'error': description})

    def __getattr__(self, name):
        if name.startswith('do_'):
            return self.dispatch
        raise AttributeError(name)

    def authenticate(self):
        values = self.headers.get_all('Authorization', [])
        supplied = values[0].encode('latin-1') if len(values) == 1 else b''
        expected = b'Bearer ' + ADMIN_TOKEN.encode('utf-8')
        if not hmac.compare_digest(supplied, expected):
            raise HTTPError(401, 'Unauthorized')

    def read_body(self):
        if self.headers.get_all('Transfer-Encoding') is not None:
            raise HTTPError(400, 'Transfer-Encoding is not supported')
        lengths = self.headers.get_all('Content-Length', [])
        if not lengths:
            if self.command in ('PUT', 'PATCH'):
                raise HTTPError(400, 'Missing Content-Length')
            return ''
        if len(lengths) != 1:
            raise HTTPError(400, 'Invalid Content-Length')
        value = lengths[0].strip(' \t')
        if re.fullmatch(r'[0-9]+', value) is None:
            raise HTTPError(400, 'Invalid Content-Length')
        value = value.lstrip('0') or '0'
        if len(value) > 5 or int(value) > MAX_BODY:
            raise HTTPError(413, 'Body too large')
        size = int(value)
        try:
            raw = self.rfile.read(size)
        except (OSError, TimeoutError):
            raise HTTPError(400, 'Incomplete request body')
        if len(raw) != size:
            raise HTTPError(400, 'Incomplete request body')
        try:
            return raw.decode('utf-8')
        except UnicodeDecodeError:
            raise HTTPError(400, 'Invalid UTF-8')

    def require_method(self, *methods):
        if self.command not in methods:
            raise HTTPError(405, 'Method not allowed')

    def dispatch(self):
        self.close_connection = True
        try:
            try:
                target = urlsplit(self.path)
            except ValueError:
                raise HTTPError(400, 'Invalid request target')
            path = target.path
            if path.startswith('/api/'):
                self.authenticate()
            self.require_method('GET', 'POST', 'PUT')
            body = self.read_body()
            if path == '/health':
                self.require_method('GET')
                status, payload = 200, {'status': 'ok', 'schema_version': 2}
            else:
                with closing(connect_db()) as db:
                    try:
                        status, payload = self.route(db, path, target.query, body)
                    finally:
                        if db.in_transaction:
                            db.rollback()
        except HTTPError as exc:
            status, payload = exc.status, {'error': exc.message}
        except Exception:
            status, payload = 500, {'error': 'Internal server error'}
        try:
            self.send_json(status, payload)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True

    def route(self, db, path, query, body):
        if path == '/api/inboxes':
            self.require_method('GET', 'POST')
            if self.command == 'POST':
                return create_inbox(db, body)
            rows = db.execute('SELECT id, name, created_at FROM inboxes ORDER BY created_at DESC, id DESC')
            return 200, {'inboxes': [dict(row) for row in rows]}

        match = re.fullmatch(r'/hooks/([^/]+)/([^/]+)', path)
        if match:
            self.require_method('POST')
            return receive_hook(db, match.group(1), match.group(2), body, self.headers)

        match = re.fullmatch(r'/api/inboxes/([^/]+)/(events|retention|expire)', path)
        if match:
            inbox_id, action = match.groups()
            if action == 'events':
                self.require_method('GET')
                limit = query_limit(query)
                require_inbox(db, inbox_id)
                rows = db.execute('SELECT ' + EVENT_FIELDS + ' FROM events WHERE inbox_id=? '
                                  'ORDER BY received_at DESC, id DESC LIMIT ?', (inbox_id, limit))
                return 200, {'events': [dict(row) for row in rows]}
            if action == 'retention':
                self.require_method('GET', 'PUT')
                if self.command == 'PUT':
                    return set_policy(db, inbox_id, body)
                return 200, {'max_age_seconds': get_policy(db, inbox_id)}
            self.require_method('POST')
            return expire(db, inbox_id, body)

        match = re.fullmatch(r'/api/events/([^/]+)', path)
        if match:
            self.require_method('GET')
            row = db.execute('SELECT ' + EVENT_FIELDS + ', body, headers_json FROM events WHERE id=?',
                             (match.group(1),)).fetchone()
            if row is None:
                raise HTTPError(404, 'Event not found')
            event = dict(row)
            event['headers'] = json.loads(event.pop('headers_json'))
            return 200, event

        raise HTTPError(404, 'Resource not found')


class Server(ThreadingHTTPServer):
    request_queue_size = 128
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


def main():
    if not ADMIN_TOKEN:
        raise SystemExit('PHOENIX_ADMIN_TOKEN is required')
    port = int(os.environ.get('PORT', '8787'))
    migrate()
    with Server(('127.0.0.1', port), Handler) as server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()

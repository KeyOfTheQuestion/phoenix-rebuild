import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs


MAX_BODY_BYTES = 65536
MAX_RETENTION_SECONDS = 2592000
EVENT_FIELDS = 'id, inbox_id, external_id, received_at, body_sha256'
CAPTURED_HEADERS = ('content-type', 'x-webhook-id', 'x-event-type')
ROUTES = (
    (re.compile(r'/health'), {'GET': 'health'}),
    (re.compile(r'/api/inboxes'), {'GET': 'list_inboxes', 'POST': 'create_inbox'}),
    (re.compile(r'/api/inboxes/([^/]+)/events'), {'GET': 'list_events'}),
    (re.compile(r'/api/events/([^/]+)'), {'GET': 'get_event'}),
    (re.compile(r'/api/inboxes/([^/]+)/retention'), {'GET': 'get_retention', 'PUT': 'put_retention'}),
    (re.compile(r'/api/inboxes/([^/]+)/expire'), {'POST': 'expire'}),
    (re.compile(r'/hooks/([^/]+)/([^/]+)'), {'POST': 'receive_hook'}),
)


class HTTPError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def connect(path):
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys = ON')
    return db


@contextmanager
def transaction(db):
    db.execute('BEGIN IMMEDIATE')
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def migrate(path):
    with closing(connect(path)) as db, transaction(db):
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == 2:
            return
        if version not in (0, 1):
            raise RuntimeError('Unsupported database schema version')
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
        db.execute('PRAGMA user_version = 2')


def utc_now():
    return datetime.now(timezone.utc)


def timestamp():
    return utc_now().isoformat(timespec='microseconds')


def parse_instant(value):
    if value.endswith('Z'):
        value = value[:-1] + '+00:00'
    # Python 3.9 accepts three or six fractional digits in fromisoformat.
    value = re.sub(r'([.,])([0-9]+)(?=[+-]|$)',
                   lambda match: '.' + match[2][:6].ljust(6, '0'), value)
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return instant.astimezone(timezone.utc)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require_inbox(db, inbox_id):
    if db.execute('SELECT 1 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone() is None:
        raise HTTPError(404, 'Inbox not found')


def read_policy(db, inbox_id):
    row = db.execute('''SELECT p.max_age_seconds FROM inboxes AS i
                        LEFT JOIN retention_policies AS p ON p.inbox_id = i.id
                        WHERE i.id = ?''', (inbox_id,)).fetchone()
    if row is None:
        raise HTTPError(404, 'Inbox not found')
    return row['max_age_seconds']


def invalid_json_constant(value):
    raise ValueError('Invalid JSON constant')


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Repeated JSON key')
        result[key] = value
    return result


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def log_message(self, *args):
        pass

    def __getattr__(self, name):
        if name.startswith('do_'):
            return self.dispatch
        raise AttributeError(name)

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self.respond(code, {'error': self.responses.get(code, ('Request failed',))[0]})

    def respond(self, status, payload, headers=None):
        body = json.dumps(payload, ensure_ascii=True, separators=(',', ':')).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        if self.close_connection:
            self.send_header('Connection', 'close')
        if headers:
            for key, value in headers.items():
                self.send_header(key, value)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def body_length(self, required):
        if self.headers.get_all('Transfer-Encoding') is not None:
            raise HTTPError(400, 'Transfer-Encoding is unsupported')
        lengths = self.headers.get_all('Content-Length', [])
        if not lengths and not required:
            return 0
        if len(lengths) != 1 or not re.fullmatch(r'[0-9]+', lengths[0].strip(' \t')):
            raise HTTPError(400, 'Invalid Content-Length')
        digits = lengths[0].strip(' \t').lstrip('0')
        if len(digits) > 5:
            raise HTTPError(413, 'Body too large')
        length = int(digits or '0')
        if length > MAX_BODY_BYTES:
            raise HTTPError(413, 'Body too large')
        return length

    def read_body(self, length):
        try:
            raw = self.rfile.read(length)
        except OSError:
            raise HTTPError(400, 'Incomplete request body') from None
        if len(raw) != length:
            raise HTTPError(400, 'Incomplete request body')
        try:
            return raw.decode('utf-8'), raw
        except UnicodeDecodeError:
            raise HTTPError(400, 'Body must be valid UTF-8') from None

    def dispatch(self):
        try:
            path, _, query = self.path.partition('?')
            if path.startswith('/api/'):
                credentials = self.headers.get_all('Authorization', [])
                if len(credentials) != 1 or not hmac.compare_digest(
                    credentials[0].encode('iso-8859-1'), self.server.admin_credential
                ):
                    raise HTTPError(401, 'Unauthorized')
            for pattern, methods in ROUTES:
                match = pattern.fullmatch(path)
                if match is not None:
                    break
            else:
                self.body_length(required=False)
                if self.command not in ('GET', 'POST', 'PUT'):
                    raise HTTPError(405, 'Method not allowed')
                raise HTTPError(404, 'Resource not found')
            action = methods.get(self.command)
            length = self.body_length(required=action in ('create_inbox', 'put_retention', 'receive_hook'))
            if action is None:
                self.close_connection = True
                self.respond(405, {'error': 'Method not allowed'}, {'Allow': ', '.join(methods)})
                return
            self.query = query
            self.body, self.raw_body = self.read_body(length)
            if action == 'health':
                status, payload = 200, {'status': 'ok', 'schema_version': 2}
            else:
                with closing(connect(self.server.db_path)) as db:
                    status, payload = getattr(self, action)(db, *match.groups())
        except HTTPError as exc:
            self.close_connection = True
            status, payload = exc.status, {'error': str(exc)}
        except Exception:
            self.close_connection = True
            status, payload = 500, {'error': 'Internal server error'}
        self.respond(status, payload)

    def json_object(self):
        try:
            value = json.loads(self.body, parse_constant=invalid_json_constant,
                               object_pairs_hook=unique_object)
        except (ValueError, RecursionError):
            raise HTTPError(400, 'Invalid JSON') from None
        if not isinstance(value, dict):
            raise HTTPError(400, 'Expected a JSON object')
        return value

    def create_inbox(self, db):
        name = self.json_object().get('name')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise HTTPError(400, 'Invalid inbox name')
        name = name.strip()
        try:
            name.encode('utf-8')
        except UnicodeEncodeError:
            raise HTTPError(400, 'Invalid inbox name') from None
        inbox_id = secrets.token_urlsafe(24)
        token = secrets.token_urlsafe(32)
        created_at = timestamp()
        with transaction(db):
            db.execute('''INSERT INTO inboxes (id, name, token_sha256, created_at)
                          VALUES (?, ?, ?, ?)''', (inbox_id, name, digest(token.encode('ascii')), created_at))
        return 201, {'id': inbox_id, 'name': name, 'created_at': created_at, 'token': token}

    def list_inboxes(self, db):
        rows = db.execute('SELECT id, name, created_at FROM inboxes ORDER BY created_at DESC, id DESC')
        return 200, {'inboxes': [dict(row) for row in rows]}

    def receive_hook(self, db, inbox_id, token):
        headers = {key: self.headers[key] for key in CAPTURED_HEADERS if key in self.headers}
        external_id = headers.get('x-webhook-id') or None
        token_hash = digest(token.encode('utf-8'))
        with transaction(db):
            inbox = db.execute('SELECT token_sha256 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone()
            if inbox is None or not hmac.compare_digest(inbox['token_sha256'], token_hash):
                raise HTTPError(404, 'Inbox not found')
            if external_id is not None:
                existing = db.execute('SELECT id, body FROM events WHERE inbox_id = ? AND external_id = ?',
                                      (inbox_id, external_id)).fetchone()
                if existing is not None:
                    if existing['body'] != self.body:
                        raise HTTPError(409, 'Webhook ID already used with a different body')
                    return 200, {'id': existing['id'], 'duplicate': True}
            event_id = secrets.token_urlsafe(24)
            db.execute('''INSERT INTO events
                          (id, inbox_id, external_id, received_at, headers_json, body, body_sha256)
                          VALUES (?, ?, ?, ?, ?, ?, ?)''',
                       (event_id, inbox_id, external_id, timestamp(), json.dumps(headers),
                        self.body, digest(self.raw_body)))
        return 201, {'id': event_id, 'duplicate': False}

    def list_events(self, db, inbox_id):
        limits = parse_qs(self.query, keep_blank_values=True).get('limit', ['20'])
        if len(limits) != 1 or not re.fullmatch(r'[0-9]+', limits[0]):
            raise HTTPError(400, 'Invalid limit')
        digits = limits[0].lstrip('0')
        if not digits or len(digits) > 3 or int(digits) > 100:
            raise HTTPError(400, 'Invalid limit')
        with db:
            db.execute('BEGIN')
            require_inbox(db, inbox_id)
            rows = db.execute(f'''SELECT {EVENT_FIELDS} FROM events WHERE inbox_id = ?
                                  ORDER BY received_at DESC, id DESC LIMIT ?''', (inbox_id, int(digits)))
            events = [dict(row) for row in rows]
        return 200, {'events': events}

    def get_event(self, db, event_id):
        row = db.execute(f'SELECT {EVENT_FIELDS}, body, headers_json FROM events WHERE id = ?',
                         (event_id,)).fetchone()
        if row is None:
            raise HTTPError(404, 'Event not found')
        event = dict(row)
        event['headers'] = json.loads(event.pop('headers_json'))
        return 200, event

    def get_retention(self, db, inbox_id):
        return 200, {'max_age_seconds': read_policy(db, inbox_id)}

    def put_retention(self, db, inbox_id):
        payload = self.json_object()
        if payload.keys() != {'max_age_seconds'}:
            raise HTTPError(400, 'Expected exactly max_age_seconds')
        age = payload['max_age_seconds']
        if age is not None and (type(age) is not int or not 1 <= age <= MAX_RETENTION_SECONDS):
            raise HTTPError(400, 'Invalid max_age_seconds')
        with transaction(db):
            require_inbox(db, inbox_id)
            if age is None:
                db.execute('DELETE FROM retention_policies WHERE inbox_id = ?', (inbox_id,))
            else:
                db.execute('''INSERT INTO retention_policies (inbox_id, max_age_seconds) VALUES (?, ?)
                              ON CONFLICT(inbox_id) DO UPDATE SET max_age_seconds = excluded.max_age_seconds''',
                           (inbox_id, age))
        return 200, payload

    def expire(self, db, inbox_id):
        payload = self.json_object() if self.body else {}
        if payload.keys() - {'limit'}:
            raise HTTPError(400, 'Unexpected expiration option')
        limit = payload.get('limit', 100)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise HTTPError(400, 'Invalid limit')
        with transaction(db):
            age = read_policy(db, inbox_id)
            if age is None:
                return 200, {'deleted': 0}
            cutoff = utc_now() - timedelta(seconds=age)
            db.create_function('utc_timestamp', 1,
                               lambda value: parse_instant(value).isoformat(timespec='microseconds'),
                               deterministic=True)
            cursor = db.execute('''DELETE FROM events WHERE inbox_id = ? AND id IN (
                SELECT id FROM events WHERE inbox_id = ? AND utc_timestamp(received_at) <= ?
                ORDER BY utc_timestamp(received_at) ASC, id ASC LIMIT ?
            )''', (inbox_id, inbox_id, cutoff.isoformat(timespec='microseconds'), limit))
            deleted = cursor.rowcount
        return 200, {'deleted': deleted}


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass


def main():
    token = os.environ.get('PHOENIX_ADMIN_TOKEN')
    if not token:
        raise SystemExit('PHOENIX_ADMIN_TOKEN is required')
    path = os.environ.get('PHOENIX_DB_PATH', 'phoenix.sqlite')
    try:
        port = int(os.environ.get('PORT', '8787'))
        migrate(path)
        with Server(('127.0.0.1', port), Handler) as server:
            server.db_path = path
            server.admin_credential = ('Bearer ' + token).encode('utf-8')
            server.serve_forever()
    except KeyboardInterrupt:
        return
    except (ValueError, OverflowError, OSError, sqlite3.Error, RuntimeError):
        raise SystemExit('Phoenix startup failed') from None


if __name__ == '__main__':
    main()

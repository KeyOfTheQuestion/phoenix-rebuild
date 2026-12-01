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
from urllib.parse import parse_qs


BODY_LIMIT = 65536
MAX_AGE = 2592000
CAPTURED_HEADERS = ('content-type', 'x-webhook-id', 'x-event-type')
EVENT_SUMMARY = 'id, inbox_id, external_id, received_at, body_sha256'
ROUTES = (
    (re.compile(r'/health'), {'GET': 'health'}),
    (re.compile(r'/api/inboxes'), {'GET': 'list_inboxes', 'POST': 'create_inbox'}),
    (re.compile(r'/hooks/([^/]+)/([^/]+)'), {'POST': 'receive_hook'}),
    (re.compile(r'/api/inboxes/([^/]+)/events'), {'GET': 'list_events'}),
    (re.compile(r'/api/events/([^/]+)'), {'GET': 'get_event'}),
    (re.compile(r'/api/inboxes/([^/]+)/retention'), {'GET': 'get_retention', 'PUT': 'put_retention'}),
    (re.compile(r'/api/inboxes/([^/]+)/expire'), {'POST': 'expire_events'}),
)


class HTTPError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def connect(path):
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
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


def now_utc():
    return datetime.now(timezone.utc)


def timestamp():
    return now_utc().isoformat(timespec='microseconds')


def received_instant(value):
    if value.endswith('Z'):
        value = value[:-1] + '+00:00'
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return instant.astimezone(timezone.utc).isoformat(timespec='microseconds')


def json_object(text, *, unique_keys=False):
    def reject_constant(value):
        raise ValueError('Invalid JSON constant')

    def make_object(pairs):
        result = dict(pairs)
        if unique_keys and len(result) != len(pairs):
            raise ValueError('Duplicate JSON key')
        return result

    try:
        value = json.loads(text, parse_constant=reject_constant, object_pairs_hook=make_object)
        if not isinstance(value, dict):
            raise ValueError('Expected JSON object')
    except (ValueError, RecursionError):
        raise HTTPError(400, 'Expected a valid JSON object') from None
    return value


def decimal_value(text, maximum, status, message):
    if re.fullmatch(r'[0-9]+', text) is None:
        raise HTTPError(400, message)
    digits = text.lstrip('0') or '0'
    bound = str(maximum)
    if len(digits) > len(bound) or (len(digits) == len(bound) and digits > bound):
        raise HTTPError(status, message)
    return int(digits)


def require_inbox(db, inbox_id):
    if db.execute('SELECT 1 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone() is None:
        raise HTTPError(404, 'Inbox not found')


def retention_age(db, inbox_id):
    row = db.execute(
        'SELECT max_age_seconds FROM retention_policies WHERE inbox_id = ?', (inbox_id,)
    ).fetchone()
    return None if row is None else row['max_age_seconds']


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def log_message(self, format, *args):
        pass

    def respond(self, status, payload, allow=None):
        data = json.dumps(payload, ensure_ascii=True, separators=(',', ':')).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Connection', 'close')
        if allow is not None:
            self.send_header('Allow', allow)
        self.end_headers()
        if getattr(self, 'command', None) != 'HEAD':
            self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self.respond(code, {'error': self.responses.get(code, ('Request failed',))[0]})

    def __getattr__(self, name):
        if name.startswith('do_'):
            return self.dispatch
        raise AttributeError(name)

    def body_text(self):
        if self.headers.get_all('Transfer-Encoding') is not None:
            raise HTTPError(400, 'Transfer-Encoding is unsupported')
        lengths = self.headers.get_all('Content-Length', [])
        if not lengths:
            if self.command == 'PUT':
                raise HTTPError(400, 'Missing Content-Length')
            return ''
        if len(lengths) != 1:
            raise HTTPError(400, 'Invalid Content-Length')
        length = decimal_value(lengths[0].strip(' \t'), BODY_LIMIT, 413, 'Invalid or oversized body length')
        try:
            raw = self.rfile.read(length)
        except OSError:
            raise HTTPError(400, 'Incomplete request body') from None
        if len(raw) != length:
            raise HTTPError(400, 'Incomplete request body')
        try:
            return raw.decode('utf-8')
        except UnicodeDecodeError:
            raise HTTPError(400, 'Body must be valid UTF-8') from None

    def dispatch(self):
        self.close_connection = True
        path, _, query = self.path.partition('?')
        allow = None
        try:
            if path.startswith('/api/'):
                auth = self.headers.get_all('Authorization', [])
                if len(auth) != 1 or not hmac.compare_digest(auth[0].encode('latin-1'), self.server.admin_auth):
                    raise HTTPError(401, 'Unauthorized')
            for pattern, methods in ROUTES:
                match = pattern.fullmatch(path)
                if match is not None:
                    break
            else:
                raise HTTPError(404, 'Not found')
            action = methods.get(self.command)
            if action is None:
                allow = ', '.join(methods)
                raise HTTPError(405, 'Method not allowed')
            body = self.body_text()
            with closing(connect(self.server.db_path)) as db:
                status, payload = getattr(self, action)(db, body, query, *match.groups())
        except HTTPError as error:
            status, payload = error.status, {'error': error.message}
        except Exception:
            status, payload = 500, {'error': 'Internal server error'}
        try:
            self.respond(status, payload, allow)
        except OSError:
            pass

    def health(self, db, body, query):
        return 200, {'status': 'ok', 'schema_version': 2}

    def create_inbox(self, db, body, query):
        name = json_object(body).get('name')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise HTTPError(400, 'Invalid inbox name')
        name = name.strip()
        try:
            name.encode('utf-8')
        except UnicodeEncodeError:
            raise HTTPError(400, 'Invalid inbox name') from None
        inbox_id = secrets.token_urlsafe(18)
        token = secrets.token_urlsafe(32)
        created_at = timestamp()
        token_hash = hashlib.sha256(token.encode('ascii')).hexdigest()
        with db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT INTO inboxes (id, name, token_sha256, created_at) VALUES (?, ?, ?, ?)',
                       (inbox_id, name, token_hash, created_at))
        return 201, {'id': inbox_id, 'name': name, 'created_at': created_at, 'token': token}

    def list_inboxes(self, db, body, query):
        rows = db.execute('SELECT id, name, created_at FROM inboxes ORDER BY created_at DESC, id DESC')
        return 200, {'inboxes': [dict(row) for row in rows]}

    def receive_hook(self, db, body, query, inbox_id, token):
        token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
        headers = {name: self.headers[name] for name in CAPTURED_HEADERS if name in self.headers}
        external_id = headers.get('x-webhook-id') or None
        body_hash = hashlib.sha256(body.encode('utf-8')).hexdigest()
        with db:
            db.execute('BEGIN IMMEDIATE')
            inbox = db.execute('SELECT token_sha256 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone()
            if inbox is None or not hmac.compare_digest(inbox['token_sha256'], token_hash):
                raise HTTPError(404, 'Inbox not found')
            if external_id is not None:
                previous = db.execute('SELECT id, body FROM events WHERE inbox_id = ? AND external_id = ?',
                                      (inbox_id, external_id)).fetchone()
                if previous is not None:
                    if previous['body'] != body:
                        raise HTTPError(409, 'Webhook ID already used with a different body')
                    return 200, {'id': previous['id'], 'duplicate': True}
            event_id = secrets.token_urlsafe(18)
            db.execute('''INSERT INTO events
                (id, inbox_id, external_id, received_at, headers_json, body, body_sha256)
                VALUES (?, ?, ?, ?, ?, ?, ?)''',
                       (event_id, inbox_id, external_id, timestamp(), json.dumps(headers), body, body_hash))
        return 201, {'id': event_id, 'duplicate': False}

    def list_events(self, db, body, query, inbox_id):
        limits = parse_qs(query, keep_blank_values=True).get('limit', [])
        limit = 20
        if limits:
            if len(limits) != 1:
                raise HTTPError(400, 'Invalid limit')
            limit = decimal_value(limits[0], 100, 400, 'Invalid limit')
            if limit < 1:
                raise HTTPError(400, 'Invalid limit')
        require_inbox(db, inbox_id)
        rows = db.execute(f'''SELECT {EVENT_SUMMARY} FROM events WHERE inbox_id = ?
            ORDER BY received_at DESC, id DESC LIMIT ?''', (inbox_id, limit))
        return 200, {'events': [dict(row) for row in rows]}

    def get_event(self, db, body, query, event_id):
        row = db.execute(f'SELECT {EVENT_SUMMARY}, body, headers_json FROM events WHERE id = ?',
                         (event_id,)).fetchone()
        if row is None:
            raise HTTPError(404, 'Event not found')
        event = dict(row)
        event['headers'] = json.loads(event.pop('headers_json'))
        return 200, event

    def get_retention(self, db, body, query, inbox_id):
        require_inbox(db, inbox_id)
        return 200, {'max_age_seconds': retention_age(db, inbox_id)}

    def put_retention(self, db, body, query, inbox_id):
        policy = json_object(body, unique_keys=True)
        if policy.keys() != {'max_age_seconds'}:
            raise HTTPError(400, 'Expected max_age_seconds')
        age = policy['max_age_seconds']
        if age is not None and (type(age) is not int or not 1 <= age <= MAX_AGE):
            raise HTTPError(400, 'Invalid max_age_seconds')
        with db:
            db.execute('BEGIN IMMEDIATE')
            require_inbox(db, inbox_id)
            if age is None:
                db.execute('DELETE FROM retention_policies WHERE inbox_id = ?', (inbox_id,))
            else:
                db.execute('''INSERT INTO retention_policies (inbox_id, max_age_seconds) VALUES (?, ?)
                    ON CONFLICT(inbox_id) DO UPDATE SET max_age_seconds = excluded.max_age_seconds''',
                           (inbox_id, age))
        return 200, policy

    def expire_events(self, db, body, query, inbox_id):
        options = json_object(body, unique_keys=True) if body else {}
        limit = options.get('limit', 100)
        if options.keys() - {'limit'} or type(limit) is not int or not 1 <= limit <= 100:
            raise HTTPError(400, 'Invalid expiry options')
        deleted = 0
        with db:
            db.execute('BEGIN IMMEDIATE')
            require_inbox(db, inbox_id)
            age = retention_age(db, inbox_id)
            if age is not None:
                cutoff = (now_utc() - timedelta(seconds=age)).isoformat(timespec='microseconds')
                db.create_function('received_instant', 1, received_instant, deterministic=True)
                result = db.execute('''DELETE FROM events WHERE id IN (
                    SELECT id FROM events WHERE inbox_id = ? AND received_instant(received_at) <= ?
                    ORDER BY received_instant(received_at), id LIMIT ?
                )''', (inbox_id, cutoff, limit))
                deleted = result.rowcount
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
            server.admin_auth = b'Bearer ' + token.encode('utf-8')
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, OverflowError, ValueError, RuntimeError, sqlite3.Error):
        raise SystemExit('Could not start Phoenix. Check PORT and the database schema and path.') from None


if __name__ == '__main__':
    main()

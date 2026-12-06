import hashlib
import heapq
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


MAX_BODY = 65_536
MAX_AGE = 2_592_000
CAPTURED_HEADERS = ('content-type', 'x-webhook-id', 'x-event-type')
EVENT_FIELDS = 'id, inbox_id, external_id, received_at, body_sha256'
DECIMAL = re.compile(r'[0-9]+')
ROUTES = (
    (re.compile(r'/health'), ('GET',), 'health'),
    (re.compile(r'/api/inboxes'), ('GET', 'POST'), 'inboxes'),
    (re.compile(r'/hooks/([^/]+)/([^/]+)'), ('POST',), 'hook'),
    (re.compile(r'/api/inboxes/([^/]+)/events'), ('GET',), 'events'),
    (re.compile(r'/api/events/([^/]+)'), ('GET',), 'event'),
    (re.compile(r'/api/inboxes/([^/]+)/retention'), ('GET', 'PUT'), 'retention'),
    (re.compile(r'/api/inboxes/([^/]+)/expire'), ('POST',), 'expire'),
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


def now():
    return datetime.now(timezone.utc)


def timestamp():
    return now().isoformat(timespec='microseconds')


def received_instant(value):
    if value.endswith('Z'):
        value = value[:-1] + '+00:00'
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        return instant.replace(tzinfo=timezone.utc)
    return instant


def sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def invalid_constant(value):
    raise ValueError('Invalid JSON constant')


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def json_object(body):
    try:
        value = json.loads(body, parse_constant=invalid_constant, object_pairs_hook=unique_keys)
    except (ValueError, RecursionError):
        raise HTTPError(400, 'Invalid JSON') from None
    if not isinstance(value, dict):
        raise HTTPError(400, 'Expected a JSON object')
    return value


def require_inbox(db, inbox_id):
    if db.execute('SELECT id FROM inboxes WHERE id = ?', (inbox_id,)).fetchone() is None:
        raise HTTPError(404, 'Inbox not found')


def policy_for(db, inbox_id):
    row = db.execute('SELECT max_age_seconds FROM retention_policies WHERE inbox_id = ?', (inbox_id,)).fetchone()
    return None if row is None else row['max_age_seconds']


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, format, *args):
        pass

    def __getattr__(self, name):
        if name.startswith('do_'):
            return self.dispatch
        raise AttributeError(name)

    def send_json(self, status, payload, allow=None):
        data = json.dumps(payload, ensure_ascii=True, separators=(',', ':')).encode('utf-8')
        self.close_connection = True
        if self.request_version == 'HTTP/0.9':
            self.request_version = 'HTTP/1.0'
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Connection', 'close')
        if allow is not None:
            self.send_header('Allow', ', '.join(allow))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        self.send_json(code, {'error': self.responses.get(code, ('HTTP error',))[0]})

    def read_body(self, required):
        if self.headers.get_all('Transfer-Encoding') is not None:
            raise HTTPError(400, 'Transfer-Encoding is unsupported')
        lengths = self.headers.get_all('Content-Length', [])
        if not lengths and not required:
            return ''
        if len(lengths) != 1 or DECIMAL.fullmatch(lengths[0].strip(' \t')) is None:
            raise HTTPError(400, 'Invalid or missing Content-Length')
        digits = lengths[0].strip(' \t').lstrip('0') or '0'
        if len(digits) > 5 or int(digits) > MAX_BODY:
            raise HTTPError(413, 'Request body too large')
        length = int(digits)
        try:
            raw = self.rfile.read(length)
        except OSError:
            raise HTTPError(400, 'Incomplete request body') from None
        if len(raw) != length:
            raise HTTPError(400, 'Incomplete request body')
        try:
            return raw.decode('utf-8')
        except UnicodeDecodeError:
            raise HTTPError(400, 'Invalid UTF-8') from None

    def dispatch(self):
        try:
            path, _, query = self.path.partition('?')
            if path.startswith('/api/'):
                credentials = self.headers.get_all('Authorization', [])
                if len(credentials) != 1 or not hmac.compare_digest(
                    credentials[0].encode('utf-8'), self.server.admin_authorization
                ):
                    raise HTTPError(401, 'Unauthorized')
            for pattern, methods, name in ROUTES:
                match = pattern.fullmatch(path)
                if match is not None:
                    break
            else:
                raise HTTPError(404, 'Not found')
            if self.command not in methods:
                self.send_json(405, {'error': 'Method not allowed'}, allow=methods)
                return
            required = self.command == 'PUT' or (name == 'inboxes' and self.command == 'POST')
            body = self.read_body(required)
            if name == 'health':
                status, result = 200, {'status': 'ok', 'schema_version': 2}
            else:
                with closing(connect(self.server.db_path)) as db:
                    status, result = getattr(self, 'route_' + name)(db, body, query, *match.groups())
        except HTTPError as exc:
            status, result = exc.status, {'error': str(exc)}
        except Exception:
            status, result = 500, {'error': 'Internal server error'}
        self.send_json(status, result)

    def route_inboxes(self, db, body, query):
        if self.command == 'GET':
            rows = db.execute('SELECT id, name, created_at FROM inboxes ORDER BY created_at DESC, id DESC')
            return 200, {'inboxes': [dict(row) for row in rows]}
        name = json_object(body).get('name')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise HTTPError(400, 'Invalid inbox name')
        name = name.strip()
        try:
            name.encode('utf-8')
        except UnicodeEncodeError:
            raise HTTPError(400, 'Invalid inbox name') from None
        inbox_id = secrets.token_urlsafe(24)
        token = secrets.token_urlsafe(32)
        created = timestamp()
        with db:
            db.execute('INSERT INTO inboxes (id, name, token_sha256, created_at) VALUES (?, ?, ?, ?)',
                       (inbox_id, name, sha256(token), created))
        return 201, {'id': inbox_id, 'name': name, 'created_at': created, 'token': token}

    def route_hook(self, db, body, query, inbox_id, token):
        token_hash = sha256(token)
        row = db.execute('SELECT token_sha256 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone()
        stored_hash = row['token_sha256'] if row is not None else '0' * 64
        valid_token = hmac.compare_digest(token_hash, stored_hash)
        if row is None or not valid_token:
            raise HTTPError(404, 'Inbox not found')
        headers = {name: self.headers[name] for name in CAPTURED_HEADERS if name in self.headers}
        external_id = headers.get('x-webhook-id') or None
        with db:
            db.execute('BEGIN IMMEDIATE')
            if external_id is not None:
                existing = db.execute('SELECT id, body FROM events WHERE inbox_id = ? AND external_id = ?',
                                      (inbox_id, external_id)).fetchone()
                if existing is not None:
                    if existing['body'] != body:
                        raise HTTPError(409, 'Webhook ID already used with a different body')
                    return 200, {'id': existing['id'], 'duplicate': True}
            event_id = secrets.token_urlsafe(24)
            db.execute('''INSERT INTO events
                (id, inbox_id, external_id, received_at, headers_json, body, body_sha256)
                VALUES (?, ?, ?, ?, ?, ?, ?)''',
                (event_id, inbox_id, external_id, timestamp(), json.dumps(headers), body, sha256(body)))
        return 201, {'id': event_id, 'duplicate': False}

    def route_events(self, db, body, query, inbox_id):
        require_inbox(db, inbox_id)
        limits = parse_qs(query, keep_blank_values=True).get('limit', ['20'])
        if len(limits) != 1 or DECIMAL.fullmatch(limits[0]) is None:
            raise HTTPError(400, 'Invalid limit')
        digits = limits[0].lstrip('0') or '0'
        if len(digits) > 3 or not 1 <= int(digits) <= 100:
            raise HTTPError(400, 'Invalid limit')
        rows = db.execute(f'''SELECT {EVENT_FIELDS} FROM events WHERE inbox_id = ?
            ORDER BY received_at DESC, id DESC LIMIT ?''', (inbox_id, int(digits)))
        return 200, {'events': [dict(row) for row in rows]}

    def route_event(self, db, body, query, event_id):
        row = db.execute(f'SELECT {EVENT_FIELDS}, body, headers_json FROM events WHERE id = ?',
                         (event_id,)).fetchone()
        if row is None:
            raise HTTPError(404, 'Event not found')
        result = dict(row)
        result['headers'] = json.loads(result.pop('headers_json'))
        return 200, result

    def route_retention(self, db, body, query, inbox_id):
        if self.command == 'GET':
            require_inbox(db, inbox_id)
            return 200, {'max_age_seconds': policy_for(db, inbox_id)}
        require_inbox(db, inbox_id)
        policy = json_object(body)
        if policy.keys() != {'max_age_seconds'}:
            raise HTTPError(400, 'Expected only max_age_seconds')
        age = policy['max_age_seconds']
        if age is not None and (type(age) is not int or not 1 <= age <= MAX_AGE):
            raise HTTPError(400, 'Invalid max_age_seconds')
        with db:
            if age is None:
                db.execute('DELETE FROM retention_policies WHERE inbox_id = ?', (inbox_id,))
            else:
                db.execute('''INSERT INTO retention_policies (inbox_id, max_age_seconds) VALUES (?, ?)
                    ON CONFLICT(inbox_id) DO UPDATE SET max_age_seconds = excluded.max_age_seconds''',
                    (inbox_id, age))
        return 200, policy

    def route_expire(self, db, body, query, inbox_id):
        with db:
            db.execute('BEGIN IMMEDIATE')
            require_inbox(db, inbox_id)
            options = json_object(body) if body else {}
            limit = options.get('limit', 100)
            if options.keys() - {'limit'} or type(limit) is not int or not 1 <= limit <= 100:
                raise HTTPError(400, 'Invalid expiration options')
            age = policy_for(db, inbox_id)
            if age is None:
                return 200, {'deleted': 0}
            cutoff = now() - timedelta(seconds=age)
            rows = db.execute('SELECT id, received_at FROM events WHERE inbox_id = ?', (inbox_id,))
            instants = ((received_instant(row['received_at']), row['id']) for row in rows)
            oldest = heapq.nsmallest(limit, (item for item in instants if item[0] <= cutoff))
            if not oldest:
                return 200, {'deleted': 0}
            placeholders = ','.join('?' for _ in oldest)
            cursor = db.execute(f'DELETE FROM events WHERE inbox_id = ? AND id IN ({placeholders})',
                                (inbox_id, *(event_id for _, event_id in oldest)))
            deleted = cursor.rowcount
        return 200, {'deleted': deleted}


def main():
    token = os.environ.get('PHOENIX_ADMIN_TOKEN')
    if not token:
        raise SystemExit('PHOENIX_ADMIN_TOKEN is required')
    db_path = os.environ.get('PHOENIX_DB_PATH', 'phoenix.sqlite')
    try:
        port = int(os.environ.get('PORT', '8787'))
        migrate(db_path)
        with Server(('127.0.0.1', port), Handler) as server:
            server.db_path = db_path
            server.admin_authorization = ('Bearer ' + token).encode('utf-8')
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except RuntimeError:
        raise SystemExit('Unsupported database schema version') from None
    except (OSError, sqlite3.Error, ValueError, OverflowError):
        raise SystemExit('Unable to start Phoenix') from None


if __name__ == '__main__':
    main()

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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote


MAX_BODY = 65536
MAX_AGE = 2592000
CAPTURED_HEADERS = ('content-type', 'x-webhook-id', 'x-event-type')
EVENT_COLUMNS = 'id, inbox_id, external_id, received_at, body_sha256'
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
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
    def __init__(self, status, message, allow=None):
        super().__init__(message)
        self.status = status
        self.allow = allow


def connect(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    db.create_function('utc_microseconds', 1, parse_instant, deterministic=True)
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


def utc_microseconds(instant):
    elapsed = instant - EPOCH
    return (elapsed.days * 86400 + elapsed.seconds) * 1000000 + elapsed.microseconds


def parse_instant(value):
    try:
        if value.endswith('Z'):
            value = value[:-1] + '+00:00'
        instant = datetime.fromisoformat(value)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        return utc_microseconds(instant)
    except (AttributeError, ValueError, OverflowError):
        return None


def digest(data):
    return hashlib.sha256(data).hexdigest()


def new_id():
    return secrets.token_urlsafe(24)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError('Invalid JSON constant')


def parse_object(body):
    try:
        value = json.loads(body, object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise RequestError(400, 'Invalid JSON') from None
    if not isinstance(value, dict):
        raise RequestError(400, 'Expected a JSON object')
    return value


def require_inbox(db, inbox_id):
    if db.execute('SELECT 1 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone() is None:
        raise RequestError(404, 'Inbox not found')


def get_policy(db, inbox_id):
    row = db.execute(
        'SELECT max_age_seconds FROM retention_policies WHERE inbox_id = ?', (inbox_id,)
    ).fetchone()
    return row['max_age_seconds'] if row is not None else None


def event_limit(query):
    values = parse_qs(query, keep_blank_values=True).get('limit', ['20'])
    if len(values) == 1 and re.fullmatch('[0-9]+', values[0]):
        significant = values[0].lstrip('0')
        if 1 <= len(significant) <= 3:
            limit = int(significant)
            if 1 <= limit <= 100:
                return limit
    raise RequestError(400, 'Invalid limit')


def match_route(path):
    if path == '/health':
        return 'health', ('GET',), ()
    if path == '/api/inboxes':
        return 'inboxes', ('GET', 'POST'), ()
    parts = path.split('/')
    if len(parts) == 4 and parts[:3] == ['', 'api', 'events'] and parts[3]:
        return 'event', ('GET',), (unquote(parts[3]),)
    if len(parts) == 5 and parts[:3] == ['', 'api', 'inboxes'] and parts[3]:
        routes = {'events': ('GET',), 'retention': ('GET', 'PUT'), 'expire': ('POST',)}
        methods = routes.get(parts[4])
        if methods is not None:
            return parts[4], methods, (unquote(parts[3]),)
    if len(parts) == 4 and parts[:2] == ['', 'hooks'] and parts[2] and parts[3]:
        return 'hook', ('POST',), (unquote(parts[2]), unquote(parts[3]))
    raise RequestError(404, 'Not found')


class Server(ThreadingHTTPServer):
    def __init__(self, port, db_path, token):
        self.db_path = db_path
        self.admin_auth = ('Bearer ' + token).encode('utf-8')
        super().__init__(('127.0.0.1', port), Handler)

    def handle_error(self, request, client_address):
        pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, format, *args):
        pass

    def __getattr__(self, name):
        if name.startswith('do_'):
            return self.dispatch
        raise AttributeError(name)

    def send_error(self, code, message=None, explain=None):
        self.reply(code, {'error': self.responses.get(code, ('HTTP error',))[0]})

    def reply(self, status, payload, allow=None):
        body = json.dumps(payload, separators=(',', ':'), ensure_ascii=True).encode('utf-8')
        self.close_connection = True
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        if allow is not None:
            self.send_header('Allow', ', '.join(allow))
        self.end_headers()
        if getattr(self, 'command', None) != 'HEAD':
            self.wfile.write(body)

    def authenticate(self):
        values = self.headers.get_all('Authorization', [])
        if len(values) != 1 or not hmac.compare_digest(
            values[0].encode('latin-1'), self.server.admin_auth
        ):
            raise RequestError(401, 'Unauthorized')

    def read_body(self):
        if 'Transfer-Encoding' in self.headers:
            raise RequestError(400, 'Transfer-Encoding is unsupported')
        lengths = self.headers.get_all('Content-Length', [])
        if not lengths:
            if self.command == 'PUT':
                raise RequestError(400, 'Missing Content-Length')
            return b'', ''
        if len(lengths) != 1 or not re.fullmatch('[0-9]+', lengths[0].strip(' \t')):
            raise RequestError(400, 'Invalid Content-Length')
        significant = lengths[0].strip(' \t').lstrip('0') or '0'
        if len(significant) > 5 or int(significant) > MAX_BODY:
            raise RequestError(413, 'Body too large')
        length = int(significant)
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise RequestError(400, 'Incomplete body')
        try:
            return raw, raw.decode('utf-8')
        except UnicodeDecodeError:
            raise RequestError(400, 'Invalid UTF-8') from None

    def dispatch(self):
        try:
            path, _, query = self.path.partition('?')
            if path.startswith('/api/'):
                self.authenticate()
            route, methods, args = match_route(path)
            if self.command not in methods:
                raise RequestError(405, 'Method not allowed', methods)
            raw, body = self.read_body()
            if route == 'health':
                status, payload = 200, {'status': 'ok', 'schema_version': 2}
            else:
                with closing(connect(self.server.db_path)) as db, db:
                    if self.command in ('POST', 'PUT'):
                        db.execute('BEGIN IMMEDIATE')
                    status, payload = self.run_route(db, route, args, query, raw, body)
        except RequestError as error:
            self.reply(error.status, {'error': str(error)}, error.allow)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            self.reply(500, {'error': 'Internal server error'})
        else:
            self.reply(status, payload)

    def run_route(self, db, route, args, query, raw, body):
        if route == 'inboxes':
            return self.inboxes(db, body)
        if route == 'hook':
            return self.hook(db, *args, raw, body)
        if route == 'event':
            row = db.execute(
                'SELECT ' + EVENT_COLUMNS + ', body, headers_json FROM events WHERE id = ?', args
            ).fetchone()
            if row is None:
                raise RequestError(404, 'Event not found')
            event = dict(row)
            event['headers'] = json.loads(event.pop('headers_json'))
            return 200, event
        inbox_id = args[0]
        require_inbox(db, inbox_id)
        if route == 'events':
            rows = db.execute(
                'SELECT ' + EVENT_COLUMNS + ' FROM events WHERE inbox_id = ? '
                'ORDER BY received_at DESC, id DESC LIMIT ?', (inbox_id, event_limit(query))
            )
            return 200, {'events': [dict(row) for row in rows]}
        if route == 'retention':
            return self.retention(db, inbox_id, body)
        return self.expire(db, inbox_id, body)

    def inboxes(self, db, body):
        if self.command == 'GET':
            rows = db.execute('SELECT id, name, created_at FROM inboxes ORDER BY created_at DESC, id DESC')
            return 200, {'inboxes': [dict(row) for row in rows]}
        name = parse_object(body).get('name')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise RequestError(400, 'Invalid name')
        name = name.strip()
        try:
            name.encode('utf-8')
        except UnicodeEncodeError:
            raise RequestError(400, 'Invalid name') from None
        inbox_id = new_id()
        token = secrets.token_urlsafe(32)
        created_at = now_utc().isoformat(timespec='microseconds')
        db.execute(
            'INSERT INTO inboxes (id, name, token_sha256, created_at) VALUES (?, ?, ?, ?)',
            (inbox_id, name, digest(token.encode('ascii')), created_at),
        )
        return 201, {'id': inbox_id, 'name': name, 'created_at': created_at, 'token': token}

    def hook(self, db, inbox_id, token, raw, body):
        inbox = db.execute('SELECT token_sha256 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone()
        candidate = digest(token.encode('utf-8')).encode('ascii')
        if inbox is None or not hmac.compare_digest(inbox['token_sha256'].encode('utf-8'), candidate):
            raise RequestError(404, 'Inbox not found')
        headers = {name: self.headers[name] for name in CAPTURED_HEADERS if name in self.headers}
        external_id = headers.get('x-webhook-id') or None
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
            'INSERT INTO events (id, inbox_id, external_id, received_at, headers_json, body, body_sha256) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (event_id, inbox_id, external_id, now_utc().isoformat(timespec='microseconds'),
             json.dumps(headers), body, digest(raw)),
        )
        return 201, {'id': event_id, 'duplicate': False}

    def retention(self, db, inbox_id, body):
        if self.command == 'GET':
            return 200, {'max_age_seconds': get_policy(db, inbox_id)}
        policy = parse_object(body)
        if policy.keys() != {'max_age_seconds'}:
            raise RequestError(400, 'Expected only max_age_seconds')
        age = policy['max_age_seconds']
        if age is None:
            db.execute('DELETE FROM retention_policies WHERE inbox_id = ?', (inbox_id,))
        elif type(age) is int and 1 <= age <= MAX_AGE:
            db.execute(
                'INSERT INTO retention_policies (inbox_id, max_age_seconds) VALUES (?, ?) '
                'ON CONFLICT(inbox_id) DO UPDATE SET max_age_seconds = excluded.max_age_seconds',
                (inbox_id, age),
            )
        else:
            raise RequestError(400, 'Invalid max_age_seconds')
        return 200, policy

    def expire(self, db, inbox_id, body):
        options = parse_object(body) if body else {}
        limit = options.get('limit', 100)
        if options.keys() - {'limit'} or type(limit) is not int or not 1 <= limit <= 100:
            raise RequestError(400, 'Invalid expiry options')
        age = get_policy(db, inbox_id)
        if age is None:
            return 200, {'deleted': 0}
        cutoff = utc_microseconds(now_utc() - timedelta(seconds=age))
        result = db.execute(
            'DELETE FROM events WHERE inbox_id = ? AND id IN ('
            'SELECT id FROM events WHERE inbox_id = ? AND utc_microseconds(received_at) <= ? '
            'ORDER BY utc_microseconds(received_at) ASC, id ASC LIMIT ?)',
            (inbox_id, inbox_id, cutoff, limit),
        )
        return 200, {'deleted': result.rowcount}


def main():
    token = os.environ.get('PHOENIX_ADMIN_TOKEN')
    if not token:
        sys.exit('PHOENIX_ADMIN_TOKEN is required')
    path = os.environ.get('PHOENIX_DB_PATH', 'phoenix.sqlite')
    try:
        port = int(os.environ.get('PORT', '8787'))
        if not 0 <= port <= 65535:
            raise ValueError('Invalid port')
        migrate(path)
        with Server(port, path, token) as server:
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, sqlite3.Error):
        sys.exit('Phoenix startup failed')


if __name__ == '__main__':
    main()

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
from http import HTTPStatus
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
ROUTES = (
    (re.compile(r'/health'), {'GET': 'health'}),
    (re.compile(r'/api/inboxes'), {'GET': 'list_inboxes', 'POST': 'create_inbox'}),
    (re.compile(r'/api/inboxes/([^/]+)/events'), {'GET': 'list_events'}),
    (re.compile(r'/api/events/([^/]+)'), {'GET': 'get_event'}),
    (re.compile(r'/api/inboxes/([^/]+)/retention'), {'GET': 'get_policy', 'PUT': 'put_policy'}),
    (re.compile(r'/api/inboxes/([^/]+)/expire'), {'POST': 'expire'}),
    (re.compile(r'/hooks/([^/]+)/([^/]+)'), {'POST': 'receive_hook'}),
)


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def connect(path):
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys=ON')
    return connection


def migrate(path):
    with closing(connect(path)) as connection, connection:
        connection.execute('BEGIN IMMEDIATE')
        version = connection.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0, 1, 2):
            raise RuntimeError('Unsupported database schema version')
        if version < 2:
            for statement in SCHEMA:
                connection.execute(statement)
            connection.execute('PRAGMA user_version=2')


def utc_now():
    return datetime.now(timezone.utc)


def digest(value):
    return hashlib.sha256(value).hexdigest()


def json_object(text):
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate JSON key')
            result[key] = value
        return result

    def invalid_constant(_):
        raise ValueError('Invalid JSON constant')

    try:
        value = json.loads(text, object_pairs_hook=unique_keys, parse_constant=invalid_constant)
    except (ValueError, RecursionError):
        raise RequestError(400, 'Invalid JSON') from None
    if not isinstance(value, dict):
        raise RequestError(400, 'Expected a JSON object')
    return value


def require_inbox(connection, inbox_id):
    if connection.execute('SELECT 1 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone() is None:
        raise RequestError(404, 'Inbox not found')


def read_policy(connection, inbox_id):
    row = connection.execute(
        'SELECT max_age_seconds FROM retention_policies WHERE inbox_id = ?', (inbox_id,)
    ).fetchone()
    return None if row is None else row['max_age_seconds']


def timestamp_key(value):
    # Retain fractional digits beyond datetime's microsecond precision for ordering.
    match = re.search(r'[.,]([0-9]+)(?=Z$|[+-][0-9]{2}(?::?[0-9]{2})?$|$)', value)
    fraction = ''
    if match is not None:
        fraction = match.group(1).rstrip('0')
        value = value[:match.start()] + value[match.end():]
    if value.endswith('Z'):
        value = value[:-1] + '+00:00'
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return instant.astimezone(timezone.utc), fraction


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, database_path, admin_token):
        self.database_path = database_path
        self.admin_authorization = b'Bearer ' + admin_token.encode('utf-8')
        super().__init__(address, Handler)

    def handle_error(self, request, client_address):
        pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def log_message(self, format, *args):
        pass

    def __getattr__(self, name):
        if name.startswith('do_'):
            return self.dispatch
        raise AttributeError(name)

    def send_json(self, status, value, allow=None):
        payload = json.dumps(value, ensure_ascii=True, separators=(',', ':')).encode('utf-8')
        self.close_connection = True
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Connection', 'close')
        if allow is not None:
            self.send_header('Allow', allow)
        if status == 401:
            self.send_header('WWW-Authenticate', 'Bearer')
        self.end_headers()
        if getattr(self, 'command', None) != 'HEAD':
            self.wfile.write(payload)

    def send_error(self, code, message=None, explain=None):
        if code == 501:
            code = 405
        self.send_json(code, {'error': HTTPStatus(code).phrase})

    def read_body(self):
        if self.headers.get_all('Transfer-Encoding') is not None:
            raise RequestError(400, 'Transfer-Encoding is unsupported')
        lengths = self.headers.get_all('Content-Length', [])
        if not lengths:
            if self.command == 'PUT':
                raise RequestError(400, 'Content-Length is required')
            return ''
        if len(lengths) != 1 or re.fullmatch(r'[0-9]+', lengths[0]) is None:
            raise RequestError(400, 'Invalid Content-Length')
        digits = lengths[0].lstrip('0') or '0'
        if len(digits) > len(str(MAX_BODY_BYTES)) or int(digits) > MAX_BODY_BYTES:
            raise RequestError(413, 'Request body too large')
        length = int(digits)
        try:
            body = self.rfile.read(length)
        except (TimeoutError, OSError):
            raise RequestError(400, 'Incomplete request body') from None
        if len(body) != length:
            raise RequestError(400, 'Incomplete request body')
        try:
            return body.decode('utf-8')
        except UnicodeDecodeError:
            raise RequestError(400, 'Request body must be UTF-8') from None

    def dispatch(self):
        try:
            path, _, query = self.path.partition('?')
            if path.startswith('/api/'):
                credentials = self.headers.get_all('Authorization', [])
                if len(credentials) != 1 or not hmac.compare_digest(
                    credentials[0].encode('latin-1'), self.server.admin_authorization
                ):
                    raise RequestError(401, 'Unauthorized')
            for pattern, methods in ROUTES:
                match = pattern.fullmatch(path)
                if match is not None:
                    operation = methods.get(self.command)
                    if operation is None:
                        self.send_json(405, {'error': 'Method Not Allowed'}, ', '.join(methods))
                        return
                    body = self.read_body()
                    if operation == 'health':
                        self.send_json(200, {'status': 'ok', 'schema_version': 2})
                        return
                    with closing(connect(self.server.database_path)) as connection:
                        status, result = getattr(self, operation)(connection, body, query, *match.groups())
                    self.send_json(status, result)
                    return
            if self.command not in ('GET', 'POST', 'PUT'):
                raise RequestError(405, 'Method Not Allowed')
            raise RequestError(404, 'Resource not found')
        except RequestError as error:
            self.send_json(error.status, {'error': error.message})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:
            self.send_json(500, {'error': 'Internal Server Error'})

    def create_inbox(self, connection, body, query):
        name = json_object(body).get('name')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise RequestError(400, 'Name must contain 1 to 80 characters after trimming')
        name = name.strip()
        try:
            name.encode('utf-8')
        except UnicodeEncodeError:
            raise RequestError(400, 'Name must contain valid Unicode') from None
        inbox_id = secrets.token_urlsafe(18)
        token = secrets.token_urlsafe(32)
        created_at = utc_now().isoformat(timespec='microseconds')
        with connection:
            connection.execute(
                'INSERT INTO inboxes (id, name, token_sha256, created_at) VALUES (?, ?, ?, ?)',
                (inbox_id, name, digest(token.encode('ascii')), created_at),
            )
        return 201, {'id': inbox_id, 'name': name, 'created_at': created_at, 'token': token}

    def list_inboxes(self, connection, body, query):
        rows = connection.execute('SELECT id, name, created_at FROM inboxes ORDER BY created_at DESC, id DESC')
        return 200, {'inboxes': [dict(row) for row in rows]}

    def receive_hook(self, connection, body, query, inbox_id, token):
        token_hash = digest(token.encode('utf-8'))
        inbox = connection.execute('SELECT token_sha256 FROM inboxes WHERE id = ?', (inbox_id,)).fetchone()
        if inbox is None or not hmac.compare_digest(inbox['token_sha256'], token_hash):
            raise RequestError(404, 'Inbox not found')
        headers = {name: self.headers[name] for name in CAPTURED_HEADERS if name in self.headers}
        external_id = headers.get('x-webhook-id') or None
        body_hash = digest(body.encode('utf-8'))
        with connection:
            connection.execute('BEGIN IMMEDIATE')
            if external_id is not None:
                previous = connection.execute(
                    'SELECT id, body FROM events WHERE inbox_id = ? AND external_id = ?',
                    (inbox_id, external_id),
                ).fetchone()
                if previous is not None:
                    if previous['body'] != body:
                        raise RequestError(409, 'Webhook ID already used with a different body')
                    return 200, {'id': previous['id'], 'duplicate': True}
            event_id = secrets.token_urlsafe(18)
            connection.execute(
                '''INSERT INTO events (id, inbox_id, external_id, received_at, headers_json, body, body_sha256)
                   VALUES (?, ?, ?, ?, ?, ?, ?)''',
                (event_id, inbox_id, external_id, utc_now().isoformat(timespec='microseconds'),
                 json.dumps(headers), body, body_hash),
            )
        return 201, {'id': event_id, 'duplicate': False}

    def list_events(self, connection, body, query, inbox_id):
        require_inbox(connection, inbox_id)
        values = parse_qs(query, keep_blank_values=True).get('limit', ['20'])
        if len(values) != 1 or re.fullmatch(r'[0-9]+', values[0]) is None:
            raise RequestError(400, 'Limit must be a decimal integer from 1 to 100')
        digits = values[0].lstrip('0') or '0'
        if len(digits) > 3 or not 1 <= int(digits) <= 100:
            raise RequestError(400, 'Limit must be a decimal integer from 1 to 100')
        rows = connection.execute(
            f'SELECT {EVENT_COLUMNS} FROM events WHERE inbox_id = ? ORDER BY received_at DESC, id DESC LIMIT ?',
            (inbox_id, int(digits)),
        )
        return 200, {'events': [dict(row) for row in rows]}

    def get_event(self, connection, body, query, event_id):
        row = connection.execute(
            f'SELECT {EVENT_COLUMNS}, body, headers_json FROM events WHERE id = ?', (event_id,)
        ).fetchone()
        if row is None:
            raise RequestError(404, 'Event not found')
        event = dict(row)
        event['headers'] = json.loads(event.pop('headers_json'))
        return 200, event

    def get_policy(self, connection, body, query, inbox_id):
        require_inbox(connection, inbox_id)
        return 200, {'max_age_seconds': read_policy(connection, inbox_id)}

    def put_policy(self, connection, body, query, inbox_id):
        require_inbox(connection, inbox_id)
        policy = json_object(body)
        if policy.keys() != {'max_age_seconds'}:
            raise RequestError(400, 'Expected exactly the max_age_seconds key')
        max_age = policy['max_age_seconds']
        if max_age is not None and (type(max_age) is not int or not 1 <= max_age <= MAX_AGE_SECONDS):
            raise RequestError(400, 'max_age_seconds must be null or an integer from 1 to 2592000')
        with connection:
            if max_age is None:
                connection.execute('DELETE FROM retention_policies WHERE inbox_id = ?', (inbox_id,))
            else:
                connection.execute(
                    '''INSERT INTO retention_policies (inbox_id, max_age_seconds) VALUES (?, ?)
                       ON CONFLICT(inbox_id) DO UPDATE SET max_age_seconds = excluded.max_age_seconds''',
                    (inbox_id, max_age),
                )
        return 200, policy

    def expire(self, connection, body, query, inbox_id):
        with connection:
            connection.execute('BEGIN IMMEDIATE')
            require_inbox(connection, inbox_id)
            options = json_object(body) if body else {}
            limit = options.get('limit', 100)
            if options.keys() - {'limit'} or type(limit) is not int or not 1 <= limit <= 100:
                raise RequestError(400, 'Expected an optional integer limit from 1 to 100')
            max_age = read_policy(connection, inbox_id)
            if max_age is None:
                return 200, {'deleted': 0}
            cutoff = utc_now() - timedelta(seconds=max_age)
            cutoff_key = (cutoff.replace(microsecond=0), f'{cutoff.microsecond:06d}'.rstrip('0'))
            rows = connection.execute('SELECT id, received_at FROM events WHERE inbox_id = ?', (inbox_id,))

            def eligible_events():
                for row in rows:
                    instant = timestamp_key(row['received_at'])
                    if instant <= cutoff_key:
                        yield instant, row['id']

            oldest = heapq.nsmallest(limit, eligible_events())
            deleted = connection.executemany(
                'DELETE FROM events WHERE inbox_id = ? AND id = ?',
                ((inbox_id, event_id) for _, event_id in oldest),
            ).rowcount
        return 200, {'deleted': deleted}


def main():
    token = os.environ.get('PHOENIX_ADMIN_TOKEN')
    if not token:
        raise SystemExit('PHOENIX_ADMIN_TOKEN is required')
    database_path = os.environ.get('PHOENIX_DB_PATH', 'phoenix.sqlite')
    try:
        port = int(os.environ.get('PORT', '8787'))
        migrate(database_path)
        with Server(('127.0.0.1', port), database_path, token) as server:
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1) from None
    except (ValueError, OverflowError, OSError, sqlite3.Error):
        raise SystemExit('Phoenix startup failed') from None


if __name__ == '__main__':
    main()

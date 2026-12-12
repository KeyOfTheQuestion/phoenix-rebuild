import os
import json
import sqlite3
import hashlib
import secrets
import hmac
import re
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, unquote, parse_qs

DB_PATH = os.environ.get('PHOENIX_DB_PATH', 'phoenix.sqlite')
ADMIN_TOKEN = os.environ.get('PHOENIX_ADMIN_TOKEN')
MAX_BODY = 65536


def connect():
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA busy_timeout=30000')
    return db


def initialize():
    db = connect()
    try:
        db.execute('BEGIN IMMEDIATE')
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
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def now_text():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def summary(row):
    return {key: row[key] for key in (
        'id', 'inbox_id', 'external_id', 'received_at', 'body_sha256'
    )}


def parse_instant(value):
    if value.endswith('Z'):
        value = value[:-1] + '+00:00'
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return instant.astimezone(timezone.utc)


def strict_json(text):
    def bad_constant(value):
        raise ValueError('Invalid JSON constant')

    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate JSON key')
            result[key] = value
        return result

    return json.loads(text, parse_constant=bad_constant, object_pairs_hook=object_pairs)


class RequestError(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, format, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        if code == 501:
            code = 405
        self.reply(code, {'error': 'Method not allowed' if code == 405 else 'Invalid request'})

    def reply(self, status, payload):
        data = json.dumps(payload, ensure_ascii=True, separators=(',', ':')).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        if self.close_connection:
            self.send_header('Connection', 'close')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def handle_expect_100(self):
        try:
            self.body_length()
        except RequestError as exc:
            self.close_connection = True
            self.reply(exc.status, {'error': exc.message})
            return False
        self.send_response_only(100)
        self.end_headers()
        return True

    def body_length(self):
        if self.headers.get_all('Transfer-Encoding'):
            raise RequestError(400, 'Transfer-Encoding is not supported')
        lengths = self.headers.get_all('Content-Length', [])
        if not lengths:
            return 0
        if len(lengths) != 1 or re.fullmatch(r'[0-9]+', lengths[0].strip()) is None:
            raise RequestError(400, 'Invalid Content-Length')
        value = lengths[0].strip()
        if len(value.lstrip('0')) > 5:
            raise RequestError(413, 'Body too large')
        length = int(value)
        if length > MAX_BODY:
            raise RequestError(413, 'Body too large')
        return length

    def read_body(self):
        length = self.body_length()
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise RequestError(400, 'Incomplete body')
        try:
            return raw, raw.decode('utf-8')
        except UnicodeDecodeError:
            raise RequestError(400, 'Invalid UTF-8')

    def json_body(self, text):
        try:
            return strict_json(text)
        except (ValueError, TypeError, RecursionError):
            raise RequestError(400, 'Invalid JSON')

    def require_method(self, expected):
        if self.command != expected:
            raise RequestError(405, 'Method not allowed')

    def require_inbox(self, db, inbox_id):
        row = db.execute('SELECT id FROM inboxes WHERE id=?', (inbox_id,)).fetchone()
        if row is None:
            raise RequestError(404, 'Not found')

    def dispatch(self):
        db = None
        try:
            raw, text = self.read_body()
            target = urlsplit(self.path)
            path = target.path
            if path.startswith('/api/') or path == '/api':
                auth = self.headers.get_all('Authorization', [])
                expected = ('Bearer ' + ADMIN_TOKEN).encode('utf-8')
                if len(auth) != 1 or not hmac.compare_digest(auth[0].encode('utf-8'), expected):
                    raise RequestError(401, 'Unauthorized')
            parts = [unquote(part) for part in path.split('/')]
            if path == '/health':
                self.require_method('GET')
                self.reply(200, {'status': 'ok', 'schema_version': 2})
                return
            db = connect()
            if path == '/api/inboxes':
                if self.command == 'GET':
                    rows = db.execute('SELECT id,name,created_at FROM inboxes ORDER BY created_at DESC,id DESC').fetchall()
                    self.reply(200, {'inboxes': [dict(row) for row in rows]})
                    return
                self.require_method('POST')
                data = self.json_body(text)
                if not isinstance(data, dict) or not isinstance(data.get('name'), str):
                    raise RequestError(400, 'Invalid name')
                name = data['name'].strip()
                if not 1 <= len(name) <= 80:
                    raise RequestError(400, 'Invalid name')
                token = secrets.token_urlsafe(32)
                result = {'id': secrets.token_hex(16), 'name': name, 'created_at': now_text(), 'token': token}
                db.execute('INSERT INTO inboxes (id,name,token_sha256,created_at) VALUES (?,?,?,?)',
                           (result['id'], name, digest(token.encode('utf-8')), result['created_at']))
                db.commit()
                self.reply(201, result)
                return
            if len(parts) == 4 and parts[1] == 'hooks' and parts[2] and parts[3]:
                self.require_method('POST')
                inbox_id, token = parts[2], parts[3]
                row = db.execute('SELECT token_sha256 FROM inboxes WHERE id=?', (inbox_id,)).fetchone()
                if row is None or not hmac.compare_digest(row['token_sha256'], digest(token.encode('utf-8'))):
                    raise RequestError(404, 'Not found')
                headers = {}
                for key in ('content-type', 'x-webhook-id', 'x-event-type'):
                    value = self.headers.get(key)
                    if value is not None:
                        headers[key] = value
                external_id = headers.get('x-webhook-id') or None
                body_hash = digest(raw)
                db.execute('BEGIN IMMEDIATE')
                if external_id is not None:
                    previous = db.execute('SELECT id,body FROM events WHERE inbox_id=? AND external_id=?', (inbox_id, external_id)).fetchone()
                    if previous is not None:
                        if previous['body'] != text:
                            raise RequestError(409, 'Idempotency key conflicts with existing body')
                        db.commit()
                        self.reply(200, {'id': previous['id'], 'duplicate': True})
                        return
                event_id = secrets.token_hex(16)
                db.execute('''INSERT INTO events
                    (id,inbox_id,external_id,received_at,headers_json,body,body_sha256)
                    VALUES (?,?,?,?,?,?,?)''',
                           (event_id, inbox_id, external_id, now_text(), json.dumps(headers), text, body_hash))
                db.commit()
                self.reply(201, {'id': event_id, 'duplicate': False})
                return
            if len(parts) == 5 and parts[1:3] == ['api', 'inboxes'] and parts[3]:
                inbox_id, action = parts[3], parts[4]
                if action == 'events':
                    self.require_method('GET')
                    query = parse_qs(target.query, keep_blank_values=True)
                    values = query.get('limit', ['20'])
                    if len(values) != 1 or re.fullmatch(r'[0-9]+', values[0]) is None:
                        raise RequestError(400, 'Invalid limit')
                    if len(values[0].lstrip('0')) > 3:
                        raise RequestError(400, 'Invalid limit')
                    limit = int(values[0])
                    if not 1 <= limit <= 100:
                        raise RequestError(400, 'Invalid limit')
                    self.require_inbox(db, inbox_id)
                    rows = db.execute('SELECT id,inbox_id,external_id,received_at,body_sha256 FROM events WHERE inbox_id=? ORDER BY received_at DESC,id DESC LIMIT ?', (inbox_id, limit)).fetchall()
                    self.reply(200, {'events': [summary(row) for row in rows]})
                    return
                if action == 'retention':
                    if self.command not in ('GET', 'PUT'):
                        raise RequestError(405, 'Method not allowed')
                    if self.command == 'GET':
                        self.require_inbox(db, inbox_id)
                        row = db.execute('SELECT max_age_seconds FROM retention_policies WHERE inbox_id=?', (inbox_id,)).fetchone()
                        self.reply(200, {'max_age_seconds': row[0] if row is not None else None})
                        return
                    data = self.json_body(text)
                    if not isinstance(data, dict) or set(data) != {'max_age_seconds'}:
                        raise RequestError(400, 'Invalid retention policy')
                    age = data['max_age_seconds']
                    if age is not None and (type(age) is not int or not 1 <= age <= 2592000):
                        raise RequestError(400, 'Invalid retention policy')
                    db.execute('BEGIN IMMEDIATE')
                    self.require_inbox(db, inbox_id)
                    if age is None:
                        db.execute('DELETE FROM retention_policies WHERE inbox_id=?', (inbox_id,))
                    else:
                        db.execute('INSERT INTO retention_policies (inbox_id,max_age_seconds) VALUES (?,?) ON CONFLICT(inbox_id) DO UPDATE SET max_age_seconds=excluded.max_age_seconds', (inbox_id, age))
                    db.commit()
                    self.reply(200, {'max_age_seconds': age})
                    return
                if action == 'expire':
                    self.require_method('POST')
                    data = {} if text == '' else self.json_body(text)
                    if not isinstance(data, dict) or not set(data).issubset({'limit'}):
                        raise RequestError(400, 'Invalid expiration request')
                    limit = data.get('limit', 100)
                    if type(limit) is not int or not 1 <= limit <= 100:
                        raise RequestError(400, 'Invalid limit')
                    db.execute('BEGIN IMMEDIATE')
                    self.require_inbox(db, inbox_id)
                    policy = db.execute('SELECT max_age_seconds FROM retention_policies WHERE inbox_id=?', (inbox_id,)).fetchone()
                    captured_now = datetime.now(timezone.utc)
                    deleted = 0
                    if policy is not None:
                        cutoff = captured_now - timedelta(seconds=policy[0])
                        eligible = []
                        for row in db.execute('SELECT id,received_at FROM events WHERE inbox_id=?', (inbox_id,)):
                            instant = parse_instant(row['received_at'])
                            if instant <= cutoff:
                                eligible.append((instant, row['id']))
                        eligible.sort()
                        for instant, event_id in eligible[:limit]:
                            cursor = db.execute('DELETE FROM events WHERE id=? AND inbox_id=?', (event_id, inbox_id))
                            deleted += cursor.rowcount
                    db.commit()
                    self.reply(200, {'deleted': deleted})
                    return
            if len(parts) == 4 and parts[1:3] == ['api', 'events'] and parts[3]:
                self.require_method('GET')
                row = db.execute('SELECT id,inbox_id,external_id,received_at,body_sha256,body,headers_json FROM events WHERE id=?', (parts[3],)).fetchone()
                if row is None:
                    raise RequestError(404, 'Not found')
                result = summary(row)
                result['body'] = row['body']
                result['headers'] = json.loads(row['headers_json'])
                self.reply(200, result)
                return
            if self.command not in ('GET', 'POST', 'PUT'):
                raise RequestError(405, 'Method not allowed')
            raise RequestError(404, 'Not found')
        except RequestError as exc:
            if db is not None:
                db.rollback()
            self.close_connection = True
            self.reply(exc.status, {'error': exc.message})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            if db is not None:
                db.rollback()
            self.close_connection = True
            self.reply(500, {'error': 'Internal server error'})
        finally:
            if db is not None:
                db.close()

    do_GET = dispatch
    do_POST = dispatch
    do_PUT = dispatch
    do_DELETE = dispatch
    do_PATCH = dispatch
    do_OPTIONS = dispatch
    do_HEAD = dispatch
    do_TRACE = dispatch
    do_CONNECT = dispatch


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


def main():
    if not ADMIN_TOKEN:
        raise SystemExit('PHOENIX_ADMIN_TOKEN is required')
    try:
        initialize()
    except Exception:
        raise SystemExit('Database initialization failed')
    server = Server(('127.0.0.1', int(os.environ.get('PORT', '8787'))), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()

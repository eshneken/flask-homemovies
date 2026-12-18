"""Disposable SQLite authentication tokens with enforced expiry and bounded storage."""
import hashlib
import json
import secrets
import sqlite3
import time
from pathlib import Path
from contextlib import contextmanager


class TokenStore:
    def __init__(self, path, clock=time.time, max_bytes=32 * 1024 * 1024):
        """Create an owner-only token database with an expiry index and a size cap."""
        self.path = str(path)
        self.clock = clock
        self.max_bytes = max_bytes
        Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA auto_vacuum=INCREMENTAL')
            size = db.execute('PRAGMA page_size').fetchone()[0]
            db.execute(f'PRAGMA max_page_count={max(16, max_bytes // size)}')
            db.execute('CREATE TABLE IF NOT EXISTS tokens (id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL, expires REAL NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS token_expiry ON tokens(expires)')
            db.execute('CREATE TABLE IF NOT EXISTS auth_budget (bucket TEXT PRIMARY KEY, used INTEGER NOT NULL, resets REAL NOT NULL)')
        Path(path).chmod(0o600)
        self.cleanup()

    @contextmanager
    def connect(self):
        """Yield a transactional SQLite connection and always close it.

        Reapply the page cap on every connection; SQLite does not persist this
        setting. Commit on success and roll back if the caller raises.
        """
        db = sqlite3.connect(self.path, timeout=2)
        try:
            db.execute('PRAGMA journal_mode=DELETE')
            size = db.execute('PRAGMA page_size').fetchone()[0]
            db.execute(f'PRAGMA max_page_count={max(16, self.max_bytes // size)}')
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def digest(token):
        """Hash a bearer token so a database read does not reveal usable credentials."""
        return hashlib.sha256(token.encode()).hexdigest()

    def issue(self, kind, payload, ttl):
        """Persist a random token hash and JSON payload with an absolute expiry deadline."""
        token = secrets.token_urlsafe(32)
        expiry = self.clock() + ttl
        with self.connect() as db:
            db.execute('INSERT INTO tokens VALUES (?, ?, ?, ?)',
                       (self.digest(token), kind, json.dumps(payload), expiry))
        return token

    def allow_attempt(self, bucket, limit, seconds=60):
        """Bound expensive public auth work across workers with two fixed buckets.

        This single-account app uses a global budget, avoiding spoofable proxy
        headers and permanently locked accounts. It resets after one minute.
        """
        if bucket not in ('login-page', 'password-check'):
            raise ValueError('Unknown authentication budget')
        now = self.clock()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT used, resets FROM auth_budget WHERE bucket=?', (bucket,)).fetchone()
            if not row or row[1] <= now:
                db.execute('INSERT OR REPLACE INTO auth_budget VALUES (?, 1, ?)', (bucket, now + seconds))
            elif row[0] >= limit:
                return False
            else:
                db.execute('UPDATE auth_budget SET used=used+1 WHERE bucket=?', (bucket,))
        return True

    def get(self, token, kind):
        """Return payload and deadline only for a matching, unexpired token kind."""
        if not isinstance(token, str) or len(token) > 200:
            return None
        with self.connect() as db:
            # Expiry is part of authorization, independent of the cleanup thread.
            row = db.execute('SELECT payload, expires FROM tokens WHERE id=? AND kind=? AND expires>?',
                             (self.digest(token), kind, self.clock())).fetchone()
        return {'payload': json.loads(row[0]), 'expires_at': row[1]} if row else None

    def delete(self, token):
        """Revoke a token immediately by deleting its stored hash."""
        with self.connect() as db:
            db.execute('DELETE FROM tokens WHERE id=?', (self.digest(token),))

    def approve_qr(self, token):
        """Mark an unexpired QR challenge approved without extending its deadline."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT payload FROM tokens WHERE id=? AND kind=? AND expires>?',
                             (self.digest(token), 'qr', self.clock())).fetchone()
            if not row:
                return False
            payload = json.loads(row[0])
            payload['approved'] = True
            # Approval changes only payload; polling and approval never renew TTL.
            db.execute('UPDATE tokens SET payload=? WHERE id=?', (json.dumps(payload), self.digest(token)))
            return True

    def consume_qr(self, token, owner):
        """Atomically consume an approved QR challenge belonging to this browser.

        BEGIN IMMEDIATE serializes competing pollers so approval is single use.
        """
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT payload FROM tokens WHERE id=? AND kind=? AND expires>?',
                             (self.digest(token), 'qr', self.clock())).fetchone()
            if not row:
                return False
            payload = json.loads(row[0])
            if not payload.get('approved') or not secrets.compare_digest(payload['owner'], owner):
                return False
            db.execute('DELETE FROM tokens WHERE id=?', (self.digest(token),))
            return True

    def cleanup(self):
        """Delete expired tokens and incrementally reclaim free database pages."""
        with self.connect() as db:
            db.execute('DELETE FROM tokens WHERE expires<=?', (self.clock(),))
            db.execute('PRAGMA incremental_vacuum(64)')

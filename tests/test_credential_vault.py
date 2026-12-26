"""Only synthetic, isolated databases. No encryption or decryption is needed."""
from datetime import datetime, timedelta
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = tempfile.TemporaryDirectory()
os.environ['DATA_DIR'] = TMP.name
os.environ.pop('DATABASE_URL', None)
TEST_URL = os.getenv('TEST_DATABASE_URL')
if TEST_URL:
    from sqlalchemy.engine import make_url
    if not (make_url(TEST_URL).database or '').startswith('zuma_test_'):
        raise RuntimeError('Test database must start with zuma_test_')
    os.environ['DATABASE_URL'] = TEST_URL

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session
from app.db import Base, LoginSession, Role, User, UserCredential, engine as app_engine
from app import credential_vault as vault
from app import security

PASSWORD = 'Synthetic-vault-password-123!'


class CredentialVaultTests(unittest.TestCase):
    def setUp(self):
        self.raw_engine = create_engine(TEST_URL or 'sqlite://')
        self.schema = None
        if TEST_URL:
            # Every test owns a fresh schema, including on a shared test server.
            self.schema = 'vault_' + uuid.uuid4().hex
            with self.raw_engine.begin() as conn:
                conn.execute(text(f'CREATE SCHEMA "{self.schema}"'))
            self.engine = self.raw_engine.execution_options(schema_translate_map={None: self.schema})
        else:
            self.engine = self.raw_engine
        Base.metadata.create_all(self.engine, tables=[Role.__table__, User.__table__,
                                                    UserCredential.__table__, LoginSession.__table__])
        with Session(self.engine) as s, s.begin():
            s.add(Role(name='employee'))
            s.flush()
            users = [User(username=name, name='Synthetic ' + name, role='employee', password_hash='synthetic-login-hash')
                     for name in ('alice', 'bob')]
            s.add_all(users)
            s.flush()
            self.alice, self.bob = [u.id for u in users]
            s.add(LoginSession(user_id=self.alice, token_hash='synthetic-session-hash', csrf='synthetic-csrf',
                               expires_at=datetime.now() + timedelta(hours=1)))

    def tearDown(self):
        if self.schema:
            with self.raw_engine.begin() as conn:
                conn.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        self.raw_engine.dispose()

    def seed_legacy_rows(self):
        with Session(self.engine) as s, s.begin():
            for uid in (self.alice, self.bob):
                s.add(UserCredential(user_id=uid, ciphertext=b'obsolete', hash_fingerprint='old', key_id='old'))

    def test_cleanup_never_selects_credentials_or_changes_logins(self):
        self.seed_legacy_rows()
        statements = []
        def record(conn, cursor, statement, parameters, context, many):
            statements.append(statement.lower())
        event.listen(self.engine, 'before_cursor_execute', record)
        try:
            with Session(self.engine) as s, s.begin():
                user = s.get(User, self.alice)
                vault.forget(s, user)
                vault.forget(s, user)
                self.assertEqual(vault.retire_legacy_copies(s), 1)
                self.assertEqual(vault.retire_legacy_copies(s), 0)
        finally:
            event.remove(self.engine, 'before_cursor_execute', record)
        self.assertFalse(any('ciphertext' in q for q in statements))
        with Session(self.engine) as s:
            self.assertEqual(s.get(User, self.alice).password_hash, 'synthetic-login-hash')
            self.assertIsNotNone(s.scalar(select(LoginSession).where(LoginSession.user_id == self.alice)))
            self.assertIsNone(s.scalar(select(UserCredential.user_id)))

    def test_cleanup_is_transactional(self):
        self.seed_legacy_rows()
        with Session(self.engine) as s:
            self.assertEqual(vault.retire_legacy_copies(s), 2)
            s.rollback()
            self.assertEqual(set(s.scalars(select(UserCredential.user_id))), {self.alice, self.bob})

    def test_only_one_way_credential_with_login_deadline(self):
        for name in ('store', 'reveal', 'states'):
            self.assertFalse(hasattr(vault, name))
        instant = datetime(2026, 12, 26, 23, 59, 15)
        with patch.object(security, 'now', return_value=instant) as clock:
            user = User(password_hash=security.temporary_hash(PASSWORD), must_change_password=True)
            self.assertNotIn(PASSWORD, user.password_hash)
            self.assertIn('bcrypt_sha256$', user.password_hash)
            self.assertNotEqual(user.password_hash, security.temporary_hash(PASSWORD))
            clock.return_value = instant + timedelta(hours=24) - timedelta(seconds=1)
            self.assertTrue(security.verify_login_password(PASSWORD, user))
            clock.return_value = instant + timedelta(hours=24)
            self.assertFalse(security.verify_login_password(PASSWORD, user))
            clock.return_value = instant
            user.must_change_password = False
            self.assertFalse(security.verify_login_password(PASSWORD, user))
            user.must_change_password = True
            security.consume_temporary_password(user)
            self.assertFalse(security.verify_login_password(PASSWORD, user))
            self.assertTrue(security.current_password_matches(PASSWORD, user))
            user.must_change_password = False
            self.assertFalse(security.current_password_matches(PASSWORD, user))


def tearDownModule():
    app_engine.dispose()
    TMP.cleanup()

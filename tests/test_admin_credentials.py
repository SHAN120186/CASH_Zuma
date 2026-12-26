"""Holding-wide reset, restricted login and retirement of obsolete encrypted copies."""
import os
import unittest
from unittest.mock import patch
from cryptography.fernet import Fernet
import tests.test_site as base
from sqlalchemy import select
from app.db import unit, User, UserCredential, Audit
from app import access

REASON = 'Сотрудник восстанавливает доступ к своей учётной записи'
NEW_PASSWORD = ' Manual-Secret_2026! '


class AdminCredentialTests(base.SiteTests):
    def setUp(self):
        self.vault_env = patch.dict(os.environ, {'CREDENTIAL_VAULT_KEY': Fernet.generate_key().decode()})
        self.vault_env.start()
        super().setUp()

    def tearDown(self):
        try:
            super().tearDown()
        finally:
            self.vault_env.stop()

    def create(self, username='vault.employee'):
        r = self.client.post('/api/admin/users', headers=self.h, json={
            'username': username, 'name': 'Synthetic vault employee', 'company_id': self.company,
            'role': 'employee', 'reason': REASON})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()['user']['id'], r.json()['temporary_password']

    def test_all_companies_have_reset_only_and_no_recoverable_copies(self):
        meta = self.client.get('/api/admin/meta', headers=self.h).json()
        self.assertNotIn('credential_vault_enabled', meta)
        self.assertGreater(len(meta['companies']), 1)
        for company in meta['companies']:
            with self.subTest(code=company['code']):
                cid = company['id']
                headers = {**self.h, 'X-Company-ID': str(cid)}
                response = self.client.post('/api/admin/users', headers=headers, json={
                    'username': f'worker.{cid}', 'name': 'Synthetic employee',
                    'company_id': cid, 'role': 'employee', 'reason': REASON})
                self.assertEqual(response.status_code, 200)
                user = response.json()['user']
                uid = user['id']
                self.assertTrue(user['must_change_password'])
                url = f'/api/admin/users/{uid}'
                original = response.json()['temporary_password']
                for action in ('import', 'reveal'):
                    response = self.client.post(url + '/credential/' + action, headers=headers,
                                                json={'reason': REASON, 'password': original})
                    self.assertIn(response.status_code, (404, 405))
                    self.assertNotIn(original, response.text)
                response = self.client.post(url + '/password', headers=headers, json={'reason': REASON})
                self.assertEqual(response.status_code, 200)
                self.assertIn('no-store', response.headers['Cache-Control'])
                replacement = response.json()['temporary_password']
                self.assertNotEqual(original, replacement)
                for path in ('/api/admin/users', url, '/api/admin/audit'):
                    response = self.client.get(path, headers=headers)
                    self.assertEqual(response.status_code, 200)
                    for sensitive in (original, replacement, 'password_hash', 'ciphertext', 'credential_state'):
                        self.assertNotIn(sensitive, response.text)
                with unit() as s:
                    self.assertIsNone(s.get(UserCredential, uid))
                    self.assertTrue(s.get(User, uid).must_change_password)

    def test_one_login_only_then_personal_password_and_no_old_sessions(self):
        cl, headers = self.make_user('employee', 'reset.worker')
        self.addCleanup(cl.close)
        uid = cl.get('/api/me').json()['user']['id']
        with unit(True) as s:
            s.add(UserCredential(user_id=uid, ciphertext=b'legacy', hash_fingerprint='old', key_id='unused'))
        url = f'/api/admin/users/{uid}/password'
        response = self.client.post(url, headers=self.h, json={'reason': REASON})
        self.assertEqual(response.status_code, 200)
        temporary = response.json()['temporary_password']
        self.assertEqual(cl.get('/api/me').status_code, 401)
        with unit() as s:
            self.assertIsNone(s.get(UserCredential, uid))
        def login(client, password):
            return client.post('/api/login', json={'username': 'reset.worker', 'password': password})
        self.assertEqual(login(cl, base.PASSWORD).status_code, 401)
        first = login(cl, temporary)
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.json()['user']['must_change_password'])
        replay = base.TestClient(base.app)
        self.addCleanup(replay.close)
        self.assertEqual(login(replay, temporary).status_code, 401)
        for path in ('/api/bootstrap', '/api/companies', '/api/requests'):
            self.assertEqual(cl.get(path).status_code, 403)
        headers = {'X-CSRF-Token': first.json()['csrf']}
        personal = 'New-personal-password_2026!'
        for old, new, status in [('invalid', personal, 403), (temporary, temporary, 422), (temporary, personal, 200)]:
            change = cl.post('/api/password', headers=headers, json={'old_password': old, 'new_password': new})
            self.assertEqual(change.status_code, status)
        self.assertEqual(cl.get('/api/me').status_code, 401)
        self.assertEqual(login(replay, temporary).status_code, 401)
        self.assertFalse(login(cl, personal).json()['user']['must_change_password'])
        self.assertEqual(cl.get('/api/companies').status_code, 200)
        with unit() as s:
            self.assertIsNone(s.get(UserCredential, uid))
            self.assertTrue(s.get(User, uid).password_hash.startswith('bcrypt_sha256$'))
            history = str(list(s.scalars(select(Audit.detail).execution_options(company_unscoped=True))))
            self.assertNotIn(temporary, history)
            self.assertNotIn(personal, history)

    def test_reset_requires_admin_reason_csrf_origin_and_disallows_chosen_password(self):
        uid, _ = self.create()
        url = f'/api/admin/users/{uid}/password'
        body = {'reason': REASON}
        self.assertEqual(self.client.post(url, json=body).status_code, 403)
        self.assertEqual(self.client.post(url, json=body, headers={**self.h, 'Origin': 'https://foreign.invalid'}).status_code, 403)
        self.assertEqual(self.client.post(url, json={}, headers=self.h).status_code, 422)
        invalid = self.client.post(url, json={**body, 'password': NEW_PASSWORD}, headers=self.h)
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn(NEW_PASSWORD, invalid.text)
        for role in ('employee', 'accountant', 'founder'):
            cl, headers = self.user_in(self.company, role, 'reset_' + role)
            self.addCleanup(cl.close)
            self.assertEqual(cl.post(url, json=body, headers=headers).status_code, 403)
        anonymous = base.TestClient(base.app)
        self.addCleanup(anonymous.close)
        self.assertEqual(anonymous.post(url, json=body).status_code, 401)

    def test_archive_forgets_password_restore_issues_temporary_only(self):
        uid, password = self.create()
        r = self.client.post(f'/api/admin/users/{uid}/archive', headers=self.h, json={'reason': REASON})
        self.assertEqual(r.status_code, 200, r.text)
        with unit() as s:
            self.assertIsNone(s.get(UserCredential, uid))
        r = self.client.post(f'/api/admin/users/{uid}/restore', headers=self.h,
                             json={'reason': REASON, 'company_id': self.company, 'role': 'employee'})
        self.assertEqual(r.status_code, 200, r.text)
        new_password = r.json()['temporary_password']
        self.assertNotEqual(new_password, password)
        self.assertTrue(r.json()['user']['must_change_password'])
        with unit() as s:
            self.assertIsNone(s.get(UserCredential, uid))

    def test_audit_failure_rolls_back_create_and_reset(self):
        uid, _ = self.create()
        with unit() as s:
            old_hash = s.get(User, uid).password_hash
        with patch.object(access, 'record', side_effect=RuntimeError('Synthetic audit failure')):
            for url, body in (
                ('/api/admin/users', {'username': 'rollback.employee', 'name': 'Synthetic rollback',
                                     'company_id': self.company, 'role': 'employee', 'reason': REASON}),
                (f'/api/admin/users/{uid}/password', {'reason': REASON}),
            ):
                with self.assertRaises(RuntimeError):
                    self.client.post(url, headers=self.h, json=body)
        with unit() as s:
            self.assertIsNone(s.scalar(select(User.id).where(User.username == 'rollback.employee')))
            self.assertEqual(s.get(User, uid).password_hash, old_hash)
            self.assertIsNone(s.get(UserCredential, uid))



for _name in dir(base.SiteTests):
    if _name.startswith('test'):
        setattr(AdminCredentialTests, _name, None)


def tearDownModule():
    base.tearDownModule()


if __name__ == '__main__':
    unittest.main(verbosity=2)

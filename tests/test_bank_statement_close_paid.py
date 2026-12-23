"""2.41.0 «Закрыть оплаченные по выпискам»: every confirmed statement of the company at once.

All data are synthetic. Links keep the ledger unchanged; a payment by a statement
line is the first and only expense of the request; ambiguity is counted across
every bank of the company; only the settlement accountant confirms.
"""
import atexit
import json
import unittest
from datetime import date, timedelta
from hashlib import sha256
from unittest.mock import patch

from sqlalchemy import event, func, select

from tests.test_bank_statement_request_links import REASON, RequestLinkTests
from app import bank_statement_close_paid as close_paid
from app import bank_statement_features as feature_flags
from app.bank_statement_identity import move_key
from app.bank_statement_models import BankStatementBatch, BankStatementLine
from app.bank_statement_request_links import LINK_ACTION, MANY_REQUESTS
from app.bank_statement_unallocated import ensure_category
from app.db import Audit, Budget, Ledger, PaymentRequest, Setting, User, engine, now, unit

atexit.register(engine.dispose)
PREVIEW = '/api/bank-statements/request-links/company/preview'
COMMIT = '/api/bank-statements/request-links/company/commit'


class ClosePaidTests(RequestLinkTests):
    def setUp(self):
        super().setUp()
        self.assertEqual(feature_flags.EARLY_LINK_COMPANY_IDS, frozenset())
        feature_tests = {
            'test_same_day_unposted_debit_is_not_offered',
            'test_same_day_direct_match_is_blocked',
            'test_import_before_request_links_without_second_fact',
            'test_early_feature_is_company_scoped_and_rechecked',
            'test_same_day_order_is_not_automatic',
            'test_early_posted_debit_needs_document_review',
            'test_early_ambiguous_pair_needs_documents',
            'test_missing_approval_timestamp_not_manual',
            'test_early_flag_change_invalidates_manual_preview',
            'test_order_unknown_is_signed',
            'test_same_day_ambiguous_pair_requires_documents',
            'test_early_ambiguous_participant_cannot_be_manual',
            'test_early_other_bank_alternative_is_signed_and_journaled',
            'test_early_allocation_is_signed_and_journaled',
        }
        own_feature_test = (
            getattr(type(self), 'feature_own_tests', False)
            and self._testMethodName in type(self).__dict__
        )
        if self._testMethodName in feature_tests or own_feature_test:
            feature = patch.object(
                feature_flags, 'EARLY_LINK_COMPANY_IDS', frozenset({self.company})
            )
            feature.start()
            self.addCleanup(feature.stop)
        self.assertTrue(feature_tests.issubset(ClosePaidTests.__dict__))
        self.assertEqual(
            self.company in feature_flags.EARLY_LINK_COMPANY_IDS,
            self._testMethodName in feature_tests or own_feature_test,
        )


    # ---------------------------------------------------------------- helpers
    def whole(self, client=None, status=200):
        client = client or self.accountant
        response = client[0].post(PREVIEW, headers=client[1], json={})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def close(self, preview, client=None, line_ids=None, pay_line_ids=None, pairs=(), **extra):
        client = client or self.accountant
        if line_ids is None:
            line_ids = [row['line_id'] for row in preview['ready'] if row['kind'] == 'link']
        if pay_line_ids is None:
            pay_line_ids = [row['line_id'] for row in preview['ready'] if row['kind'] == 'pay']
        body = {'token': preview['token'], 'line_ids': line_ids, 'pay_line_ids': pay_line_ids, 'pairs': list(pairs),
                'reason': REASON, 'confirm': True, **extra}
        return client[0].post(COMMIT, headers=client[1], json=body)

    def bank(self, name='Synthetic second bank', hidden=False):
        response = self.post('/api/accounts', {'name': name, 'kind': 'bank', 'currency': 'UZS', 'opening': '1000.00',
                                               'opening_date': str(date.fromisoformat(self.date) - timedelta(days=10))})
        self.assertEqual(response.status_code, 200, response.text)
        account = response.json()['id']
        if hidden:
            card = self.post(f'/api/accounts/{account}/card-visibility', {'hidden': True})
            self.assertEqual(card.status_code, 200, card.text)
        return account

    def statement_row(self, account=None, amount=7500, inn='300000005', purpose='Synthetic goods purchase',
                      category=None, **batch):
        """A confirmed statement with one debit already posted as «Не распределено», written directly."""
        account = account or self.acc
        day = date.fromisoformat(self.date)
        self.serial = getattr(self, 'serial', 0) + 1
        fingerprint = sha256(f'synthetic close paid {self.serial}'.encode()).hexdigest()
        with unit(True) as s:
            s.info["company_id"] = self.company
            admin = s.scalar(select(User).where(User.username == 'admin'))
            unknown = ensure_category(s, 'out')
            number = '20200000000000000001' if account == self.acc else f'2020000000000000{account:04d}'
            values = dict(company_id=self.company, account_id=account, created_by=admin.id,
                filename=f'synthetic-{self.serial}.xls', sha256=fingerprint, account_number=number,
                owner_name='Synthetic Company', owner_inn='300000001', currency='UZS', period_from=day, period_to=day,
                opening=0, closing=0, debit_total=amount, credit_total=0, balance_matches=True,
                declared_totals_match=True, source_ready=True, status='committed', committed_at=now())
            values.update(batch)
            statement = BankStatementBatch(**values)
            s.add(statement); s.flush()
            entry = Ledger(account_id=account, category_id=category or unknown, kind='out', amount=amount, date=day,
                           counterparty='Synthetic supplier', reference='BANK-' + fingerprint,
                           note='Банковская выписка, документ SYN', creator_id=admin.id)
            s.add(entry); s.flush()
            line = BankStatementLine(company_id=self.company, batch_id=statement.id, account_id=account, line=1,
                date=day, direction='out', amount=amount, document_number=f'SYN{self.serial:03d}',
                correspondent_mfo='00014', correspondent_account='20200000000000000002',
                correspondent_name='Synthetic supplier', correspondent_inn=inn, purpose=purpose,
                fingerprint=fingerprint, status='auto_outgoing_posted', include_in_daily=True, ledger_id=entry.id)
            s.add(line); s.flush()
            return statement.id, line.id, entry.id

    def flat(self, preview):
        """B rows in the per-statement form (line, request, status, reason)."""
        rows = {(row['line_id'], row['request_id'], 'ready', '') for row in preview['ready'] if row['kind'] == 'link'}
        rows |= {(row['line_id'], item['request_id'], 'blocked', item['reason'])
                 for row in preview['manual'] if row['kind'] == 'link' for item in row['candidates']}
        rows |= {(row['line_id'], row['request_id'], 'blocked', row['reason'])
                 for row in preview['blocked'] if row['kind'] == 'link'}
        return rows

    def statement_audits(self, action):
        with unit() as s:
            return [json.loads(a.detail) for a in s.scalars(select(Audit).where(Audit.action == action).order_by(Audit.id))]

    # ---------------------------------------------------------------- links
    def test_company_preview_equals_per_statement_previews_and_links_across_two_banks(self):
        first = self.posted(); first_line, first_entry = self.line(first)
        main = self.approved_request()
        second_bank = self.bank()
        other, other_line, other_entry = self.statement_row(second_bank, amount=3500, inn='300000007')
        remote = self.approved_request('35', inn='300000007', account=second_bank)
        crowded, crowded_line, _ = self.statement_row(amount=4000, inn='300000006')
        twins = [self.approved_request('40', inn='300000006'), self.approved_request('40', inn='300000006')]
        wrong_inn = self.approved_request('30', inn='300000088', account=second_bank)
        named, named_line, _ = self.statement_row(second_bank, amount=3000, inn='300000008',
                                                  purpose=f'Synthetic goods purchase CF-{wrong_inn:05d}')
        with unit(True) as s:
            s.get(BankStatementLine, other_line).purpose = f'Synthetic goods purchase CF-{remote:05d}'
        before, balance = self.ledger_snapshot(), self.balance()
        preview = self.whole()
        expected = set()
        for batch in (first, other, crowded, named):
            expected |= {(row['line_id'], row['request_id'], row['status'], row['reason']) for row in self.links(batch)['rows']}
        self.assertEqual(self.flat(preview), expected)
        self.assertEqual({(row['line_id'], row['request_id']) for row in preview['ready']},
                         {(first_line, main), (other_line, remote)})
        manual, = preview['manual']
        self.assertEqual((manual['kind'], manual['line_id'], sorted(item['request_id'] for item in manual['candidates'])),
                         ('link', crowded_line, sorted(twins)))
        self.assertEqual({row['basis'] for row in preview['ready']}, {'amount_inn', 'cf_number'})
        self.assertEqual([(row['line_id'], row['request_id'], row['reason']) for row in preview['blocked']],
                         [(named_line, wrong_inn, 'ИНН получателя заявки не совпадает с выпиской.')])
        self.assertEqual((preview['counts']['ready'], preview['counts']['manual'], preview['can_link']), (2, 1, True))
        self.assertEqual(self.ledger_snapshot(), before, 'preview never writes')
        result = self.close(preview)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual((result.json()['linked'], result.json()['paid'], result.json()['failed']), (2, 0, []))
        self.assertEqual(self.ledger_snapshot(), before, 'no second expense')
        self.assertEqual(self.balance(), balance)
        with unit() as s:
            self.assertEqual({s.get(PaymentRequest, rid).status for rid in (main, remote)}, {'paid'})
            self.assertEqual((s.get(Ledger, first_entry).request_id, s.get(Ledger, other_entry).request_id), (main, remote))
            self.assertEqual({s.get(PaymentRequest, rid).status for rid in twins}, {'approved'})
        details = self.statement_audits(LINK_ACTION)
        self.assertEqual({(d['request_id'], d['company_wide'], d['manual']) for d in details},
                         {(main, True, False), (remote, True, False)})
        self.assertEqual(len(self.statement_audits(close_paid.LINK_BATCH_ACTION)), 2)
        company, = self.statement_audits(close_paid.COMPANY_ACTION)
        self.assertEqual((sorted(company['linked']), company['paid'], company['reason']), (sorted([main, remote]), [], REASON))
        self.assertEqual(self.close(preview).status_code, 409, 'the signed preview is spent')
        director = self.stage_user('director')
        view = self.whole(director)
        self.assertEqual((view['can_link'], view['can_unlink'], view['ready'], view['manual']), (False, True, [], []))
        self.assertEqual({row['request_id'] for row in view['linked']}, {main, remote})
        row = next(row for row in view['linked'] if row['request_id'] == remote)
        undo = self.unlink(row['line_id'], remote, client=director)
        self.assertEqual(undo.status_code, 200, undo.text)
        self.assertEqual({row['request_id'] for row in self.whole(director)['linked']}, {main})

    def test_more_than_one_hundred_statements_are_reviewed(self):
        rid = self.approved_request()
        oldest, line_id, _ = self.statement_row()
        for _ in range(100):
            self.statement_row(inn='300000099')
        listing = self.accountant[0].get('/api/bank-statements/request-links/batches', headers=self.accountant[1]).json()
        self.assertNotIn(oldest, [item['id'] for item in listing['items']], 'the per-statement list stops at 100')
        preview = self.whole()
        self.assertEqual(preview['counts']['statements'], 101)
        self.assertEqual([(row['batch_id'], row['line_id'], row['request_id']) for row in preview['ready']],
                         [(oldest, line_id, rid)])

    def test_hard_budget_fails_only_its_row(self):
        _, first_line, first_entry = self.statement_row(amount=4000, inn='300000005')
        _, second_line, second_entry = self.statement_row(amount=3500, inn='300000006')
        services = self.second_category()
        limited = self.approved_request('40')
        free = self.approved_request('35', inn='300000006', category=services)
        with unit(True) as s:
            s.add(Budget(category_id=self.cat, month=self.month, currency='UZS', amount=1000, mode='hard'))
        before = self.ledger_snapshot()
        preview = self.whole()
        self.assertEqual(preview['counts']['ready'], 2, preview)
        result = self.close(preview)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['linked'], 1)
        self.assertEqual([item['request_id'] for item in result.json()['failed']], [limited])
        self.assertIn('Бюджет статьи', result.json()['failed'][0]['reason'])
        self.assertEqual(self.ledger_snapshot(), before)
        with unit() as s:
            self.assertEqual((s.get(PaymentRequest, limited).status, s.get(PaymentRequest, free).status), ('approved', 'paid'))
            self.assertIsNone(s.get(Ledger, first_entry).request_id)
            self.assertEqual(s.get(Ledger, second_entry).request_id, free)
            self.assertEqual((s.get(BankStatementLine, first_line).status, s.get(BankStatementLine, second_line).status),
                             ('auto_outgoing_posted', 'manual_paid'))

    # ---------------------------------------------------------------- payments by a statement line
    def waits(self, batch, document='OTH001'):
        """The debit of a statement confirmed before 2.44.0: it waits on review. Since 2.44.0 an unclear debit is
        posted «На разбор» at once; lines of earlier statements and doubts of double counting still wait like this."""
        from app.bank_statement_guard import refresh_batches
        with unit(True) as s:
            s.info['company_id'] = self.company
            line = s.scalar(select(BankStatementLine).where(BankStatementLine.batch_id == batch,
                                                            BankStatementLine.document_number == document))
            if line.ledger_id is not None:
                entry = s.get(Ledger, line.ledger_id)
                self.assertEqual((line.status, entry.request_id), ('auto_outgoing_posted', None))
                line.status, line.ledger_id, line.classification, line.reason = 'review', None, '', 'Synthetic earlier statement'
                s.flush()
                s.delete(entry)
                s.flush()
                refresh_batches(s, s.scalar(select(User).where(User.username == 'admin')), {line.account_id}, line.date)
            return line.id

    def review_line_with_number(self):
        """A confirmed real statement whose debit names a request that was approved after the import."""
        created = self.request('75', client=self.requester[0], headers=self.requester[1])
        self.assertEqual(created.status_code, 200, created.text)
        rid = created.json()['id']
        with unit(True) as s:
            req = s.get(PaymentRequest, rid)
            req.counterparty_inn = '300000005'
            req.due_date = date.fromisoformat(self.date) + timedelta(days=3)
        raw = self.statement(False, external=True).replace(b'Synthetic goods purchase',
                                                            f'Synthetic goods purchase CF-{rid:05d}'.encode())
        batch = self.posted(raw)
        self.waits(batch)
        self.assertEqual(self.approve(rid).status_code, 200)
        with unit() as s:
            line = s.scalar(select(BankStatementLine).where(BankStatementLine.batch_id == batch,
                                                            BankStatementLine.document_number == 'OTH001'))
            self.assertEqual((line.status, line.ledger_id), ('review', None))
            return batch, line.id, rid

    def markers(self):
        with unit() as s:
            return set(s.scalars(select(Setting.key).where(Setting.key.like('bsu:%'))))

    def test_number_in_purpose_pays_once_on_the_bank_date_and_refreshes_reconciliation(self):
        batch, line_id, rid = self.review_line_with_number()
        self.assertTrue(any(key.endswith(f':{batch}') for key in self.markers()), 'the debit is still pending')
        with unit() as s:
            entries = s.scalar(select(func.count()).select_from(Ledger))
        preview = self.whole()
        row, = preview['ready']
        self.assertEqual((row['kind'], row['line_id'], row['request_id'], row['basis'], row['ledger_id']),
                         ('pay', line_id, rid, 'cf_number', None))
        self.assertEqual(row['request_version'], self.version_of(rid))
        result = self.close(preview)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual((result.json()['paid'], result.json()['linked'], result.json()['failed']), (1, 0, []))
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(Ledger)), entries + 1, 'exactly one expense')
            payment = s.scalar(select(Ledger).where(Ledger.request_id == rid))
            line = s.get(BankStatementLine, line_id)
            self.assertEqual((payment.amount, str(payment.date), payment.kind), (7500, self.date, 'out'))
            self.assertEqual((line.status, line.request_id, line.ledger_id), ('auto_paid', rid, payment.id))
            self.assertEqual(s.get(PaymentRequest, rid).status, 'paid')
        self.assertFalse(any(key.endswith(f':{batch}') for key in self.markers()), 'the statement is reconciled again')
        detail, = self.statement_audits(close_paid.PAY_BATCH_ACTION)
        self.assertEqual((detail['paid'], detail['company_wide']), ([rid], True))
        self.assertEqual(self.close(preview).status_code, 409)
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(Ledger)), entries + 1)
        self.assertEqual(self.whole()['ready'], [])

    def test_statement_that_stops_reconciling_rolls_back_as_a_whole(self):
        batch, line_id, rid = self.review_line_with_number()
        before = self.ledger_snapshot()
        preview = self.whole()
        self.assertEqual([row['kind'] for row in preview['ready']], ['pay'])
        with patch.object(close_paid, '_closing_matches', return_value=False):
            result = self.close(preview)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['paid'], 0)
        self.assertEqual([(item['line_id'], item['reason']) for item in result.json()['failed']],
                         [(line_id, close_paid.RECONCILE_FAILED)])
        self.assertEqual(self.ledger_snapshot(), before)
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'approved')
            self.assertEqual(s.get(BankStatementLine, line_id).status, 'review')

    def test_review_line_without_number_or_before_approval_is_never_paid_automatically(self):
        rid = self.approved_request()
        with unit(True) as s:
            s.get(PaymentRequest, rid).due_date = date.fromisoformat(self.date) + timedelta(days=3)
        batch = self.posted()
        self.waits(batch)
        with unit() as s:
            line = s.scalar(select(BankStatementLine).where(BankStatementLine.batch_id == batch,
                                                            BankStatementLine.document_number == 'OTH001'))
            self.assertEqual(line.status, 'review', 'a debit of an earlier statement still waits on review')
            line_id = line.id
        preview = self.whole()
        self.assertEqual(preview['ready'], [])
        manual, = preview['manual']
        self.assertEqual((manual['kind'], manual['line_id'], manual['reason'], [c['request_id'] for c in manual['candidates']]),
                         ('match', line_id, close_paid.NOT_AUTOMATIC, [rid]))
        self.assertEqual(self.close(preview, line_ids=[], pay_line_ids=[line_id]).status_code, 409)
        cl, h = self.accountant
        matched = cl.post(f'/api/bank-statements/lines/{line_id}/match', headers=h, json={
            'request_id': rid, 'request_version': manual['candidates'][0]['request_version'], 'confirm': True,
            'note': 'Synthetic payment on another bank date'})
        self.assertEqual(matched.status_code, 200, matched.text)
        self.assertEqual(self.whole()['manual'], [])

    def test_payment_is_not_one_click_while_a_posted_debit_also_claims_the_request(self):
        """One-to-one across both kinds: the request is a manual link candidate of another posted debit."""
        batch, line_id, rid = self.review_line_with_number()
        later = date.fromisoformat(self.date) + timedelta(days=1)
        _, posted_line, posted_entry = self.statement_row(period_from=later, period_to=later)
        with unit(True) as s:
            s.get(BankStatementLine, posted_line).date = later
            s.get(Ledger, posted_entry).date = later
        before = self.ledger_snapshot()
        preview = self.whole()
        self.assertEqual(preview['ready'], [], 'the request has two candidate debits')
        by_kind = {row['kind']: row for row in preview['manual']}
        self.assertEqual(sorted(by_kind), ['link', 'match'])
        self.assertEqual((by_kind['link']['line_id'], [c['request_id'] for c in by_kind['link']['candidates']]),
                         (posted_line, [rid]))
        self.assertEqual((by_kind['match']['line_id'], by_kind['match']['reason'], [c['request_id'] for c in by_kind['match']['candidates']]),
                         (line_id, 'Совпадение не взаимно однозначное.', [rid]))
        self.assertEqual(self.close(preview, line_ids=[], pay_line_ids=[line_id]).status_code, 409)
        self.assertEqual(self.ledger_snapshot(), before)
        # A person chooses the posted debit: no new operation, and the review line is no longer a payment of it.
        result = self.close(preview, line_ids=[], pay_line_ids=[], pairs=[{'line_id': posted_line, 'request_id': rid}])
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['manual_linked'], 1)
        self.assertEqual(self.ledger_snapshot(), before)
        self.assertEqual(self.whole()['ready'], [])

    def test_same_day_unposted_debit_is_not_offered(self):
        from app.bank_statement_request_links import local_date
        stamp = now()
        self.date = local_date(stamp).isoformat()
        batch, line_id, rid = self.review_line_with_number()
        with unit(True) as s:
            s.get(PaymentRequest, rid).approved_at = stamp
        before = self.ledger_snapshot()
        preview = self.whole()
        self.assertFalse(any(row['line_id'] == line_id for row in preview['ready']))
        self.assertFalse(any(row['line_id'] == line_id for row in preview['manual']))
        self.assertTrue(any(row['line_id'] == line_id for row in preview['blocked']))
        result = self.close(preview, line_ids=[], pay_line_ids=[line_id], pairs=[])
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(self.ledger_snapshot(), before)

    def test_same_day_direct_match_is_blocked(self):
        from app.bank_statement_request_links import local_date
        stamp = now()
        self.date = local_date(stamp).isoformat()
        batch, line_id, rid = self.review_line_with_number()
        with unit(True) as s:
            req = s.get(PaymentRequest, rid)
            req.approved_at = stamp
            s.flush()
            version = req.version
        before = self.ledger_snapshot()
        cl, h = self.accountant
        result = cl.post(f'/api/bank-statements/lines/{line_id}/match', headers=h, json={
            'request_id': rid, 'request_version': version, 'confirm': True, 'note': 'Synthetic review'})
        self.assertEqual(result.status_code, 409, result.text)
        self.assertIn('Неизвестен порядок', result.json()['detail'])
        self.assertEqual(self.ledger_snapshot(), before)
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'approved')

    def test_debit_named_before_approval_stays_blocked(self):
        batch, line_id, rid = self.review_line_with_number()
        with unit(True) as s:
            s.get(PaymentRequest, rid).approved_at = now() + timedelta(days=1)
        preview = self.whole()
        self.assertEqual((preview['ready'], preview['manual']), ([], []))
        self.assertEqual([(row['kind'], row['line_id'], row['reason']) for row in preview['blocked']],
                         [('pay', line_id, 'Банк списал раньше утверждения заявки. Сопоставьте строку вручную.')])

    def test_planned_date_debit_before_approval_is_not_offered_as_one_click(self):
        """The planned-date key has no approval check, but the payment itself refuses an earlier bank date."""
        rid = self.approved_request()
        with unit(True) as s:
            s.get(PaymentRequest, rid).due_date = date.fromisoformat(self.date) + timedelta(days=3)
        batch = self.posted()
        self.waits(batch)
        with unit(True) as s:
            line = s.scalar(select(BankStatementLine).where(BankStatementLine.batch_id == batch,
                                                            BankStatementLine.document_number == 'OTH001'))
            self.assertEqual((line.status, line.ledger_id), ('review', None))
            line_id = line.id
            req = s.get(PaymentRequest, rid)
            req.due_date = date.fromisoformat(self.date)
            req.approved_at = now() + timedelta(days=1)
        before = self.ledger_snapshot()
        preview = self.whole()
        self.assertEqual((preview['ready'], preview['manual']), ([], []))
        self.assertEqual([(row['kind'], row['line_id'], row['request_id'], row['reason']) for row in preview['blocked']],
                         [('pay', line_id, rid, 'Банк списал раньше утверждения заявки. Сопоставьте строку вручную.')])
        self.assertEqual(self.close(preview, line_ids=[], pay_line_ids=[line_id]).status_code, 409)
        self.assertEqual(self.ledger_snapshot(), before)

    # ---------------------------------------------------------------- manual choice
    def test_import_before_request_links_without_second_fact(self):

        batch = self.posted()
        line_id, _ = self.line(batch)
        before = self.ledger_snapshot()
        balance = self.balance()
        params = {'year': int(self.date[:4]), 'currency': 'UZS', 'company_id': self.company}
        month = int(self.date[5:7]) - 1
        report = self.client.get('/api/report', headers=self.h, params=params)
        self.assertEqual(report.status_code, 200, report.text)
        total = report.json()['totals'][month]
        self.assertEqual(total, '105.00')
        rid = self.approved_request()
        with unit(True) as s:
            s.get(PaymentRequest, rid).approved_at = now() + timedelta(days=1)
        preview = self.whole()
        self.assertEqual(preview['ready'], [])
        manual = next(row for row in preview['manual'] if row['line_id'] == line_id)
        candidate = next(item for item in manual['candidates'] if item['request_id'] == rid)
        self.assertTrue(candidate['paid_before_approval'])
        pair = {'line_id': line_id, 'request_id': rid}
        self.assertEqual(self.close(preview, line_ids=[], pay_line_ids=[], pairs=[pair]).status_code, 422)
        self.assertEqual(self.ledger_snapshot(), before)
        pair['documents_checked'] = True
        result = self.close(preview, line_ids=[], pay_line_ids=[], pairs=[pair])
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['manual_linked'], 1)
        self.assertEqual(self.ledger_snapshot(), before)
        self.assertEqual(self.balance(), balance)
        report_after = self.client.get('/api/report', headers=self.h, params=params)
        self.assertEqual(report_after.status_code, 200, report_after.text)
        self.assertEqual(report_after.json()['totals'][month], total)
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'paid')

    def test_early_feature_is_company_scoped_and_rechecked(self):
        _, line_id, entry_id = self.statement_row()
        rid = self.approved_request()
        with unit(True) as s:
            s.get(PaymentRequest, rid).approved_at = now() + timedelta(days=1)
        before = self.ledger_snapshot()
        with patch.object(feature_flags, 'EARLY_LINK_COMPANY_IDS', frozenset()):
            disabled = self.whole()
            self.assertFalse(any(row['line_id'] == line_id for row in disabled['manual']))
        with patch.object(feature_flags, 'EARLY_LINK_COMPANY_IDS', frozenset({-1})):
            excluded = self.whole()
            self.assertFalse(any(row['line_id'] == line_id for row in excluded['manual']))
            self.assertFalse(any(row['line_id'] == line_id for row in excluded['ready']))
        preview = self.whole()
        self.assertTrue(any(row['line_id'] == line_id for row in preview['manual']))
        pair = {'line_id': line_id, 'request_id': rid, 'documents_checked': True}
        with patch.object(feature_flags, 'EARLY_LINK_COMPANY_IDS', frozenset()):
            result = self.close(preview, line_ids=[], pay_line_ids=[], pairs=[pair])
            self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(self.ledger_snapshot(), before)
        with unit() as s:
            self.assertIsNone(s.get(Ledger, entry_id).request_id)
            self.assertNotEqual(s.get(PaymentRequest, rid).status, 'paid')

    def test_same_day_order_is_not_automatic(self):
        from app.bank_statement_request_links import local_date
        stamp = now()
        self.date = local_date(stamp).isoformat()
        _, line_id, entry_id = self.statement_row()
        rid = self.approved_request()
        with unit(True) as s:
            s.get(PaymentRequest, rid).approved_at = stamp
            self.assertEqual(s.get(BankStatementLine, line_id).date, local_date(stamp))
        before = self.ledger_snapshot()
        preview = self.whole()
        self.assertFalse(any(row['line_id'] == line_id for row in preview['ready']))
        self.assertEqual(self.ledger_snapshot(), before)

    def test_early_posted_debit_needs_document_review(self):
        _, line_id, entry_id = self.statement_row()
        rid = self.approved_request()
        with unit(True) as s:
            s.get(PaymentRequest, rid).approved_at = now() + timedelta(days=1)
        before = self.ledger_snapshot()
        preview = self.whole()
        self.assertEqual(preview['ready'], [])
        manual = next(row for row in preview['manual'] if row['line_id'] == line_id)
        candidate = next(item for item in manual['candidates'] if item['request_id'] == rid)
        self.assertTrue(candidate['paid_before_approval'])
        pair = {'line_id': line_id, 'request_id': rid}
        self.assertEqual(self.close(preview, line_ids=[], pay_line_ids=[], pairs=[pair]).status_code, 422)
        self.assertEqual(self.ledger_snapshot(), before)
        pair['documents_checked'] = True
        result = self.close(preview, line_ids=[], pay_line_ids=[], pairs=[pair])
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['manual_linked'], 1)
        self.assertEqual(self.ledger_snapshot(), before)
        with unit() as s:
            self.assertEqual(s.get(Ledger, entry_id).request_id, rid)
            self.assertEqual(s.get(PaymentRequest, rid).status, 'paid')
        detail = next(d for d in self.statement_audits(LINK_ACTION) if d['request_id'] == rid)
        self.assertTrue(detail['documents_checked'])
        self.assertTrue(detail['paid_before_approval'])

    def test_early_ambiguous_pair_needs_documents(self):
        _, line_id, entry_id = self.statement_row()
        early, other = self.approved_request(), self.approved_request()
        with unit(True) as s:
            s.get(PaymentRequest, early).approved_at = now() + timedelta(days=1)
        before = self.ledger_snapshot()
        preview = self.whole()
        manual = next(row for row in preview['manual'] if row['line_id'] == line_id)
        candidate = next(item for item in manual['candidates'] if item['request_id'] == early)
        self.assertTrue(candidate['paid_before_approval'])
        self.assertTrue(any(item['request_id'] == other for item in manual['candidates']))
        pair = {'line_id': line_id, 'request_id': early}
        self.assertEqual(self.close(preview, line_ids=[], pay_line_ids=[], pairs=[pair]).status_code, 422)
        self.assertEqual(self.ledger_snapshot(), before)
        pair['documents_checked'] = True
        result = self.close(preview, line_ids=[], pay_line_ids=[], pairs=[pair])
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.ledger_snapshot(), before)
    def test_missing_approval_timestamp_not_manual(self):
        _, line_id, entry_id = self.statement_row()
        rid = self.approved_request()
        with unit(True) as s:
            s.get(PaymentRequest, rid).approved_at = None
        before = self.ledger_snapshot()
        preview = self.whole()
        self.assertFalse(any(row['line_id'] == line_id for row in preview['ready'] + preview['manual']))
        pair = {'line_id': line_id, 'request_id': rid, 'documents_checked': True}
        self.assertEqual(self.close(preview, line_ids=[], pay_line_ids=[], pairs=[pair]).status_code, 409)
        self.assertEqual(self.ledger_snapshot(), before)
    def test_early_flag_change_invalidates_manual_preview(self):
        _, line_id, _ = self.statement_row()
        early, other = self.approved_request(), self.approved_request()
        with unit(True) as s:
            original = s.get(PaymentRequest, early).approved_at
            s.get(PaymentRequest, early).approved_at = now() + timedelta(days=1)
        preview = self.whole()
        manual = next(row for row in preview['manual'] if row['line_id'] == line_id)
        candidate = next(item for item in manual['candidates'] if item['request_id'] == early)
        self.assertTrue(candidate['paid_before_approval'])
        before = self.ledger_snapshot()
        with unit(True) as s:
            s.get(PaymentRequest, early).approved_at = original
        updated = self.whole()
        changed = next(row for row in updated['manual'] if row['line_id'] == line_id)
        revised = next(item for item in changed['candidates'] if item['request_id'] == early)
        self.assertFalse(revised['paid_before_approval'])
        self.assertEqual(revised['reason'], candidate['reason'])
        pair = {'line_id': line_id, 'request_id': early, 'documents_checked': True}
        result = self.close(preview, line_ids=[], pay_line_ids=[], pairs=[pair])
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(self.ledger_snapshot(), before)
    def test_order_unknown_is_signed(self):
        _, line_id, _ = self.statement_row()
        request_id = self.approved_request()
        real_rows = close_paid._rows
        def toggled(*args, **kwargs):
            rows = real_rows(*args, **kwargs)
            row = next(r for r in rows['signed'] if r['line_id'] == line_id and r.get('request_id') == request_id)
            self.assertIn('_order_unknown', row)
            row['_order_unknown'] = not row['_order_unknown']
            return rows
        preview = self.whole()
        before = self.ledger_snapshot()
        with patch.object(close_paid, '_rows', side_effect=toggled):
            updated = self.whole()
            self.assertNotEqual(preview['token'], updated['token'])
            result = self.close(preview, line_ids=[line_id], pay_line_ids=[], pairs=[])
            self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(self.ledger_snapshot(), before)

    def test_same_day_ambiguous_pair_requires_documents(self):
        from app.bank_statement_request_links import local_date
        stamp = now()
        self.date = local_date(stamp).isoformat()
        _, line_id, entry_id = self.statement_row()
        same, early = self.approved_request(), self.approved_request()
        with unit(True) as s:
            s.get(PaymentRequest, same).approved_at = stamp
            s.get(PaymentRequest, early).approved_at = stamp + timedelta(days=1)
        before = self.ledger_snapshot()
        preview = self.whole()
        self.assertFalse(any(row['line_id'] == line_id for row in preview['ready']))
        manual = next(row for row in preview['manual'] if row['line_id'] == line_id)
        self.assertEqual({c['request_id'] for c in manual['candidates']}, {same, early})
        self.assertTrue(next(c for c in manual['candidates'] if c['request_id'] == same)['order_unknown'])
        self.assertTrue(next(c for c in manual['candidates'] if c['request_id'] == early)['paid_before_approval'])
        pair = {'line_id': line_id, 'request_id': same, 'documents_checked': False}
        result = self.close(preview, line_ids=[], pay_line_ids=[], pairs=[pair])
        self.assertEqual(result.status_code, 422, result.text)

        self.assertEqual(self.ledger_snapshot(), before)

    def test_early_ambiguous_participant_cannot_be_manual(self):
        _, line_id, _ = self.statement_row()
        own = self.approved_request(client=self.accountant)
        self.approved_request()
        with unit(True) as s:
            s.get(PaymentRequest, own).approved_at = now() + timedelta(days=1)
        before = self.ledger_snapshot()
        preview = self.whole()
        self.assertFalse(any(c['request_id'] == own for row in preview['manual'] for c in row['candidates']))
        blocked = next(row for row in preview['blocked'] if row['request_id'] == own)
        self.assertEqual(blocked['reason'], close_paid.PAYER_PARTICIPANT)
        pair = {'line_id': line_id, 'request_id': own, 'documents_checked': True}
        self.assertEqual(self.close(preview, line_ids=[], pay_line_ids=[], pairs=[pair]).status_code, 409)
        self.assertEqual(self.ledger_snapshot(), before)
    def test_early_other_bank_alternative_is_signed_and_journaled(self):
        _, line_id, _ = self.statement_row(amount=3500, inn='300000006')
        rid = self.approved_request('35', inn='300000006')
        with unit(True) as s:
            s.get(PaymentRequest, rid).approved_at = now() + timedelta(days=1)
        old = self.whole()
        twin = self.approved_request('35', inn='300000006', account=self.bank())
        preview = self.whole()
        manual = next(row for row in preview['manual'] if row['line_id'] == line_id)
        self.assertIn(close_paid.OTHER_BANK, manual['reasons'])
        pair = {'line_id': line_id, 'request_id': rid, 'documents_checked': True}
        self.assertEqual(self.close(old, line_ids=[], pay_line_ids=[], pairs=[pair]).status_code, 409)
        before = self.ledger_snapshot()
        result = self.close(preview, line_ids=[], pay_line_ids=[], pairs=[pair])
        self.assertEqual(result.status_code, 200, result.text)
        detail = next(d for d in self.statement_audits(LINK_ACTION) if d['request_id'] == rid)
        self.assertEqual(self.ledger_snapshot(), before)
        self.assertIn(twin, detail['alternatives'])
    def test_early_allocation_is_signed_and_journaled(self):
        _, line_id, entry_id = self.statement_row(amount=3600, inn='300000007')
        rid = self.approved_request('36', inn='300000007')
        with unit(True) as s:
            s.get(PaymentRequest, rid).approved_at = now() + timedelta(days=1)
            s.get(Ledger, entry_id).category_id = self.cat
        old = self.whole()
        with unit(True) as s:
            s.add(Audit(company_id=self.company, action=close_paid.ALLOCATION_ACTION,
                entity='ledger', entity_id=str(entry_id), detail='Synthetic manual allocation'))
        preview = self.whole()
        manual = next(row for row in preview['manual'] if row['line_id'] == line_id)
        self.assertIn(close_paid.ALLOCATED, manual['reasons'])
        pair = {'line_id': line_id, 'request_id': rid, 'documents_checked': True}
        self.assertEqual(self.close(old, line_ids=[], pay_line_ids=[], pairs=[pair]).status_code, 409)
        before = self.ledger_snapshot()
        result = self.close(preview, line_ids=[], pay_line_ids=[], pairs=[pair])
        self.assertEqual(result.status_code, 200, result.text)
        detail = next(d for d in self.statement_audits(LINK_ACTION) if d['request_id'] == rid)
        self.assertIn(close_paid.ALLOCATED, detail['ambiguity'])
        self.assertEqual(self.ledger_snapshot(), before)

    def test_manual_pair_only_for_an_ambiguous_row_and_one_to_one(self):
        _, line_id, entry_id = self.statement_row()
        first, second = self.approved_request(), self.approved_request()
        _, ready_line, _ = self.statement_row(amount=3500, inn='300000006')
        ready = self.approved_request('35', inn='300000006')
        preview = self.whole()
        manual, = preview['manual']
        self.assertEqual((manual['line_id'], {item['reason'] for item in manual['candidates']}),
                         (line_id, {'К списанию подходят несколько заявок.'}))
        self.assertEqual(self.close(preview, line_ids=[line_id]).status_code, 409, 'not a one-click row')
        self.assertEqual(self.close(preview, line_ids=[], pairs=[{'line_id': ready_line, 'request_id': ready}]).status_code,
                         409, 'a ready row is not a manual choice')
        self.assertEqual(self.close(preview, pairs=[{'line_id': line_id, 'request_id': ready}]).status_code, 409,
                         'only a listed candidate can be chosen')
        # The selection is one-to-one across the one-click rows and the manual pairs.
        self.assertEqual(self.close(preview, line_ids=[ready_line], pairs=[{'line_id': ready_line, 'request_id': first}]).status_code, 422)
        self.assertEqual(self.close(preview, line_ids=[], pairs=[{'line_id': line_id, 'request_id': first},
                                                                 {'line_id': line_id, 'request_id': second}]).status_code, 422)
        self.assertEqual(self.close(preview, line_ids=[], pairs=[{'line_id': line_id, 'request_id': first},
                                                                 {'line_id': ready_line, 'request_id': first}]).status_code, 422)
        before = self.ledger_snapshot()
        result = self.close(preview, pairs=[{'line_id': line_id, 'request_id': second}])
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual((result.json()['linked'], result.json()['manual_linked']), (1, 1))
        self.assertEqual(self.ledger_snapshot(), before)
        with unit() as s:
            self.assertEqual((s.get(PaymentRequest, first).status, s.get(PaymentRequest, second).status), ('approved', 'paid'))
            self.assertEqual(s.get(Ledger, entry_id).request_id, second)
        detail = next(d for d in self.statement_audits(LINK_ACTION) if d['request_id'] == second)
        self.assertEqual((detail['manual'], detail['alternatives'], detail['company_wide']), (True, [first], True))

    def test_other_bank_request_and_manual_allocation_go_to_manual_choice(self):
        _, line_id, entry_id = self.statement_row()
        rid = self.approved_request()
        batch = self.links(self.whole()['ready'][0]['batch_id'])
        self.assertEqual(batch['ready_count'], 1)
        twin = self.approved_request(account=self.bank())
        preview = self.whole()
        self.assertEqual(preview['ready'], [])
        manual, = preview['manual']
        self.assertEqual([(item['request_id'], item['reason']) for item in manual['candidates']],
                         [(rid, close_paid.OTHER_BANK)])
        self.assertNotIn(twin, {item['request_id'] for item in manual['candidates']}, 'pairs stay on the same bank')
        with unit(True) as s:
            s.get(PaymentRequest, twin).status = 'paid'
            s.get(Ledger, entry_id).category_id = self.cat
            s.add(Audit(company_id=self.company, action=close_paid.ALLOCATION_ACTION, entity='ledger',
                        entity_id=str(entry_id), detail='Synthetic manual allocation'))
        self.assertEqual(self.links(batch['batch_id'])['ready_count'], 1, 'one statement does not see the allocation')
        manual, = self.whole()['manual']
        self.assertEqual([(item['request_id'], item['reason']) for item in manual['candidates']],
                         [(rid, close_paid.ALLOCATED)])
        result = self.close(self.whole(), pairs=[{'line_id': line_id, 'request_id': rid}])
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['manual_linked'], 1)

    def test_manual_choice_journal_keeps_every_competitor_and_the_reason(self):
        """A competitor the payer may not pay and a twin on another bank are alternatives of the manual choice."""
        _, line_id, _ = self.statement_row()
        first = self.approved_request()
        own = self.approved_request(client=self.accountant)
        preview = self.whole()
        manual, = preview['manual']
        self.assertEqual((manual['line_id'], [item['request_id'] for item in manual['candidates']], manual['reasons']),
                         (line_id, [first], [MANY_REQUESTS]))
        self.assertEqual([(row['request_id'], row['reason']) for row in preview['blocked']],
                         [(own, close_paid.PAYER_PARTICIPANT)])
        result = self.close(preview, pairs=[{'line_id': line_id, 'request_id': first}])
        self.assertEqual(result.status_code, 200, result.text)
        detail = next(d for d in self.statement_audits(LINK_ACTION) if d['request_id'] == first)
        self.assertEqual((detail['manual'], detail['alternatives'], detail['ambiguity']), (True, [own], [MANY_REQUESTS]))
        # The choice is manual because of a request with the same amount and INN on another bank of the company.
        _, other_line, _ = self.statement_row(amount=3500, inn='300000006')
        rid = self.approved_request('35', inn='300000006')
        twin = self.approved_request('35', inn='300000006', account=self.bank())
        manual, = self.whole()['manual']
        self.assertEqual([(item['request_id'], item['reason']) for item in manual['candidates']], [(rid, close_paid.OTHER_BANK)])
        result = self.close(self.whole(), pairs=[{'line_id': other_line, 'request_id': rid}])
        self.assertEqual(result.status_code, 200, result.text)
        detail = next(d for d in self.statement_audits(LINK_ACTION) if d['request_id'] == rid)
        self.assertEqual((detail['manual'], detail['alternatives'], detail['ambiguity']), (True, [twin], [close_paid.OTHER_BANK]))
        with unit() as s:
            self.assertEqual((s.get(PaymentRequest, own).status, s.get(PaymentRequest, twin).status), ('approved', 'approved'))

    # ---------------------------------------------------------------- rights
    def test_only_the_settlement_accountant_closes_and_payers_are_separated(self):
        _, line_id, entry_id = self.statement_row()
        own = self.approved_request(client=self.accountant)
        preview = self.whole()
        self.assertEqual(preview['ready'], [])
        blocked, = preview['blocked']
        self.assertEqual((blocked['request_id'], blocked['reason']), (own, close_paid.PAYER_PARTICIPANT))
        with unit(True) as s:
            s.get(PaymentRequest, own).status = 'paid'
        rid = self.approved_request()
        preview = self.whole()
        self.assertEqual([row['request_id'] for row in preview['ready']], [rid])
        for client in (self.stage_user('finance'), self.stage_user('director')):
            view = self.whole(client)
            self.assertEqual((view['can_link'], view['ready'], view['manual'], view['blocked']), (False, [], [], []))
            self.assertEqual(self.close(view, client=client, line_ids=[line_id]).status_code, 403)
        admin = self.client.post(COMMIT, headers=self.h, json={'token': preview['token'], 'line_ids': [line_id],
                                                               'reason': REASON, 'confirm': True})
        self.assertEqual(admin.status_code, 403, admin.text)
        self.whole(self.requester, status=403)
        self.assertEqual(self.close(preview, confirm=False).status_code, 422)
        self.assertEqual(self.close(preview, reason='коротко').status_code, 422)
        self.assertEqual(self.close(preview, line_ids=[], pay_line_ids=[]).status_code, 422)
        self.assertEqual(self.close(preview, line_ids=[line_id, line_id]).status_code, 422)
        with unit() as s:
            self.assertIsNone(s.get(Ledger, entry_id).request_id)
        self.assertEqual(self.close(preview).status_code, 200)

    # ---------------------------------------------------------------- skipped and stuck lists
    def test_skipped_statement_and_request_waiting_for_the_operations_move(self):
        rid = self.approved_request()
        skipped, _, _ = self.statement_row(declared_totals_match=None)
        old = self.bank('Synthetic old bank', hidden=True)
        _, old_line, old_entry = self.statement_row(old)
        preview = self.whole()
        self.assertEqual(preview['ready'], [])
        self.assertEqual([(item['batch_id'], item['reason']) for item in preview['skipped']],
                         [(skipped, 'Итоги выписки не сходятся с банком: закройте её строки в самой выписке.')])
        stuck, = preview['stuck']
        self.assertEqual((stuck['request_id'], stuck['line_id'], stuck['ledger_id'], stuck['kind'], stuck['action']),
                         (rid, old_line, old_entry, 'posted', 'move_operations'))
        self.assertEqual((stuck['line_account_name'], stuck['request_account_name']), ('Synthetic old bank', 'Test bank'))
        director = self.whole(self.stage_user('director'))
        self.assertEqual([item['request_id'] for item in director['stuck']], [rid], 'the director sees what A will close')
        self.assertEqual(stuck['hint'], '')

    def test_old_card_debit_before_the_move_cutoff_is_not_sent_to_the_move(self):
        """The move (and a repeat) transfers only what is dated from its cutoff: an earlier debit stays on the old card."""
        rid = self.approved_request()
        old = self.bank('Synthetic old bank', hidden=True)
        _, old_line, _ = self.statement_row(old)
        day = date.fromisoformat(self.date)

        def record(cutoff):
            with unit(True) as s:
                key = move_key(self.company, old)
                value = json.dumps({'version': 1, 'source_id': old, 'target_id': self.acc, 'cutoff': str(cutoff),
                                    'account_numbers': [], 'runs': []})
                row = s.get(Setting, key)
                if row is None:
                    s.add(Setting(key=key, value=value))
                else:
                    row.value = value

        def stuck():
            item, = self.whole()['stuck']
            self.assertEqual((item['request_id'], item['line_id'], item['kind']), (rid, old_line, 'posted'))
            return item['action'], item['hint']

        self.assertEqual(stuck(), ('move_operations', ''), 'no move yet')
        record(day)
        self.assertEqual(stuck(), ('move_operations', ''), 'a debit on the cutoff day moves with a repeat move')
        record(day + timedelta(days=1))
        self.assertEqual(stuck(), ('before_cutoff', close_paid.BEFORE_CUTOFF))
        item, = self.whole(self.stage_user('director'))['stuck']
        self.assertEqual((item['action'], item['hint']), ('before_cutoff', close_paid.BEFORE_CUTOFF))

    # ---------------------------------------------------------------- bounded reads
    def preview_statements(self):
        statements = []

        def counter(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement.lstrip().split(None, 1)[0].upper())
        event.listen(engine, 'before_cursor_execute', counter)
        try:
            preview = self.whole()
        finally:
            event.remove(engine, 'before_cursor_execute', counter)
        return preview, statements

    def review_row(self, amount=4000, inn='300000098', opening=0):
        """A confirmed statement of the main bank with one debit still on review, written directly."""
        day = date.fromisoformat(self.date)
        self.serial = getattr(self, 'serial', 0) + 1
        fingerprint = sha256(f'synthetic close paid review {self.serial}'.encode()).hexdigest()
        with unit(True) as s:
            s.info["company_id"] = self.company
            admin = s.scalar(select(User).where(User.username == 'admin'))
            statement = BankStatementBatch(company_id=self.company, account_id=self.acc, created_by=admin.id,
                filename=f'synthetic-review-{self.serial}.xls', sha256=fingerprint, account_number='20200000000000000001',
                owner_name='Synthetic Company', owner_inn='300000001', currency='UZS', period_from=day, period_to=day,
                opening=opening, closing=opening - amount, debit_total=amount, credit_total=0, balance_matches=True,
                declared_totals_match=True, source_ready=True, status='committed', committed_at=now())
            s.add(statement); s.flush()
            s.add(BankStatementLine(company_id=self.company, batch_id=statement.id, account_id=self.acc, line=1, date=day,
                direction='out', amount=amount, document_number=f'REV{self.serial:03d}', correspondent_mfo='00014',
                correspondent_account='20200000000000000002', correspondent_name='Synthetic supplier',
                correspondent_inn=inn, purpose='Synthetic goods purchase', fingerprint=fingerprint, status='review',
                include_in_daily=True))
            return statement.id

    def test_preview_reads_are_bounded_and_write_nothing(self):
        """Posted debits (links) and debits on review (payments, each with its posting summary) of many statements."""
        self.statement_row()
        self.approved_request()
        self.approved_request('40', inn='300000098')
        counts, fillers = {}, 0
        for total in (2, 7):
            while fillers < total:
                self.statement_row(amount=4000, inn='300000098')
                self.review_row()
                fillers += 1
            preview, statements = self.preview_statements()
            self.assertEqual((preview['counts']['statements'], preview['counts']['ready'], len(preview['manual'])),
                             (2 * total + 1, 1, 2 * total))
            self.assertEqual(sorted({row['kind'] for row in preview['manual']}), ['link', 'match'])
            self.assertEqual([word for word in statements if word in ('INSERT', 'UPDATE', 'DELETE')], [])
            counts[total] = sum(word == 'SELECT' for word in statements)
        print('CLOSE_PAID_SELECTS', counts)
        self.assertEqual(counts[2], counts[7], 'one more statement adds no query')
        self.assertLess(counts[7], 80)

    def test_review_statement_summary_from_one_ledger_read_equals_the_ledger_scans(self):
        """The journal and the prefetched accounted lines give _posting_summary exactly its own figures."""
        from app.bank_account_move import _Journal, _flows
        from app.bank_statement_api import _line_data, _posting_summary
        from app.bank_statement_guard import accounted_line_ids
        from app.db import Account
        from app.services import day_start_balance
        day = date.fromisoformat(self.date)
        self.statement_row()
        with unit(True) as s:
            admin = s.scalar(select(User).where(User.username == 'admin'))
            s.add(Ledger(account_id=self.acc, category_id=self.cat, kind='out', amount=1500, date=day - timedelta(days=1),
                         counterparty='Synthetic supplier', reference='SYN-JOURNAL', note='Synthetic', creator_id=admin.id))
        with unit() as s:
            s.info['company_id'] = self.company
            opening = day_start_balance(s, s.get(Account, self.acc), day)
        batches = [self.review_row(), self.review_row(amount=2500, opening=opening)]
        with unit(True) as s:
            # The second statement reconciles: the posted 75.00 of the day and its own 25.00 still on review.
            s.get(BankStatementBatch, batches[1]).closing = opening - 7500 - 2500
        allowed = []
        with unit() as s:
            s.info['company_id'] = self.company
            account = s.get(Account, self.acc)
            journal = _Journal([account], _flows(s, [account.id]))
            for batch_id in batches:
                batch = s.get(BankStatementBatch, batch_id)
                lines = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == batch_id)))
                plain = _posting_summary(s, batch, lines, account, [_line_data(line) for line in lines], scope='result')
                fast = _posting_summary(s, batch, lines, account, [_line_data(line) for line in lines], scope='result',
                                        balances=journal, accounted=accounted_line_ids(s, lines, account))
                self.assertEqual(plain, fast)
                allowed.append(plain['partial_allowed'])
        self.assertEqual(allowed, [False, True])


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(ClosePaidTests(name) for name in ClosePaidTests.__dict__ if name.startswith('test_'))


if __name__ == '__main__':
    unittest.main()

"""2.41.4: the account balance and the end-of-day check sum one account's rows in the database.

Both helpers used to load the whole company ledger on every call; a statement posting calls them several times per
line, so a month statement reread every operation hundreds of times. The result must be exactly what the row loop
gave: the reference loops below are the previous code. All accounts, amounts and references are synthetic.
"""
import unittest
from datetime import date, timedelta

from fastapi import HTTPException
from sqlalchemy import event, select

import tests.test_site as base
from app.db import Account, Company, Ledger, User, engine, unit
from app.services import account_balance, money, validate_running_balance


def reference_balance(s, a, upto):
    """The previous account_balance: every visible ledger row, summed in Python."""
    if upto < a.opening_date:
        return 0
    balance = a.opening
    for t in s.scalars(select(Ledger).where(Ledger.date <= upto)):
        if t.account_id == a.id:
            balance += t.amount if t.kind == 'in' else -t.amount
        if t.to_account_id == a.id:
            balance += t.amount
    return balance


def reference_check(s, a):
    """The previous validate_running_balance: the first negative end of day, or None."""
    if a.allow_overdraft and a.kind == 'bank':
        return None
    flows = {}
    for t in s.scalars(select(Ledger).order_by(Ledger.date, Ledger.id)):
        if t.account_id == a.id:
            flows[t.date] = flows.get(t.date, 0) + (t.amount if t.kind == 'in' else -t.amount)
        if t.to_account_id == a.id:
            flows[t.date] = flows.get(t.date, 0) + t.amount
    bal = a.opening
    for d, change in sorted(flows.items()):
        bal += change
        if bal < 0:
            return f'Недостаточно средств на счёте «{a.name}» на {d}: {money(bal)} {a.currency}.'
    return None


def checked(s, a):
    try:
        validate_running_balance(s, a)
    except HTTPException as exc:
        return exc.detail
    return None


class LedgerBalanceSqlTests(base.SiteTests):
    def seed(self, history=0):
        day = date.fromisoformat(self.date)
        with unit(True) as s:
            user = s.scalar(select(User.id).where(User.username == 'admin'))
            foreign = s.scalar(select(Company.id).where(Company.code == 'ZUMA'))
            specs = [('bank', 'bank', 10_000, self.company, day - timedelta(days=10), False),
                     ('overdraft', 'bank', 0, self.company, day - timedelta(days=10), True),
                     ('cash', 'cash', 500, self.company, day - timedelta(days=10), False),
                     ('late', 'cash', 900, self.company, day - timedelta(days=2), False),
                     ('dips', 'cash', 100, self.company, day - timedelta(days=10), False),
                     ('history', 'cash', 10 ** 9, self.company, day - timedelta(days=400), False),
                     ('foreign', 'bank', 90_000, foreign, day - timedelta(days=10), False)]
            ids = {}
            for name, kind, opening, company, opened, overdraft in specs:
                a = Account(company_id=company, name='Synthetic ' + name, kind=kind, currency='UZS', opening=opening,
                            opening_date=opened, allow_overdraft=overdraft, created_by=user)
                s.add(a)
                s.flush()
                ids[name] = a.id

            def entry(name, kind, value, ref, target=None, when=day, reversal=None):
                t = Ledger(account_id=ids[name], to_account_id=ids[target] if target else None, kind=kind, amount=value,
                           date=when, reference=ref, creator_id=user, reversal_of=reversal)
                s.add(t)
                s.flush()
                return t.id

            entry('bank', 'in', 1_000, 'SYN-IN', when=day - timedelta(days=5))
            entry('bank', 'out', 300, 'SYN-OUT', when=day - timedelta(days=4))
            entry('bank', 'transfer', 200, 'SYN-TR-OUT', 'cash', when=day - timedelta(days=3))
            entry('cash', 'transfer', 50, 'SYN-TR-BACK', 'bank', when=day - timedelta(days=3))
            original = entry('bank', 'out', 70, 'SYN-REVERSED', when=day - timedelta(days=2))
            entry('bank', 'in', 70, 'SYN-REVERSAL', reversal=original, when=day - timedelta(days=1))
            entry('bank', 'transfer', 40, 'SYN-SELF', 'bank', when=day - timedelta(days=1))  # legacy row: nets to zero
            entry('bank', 'in', 500, 'SYN-FUTURE', when=day + timedelta(days=1))
            entry('late', 'out', 100, 'SYN-LATE', when=day - timedelta(days=1))
            entry('overdraft', 'out', 5_000, 'SYN-OVERDRAFT', when=day - timedelta(days=6))
            # «dips» goes below zero for one day and comes back: the check names the first negative day.
            entry('dips', 'out', 150, 'SYN-DIP', when=day - timedelta(days=6))
            entry('dips', 'in', 400, 'SYN-BACK', when=day - timedelta(days=5))
            entry('foreign', 'in', 12_345, 'SYN-FOREIGN')
            # A malformed legacy cross-company transfer must not leak into the chosen company's balance.
            entry('foreign', 'transfer', 777, 'SYN-FOREIGN-LEGACY', 'bank', when=day - timedelta(days=2))
            for n in range(history):
                entry('history', 'in' if n % 2 else 'out', 100 + n, f'SYN-H-{n}', when=day - timedelta(days=30 + n % 300))
        return ids, foreign

    def days(self):
        day = date.fromisoformat(self.date)
        return [day + timedelta(days=offset) for offset in range(-12, 3)]

    def test_balance_and_check_equal_the_previous_row_loop_in_and_out_of_company_scope(self):
        ids, foreign = self.seed()
        for company in (self.company, foreign, None):
            with unit() as s:
                if company is not None:
                    s.info['company_id'] = company
                accounts = list(s.scalars(select(Account).where(Account.id.in_(ids.values()))))
                self.assertTrue(accounts)
                for a in accounts:
                    for upto in self.days():
                        self.assertEqual(account_balance(s, a, upto), reference_balance(s, a, upto), (company, a.name, upto))
                    self.assertEqual(checked(s, a), reference_check(s, a), (company, a.name))
        with unit() as s:
            s.info['company_id'] = self.company
            day = date.fromisoformat(self.date)
            bank, dips = s.get(Account, ids['bank']), s.get(Account, ids['dips'])
            # 10 000 + 1 000 − 300 − 200 + 50 − 70 + 70 (self-transfer nets to zero; the foreign row is out of scope).
            self.assertEqual(account_balance(s, bank, day), 10_550)
            self.assertEqual(account_balance(s, bank, day + timedelta(days=1)), 11_050)
            self.assertEqual(account_balance(s, s.get(Account, ids['late']), day - timedelta(days=3)), 0)
            self.assertEqual(checked(s, dips), f'Недостаточно средств на счёте «Synthetic dips» на '
                                               f'{day - timedelta(days=6)}: -0.50 UZS.')
            self.assertIsNone(checked(s, s.get(Account, ids['overdraft'])))
            self.assertIsNone(checked(s, bank))

    def test_unflushed_changes_are_counted_as_before(self):
        ids, _ = self.seed()
        day = date.fromisoformat(self.date)
        with unit(True) as s:
            s.info['company_id'] = self.company
            bank, cash = s.get(Account, ids['bank']), s.get(Account, ids['cash'])
            row = s.scalar(select(Ledger).where(Ledger.reference == 'SYN-OUT'))
            row.account_id = cash.id  # moved in memory, not flushed yet
            s.add(Ledger(account_id=bank.id, kind='out', amount=20_000, date=day, reference='SYN-NEW', creator_id=1))
            self.assertEqual(account_balance(s, bank, day), reference_balance(s, bank, day))
            self.assertEqual(account_balance(s, cash, day), reference_balance(s, cash, day))
            self.assertEqual(checked(s, bank), reference_check(s, bank))
            self.assertIsNotNone(checked(s, bank))
            s.rollback()

    def test_one_statement_and_no_ledger_rows_loaded_whatever_the_history(self):
        ids, _ = self.seed(history=1_500)
        day = date.fromisoformat(self.date)
        with unit() as s:
            s.info['company_id'] = self.company
            bank = s.get(Account, ids['bank'])
            statements = []

            def counter(conn, cursor, statement, parameters, context, executemany):
                statements.append(statement)
            event.listen(engine, 'before_cursor_execute', counter)
            try:
                balance = account_balance(s, bank, day)
                validate_running_balance(s, bank)
            finally:
                event.remove(engine, 'before_cursor_execute', counter)
            self.assertEqual(len(statements), 2, statements)
            self.assertFalse([obj for obj in s.identity_map.values() if isinstance(obj, Ledger)],
                             'no ledger row is loaded into the session')
            self.assertEqual(balance, reference_balance(s, bank, day))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(LedgerBalanceSqlTests(name) for name in LedgerBalanceSqlTests.__dict__
                              if name.startswith('test_'))


def tearDownModule():
    base.tearDownModule()

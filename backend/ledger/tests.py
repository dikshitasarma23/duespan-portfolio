from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from threading import Barrier
from uuid import uuid4

from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.test import TransactionTestCase

from ledger.models import Account, Journal, JournalLine
from ledger.posting import post_opening_balance
from origination.models import Scope


@contextmanager
def runtime_role():
    with connection.cursor() as cursor:
        cursor.execute("SET ROLE duespan_runtime")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET ROLE")


class PostgreSQLPostingTests(TransactionTestCase):
    def setUp(self):
        self.assertEqual(connection.vendor, "postgresql")
        self.scope = Scope.objects.create(code="ledger-test")
        self.cash = Account.objects.create(scope=self.scope, code="simulated-cash")
        self.equity = Account.objects.create(scope=self.scope, code="opening-equity")
        self.posting = {
            "scope_id": self.scope.pk, "origin_id": uuid4(),
            "effective_date": date(2026, 12, 2), "amount_paise": 12_500,
        }

    def direct_header(self):
        return Journal.objects.create(scope=self.scope, origin_id=uuid4(), effective_date=date(2026, 12, 2),
                                      economic_reference=f"test:{uuid4()}")

    def direct_line(self, journal, account, number, side, amount):
        return JournalLine.objects.create(journal=journal, account=account, number=number, side=side,
                                          amount_paise=amount)

    def test_valid_opening_from_migration_role(self):
        journal_id = post_opening_balance(**self.posting)
        lines = list(JournalLine.objects.filter(journal_id=journal_id)
                     .order_by("number").values_list("side", "amount_paise"))
        self.assertEqual(lines, [("D", 12_500), ("C", 12_500)])

    def test_runtime_cannot_seed_opening_cash(self):
        with runtime_role(), self.assertRaises(DatabaseError) as error:
            post_opening_balance(**self.posting)
        self.assertEqual(error.exception.__cause__.sqlstate, "42501")
        self.assertFalse(Journal.objects.exists())

    def test_invalid_headers_are_rejected_at_commit(self):
        scenarios = [[], [("D", 100)], [("D", 100), ("C", 99)]]
        for rows in scenarios:
            with self.subTest(rows=rows):
                with self.assertRaisesMessage(IntegrityError, "Journal must balance"):
                    with transaction.atomic():
                        journal = self.direct_header()
                        for index, (side, amount) in enumerate(rows, 1):
                            account = self.cash if side == "D" else self.equity
                            self.direct_line(journal, account, index, side, amount)
                        self.assertTrue(Journal.objects.filter(pk=journal.pk).exists())
                self.assertFalse(Journal.objects.exists())
                self.assertFalse(JournalLine.objects.exists())

    def test_rejects_invalid_lines_scope_and_single_account(self):
        other_account = Account.objects.create(scope=Scope.objects.create(code="other-scope"), code="simulated-cash")
        for account, credit in [(self.equity, 0), (other_account, 100), (self.cash, 100)]:
            with self.subTest(account=account.pk, credit=credit):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        journal = self.direct_header()
                        self.direct_line(journal, self.cash, 1, "D", 100)
                        self.direct_line(journal, account, 2, "C", credit)
        self.assertFalse(Journal.objects.exists())

    def test_runtime_cannot_mutate_or_extend_posted_history(self):
        journal_id = post_opening_balance(**self.posting)
        statements = [
            "DELETE FROM ledger_journal",
            "UPDATE ledger_journalline SET amount_paise = 1",
            "TRUNCATE ledger_journalline",
            "INSERT INTO ledger_journalline (journal_id, account_id, number, side, amount_paise)"
            " SELECT journal_id, account_id, 3, side, amount_paise FROM ledger_journalline WHERE number = 1",
        ]
        with runtime_role():
            for statement in statements:
                with self.subTest(statement=statement), self.assertRaises(DatabaseError):
                    with connection.cursor() as cursor:
                        cursor.execute(statement)
        with self.assertRaisesMessage(IntegrityError, "outside the posting boundary"):
            self.direct_line(Journal.objects.get(pk=journal_id), self.cash, 3, "D", 1)
        self.assertEqual(JournalLine.objects.count(), 2)

    def test_duplicate_opening_and_rollback(self):
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                post_opening_balance(**self.posting)
                raise RuntimeError("injected later failure")
        self.assertFalse(Journal.objects.exists())
        self.assertFalse(JournalLine.objects.exists())
        post_opening_balance(**self.posting)
        with self.assertRaises(IntegrityError) as error:
            post_opening_balance(**self.posting)
        self.assertEqual(error.exception.__cause__.sqlstate, "23505")
        self.assertEqual(Journal.objects.count(), 1)
        self.assertEqual(JournalLine.objects.count(), 2)

    def test_rejects_non_integer_paise(self):
        for value in (True, 1.0, "100", 0, -1, 9_007_199_254_740_992):
            with self.subTest(value=value), self.assertRaises(ValueError):
                post_opening_balance(**{**self.posting, "amount_paise": value})
        self.assertFalse(Journal.objects.exists())

    def test_racing_postings_use_independent_postgresql_sessions(self):
        start = Barrier(2, timeout=10)

        def post():
            session = connections["default"]
            try:
                with session.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    pid = cursor.fetchone()[0]
                start.wait()
                try:
                    post_opening_balance(**self.posting)
                    return pid, "committed"
                except IntegrityError as error:
                    return pid, error.__cause__.sqlstate
            finally:
                session.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(post) for _ in range(2)]
            results = [job.result(timeout=20) for job in jobs]
        self.assertEqual(len({pid for pid, _ in results}), 2)
        self.assertCountEqual([status for _, status in results], ["committed", "23505"])
        self.assertEqual(Journal.objects.count(), 1)
        self.assertCountEqual(
            JournalLine.objects.values_list("side", "amount_paise"), [("D", 12_500), ("C", 12_500)],
        )
        print(f"Ledger race: PostgreSQL PIDs {[pid for pid, _ in results]}, one commit and one SQLSTATE 23505.")

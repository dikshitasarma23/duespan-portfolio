from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from ledger.models import Journal
from origination.commands import CommandError
from origination.models import AuditEvent, Loan, Scope
from settlement import rail, worker
from settlement.intent import disburse
from settlement.management.commands.seed_m3 import seed_scope
from settlement.models import (
    Attestation, IntentReceipt, Operation, ReconciliationException, ReconciliationMatch, ReconciliationRun,
    StatementMovement,
)
from settlement.reconciliation import compare, reconcile, service_loan
from settlement.servicing import balance, receipt_record
from settlement import tests as funding_tests


class RepaymentTests(TransactionTestCase):
    databases = {"default", "rail"}
    actor = funding_tests.DisbursementTests.actor
    accepted_loan = funding_tests.DisbursementTests.accepted_loan
    funding_intent = funding_tests.DisbursementTests.intent
    run_worker = funding_tests.DisbursementTests.run_worker
    worker_env = funding_tests.DisbursementTests.worker_env
    kill_worker = funding_tests.DisbursementTests.kill_worker

    def setUp(self):
        self.past = timezone.now() - timedelta(days=110)
        with patch("django.utils.timezone.now", return_value=self.past), patch(
            "origination.commands.clock_now", return_value=self.past,
        ):
            funding_tests.DisbursementTests.setUp(self)
            self.funding_intent()
            self.run_worker()
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.state, "active")
        self.auditor = self.actor("auditor")

    def repay(self, amount=12345, *, key=None, actor=None, revision=None, seal=False):
        return disburse(actor=(actor or self.borrower).pk, loan_id=self.loan.pk,
                        data={"amount_paise": amount, "currency": "INR",
                              "expected_revision": self.loan.revision if revision is None else revision},
                        key=str(key or uuid4()), correlation_id=uuid4(), command="repay", seal=seal)

    def pay(self, amount):
        _, payload = self.repay(amount)
        operation = Operation.objects.get(pk=payload["operation_id"])
        self.run_worker()
        operation.refresh_from_db()
        self.loan.refresh_from_db()
        self.assertEqual(operation.status, "confirmed")
        return operation

    def reconcile(self):
        with funding_tests.as_worker():
            return reconcile(self.scope.pk)

    def close(self, cutoff):
        with funding_tests.as_worker():
            return service_loan(self.loan.pk, cutoff)

    def client_for(self, user):
        client = APIClient()
        client.force_login(user)
        return client

    def test_m4_allocation_receipts_and_paid_balances(self):
        first = self.pay(12345)
        self.assertEqual(receipt_record(first)["allocations"], [
            {"installment_number": 1, "principal_paise": 345, "interest_paise": 12000},
        ])
        second = self.pay(500000)
        self.assertEqual(receipt_record(second)["allocations"], [
            {"installment_number": 1, "principal_paise": 395682, "interest_paise": 0},
            {"installment_number": 2, "principal_paise": 96278, "interest_paise": 8040},
        ])
        self.assertEqual(balance(self.loan, "loan-" + self.loan.pk.hex), 707695)
        self.assertEqual(balance(self.loan, "int-" + self.loan.pk.hex), 4040)
        self.assertEqual(Journal.objects.filter(origin_id=self.loan.pk, economic_reference__startswith="interest:").count(), 3)
        self.assertEqual(list(first.journal.lines.values_list("side", "amount_paise")), [("D", 12345), ("C", 345), ("C", 12000)])
        owner = self.client_for(self.borrower)
        result = owner.get(f"/api/v1/loans/{self.loan.pk}").json()
        self.assertEqual((result["principal_outstanding_paise"], result["current_due_paise"]), (707695, 711735))
        self.assertEqual(result["overdue_paise"], 711735)
        self.assertEqual(owner.get(f"/api/v1/loans/{self.loan.pk}/receipts/{first.pk}").status_code, 200)
        other = self.client_for(self.actor("borrower"))
        self.assertEqual(other.get(f"/api/v1/loans/{self.loan.pk}/receipts/{first.pk}").status_code, 404)

    def test_m4_seal_replay_and_conflicting_command(self):
        empty = uuid4()
        self.assertEqual(self.repay(key=empty, seal=True)[1]["state"], "sealed_without_effect")
        with self.assertRaises(CommandError) as sealed:
            self.repay(key=empty)
        self.assertEqual(sealed.exception.code, "SEALED_WITHOUT_EFFECT")
        key = uuid4()
        status, result = self.repay(key=key)
        self.assertEqual(status, 202)
        self.assertEqual(self.repay(key=key)[1], result)
        with self.assertRaises(CommandError) as conflict:
            self.repay(12346, key=key)
        self.assertEqual(conflict.exception.code, "IDEMPOTENCY_CONFLICT")
        self.assertEqual(Operation.objects.filter(loan=self.loan, kind="repayment").count(), 1)
        self.assertEqual(IntentReceipt.objects.filter(operation_id=result["operation_id"]).count(), 1)
        loan = self.client_for(self.borrower).get(f"/api/v1/loans/{self.loan.pk}").json()
        self.assertFalse(loan["receipt_links"])
        self.assertEqual(loan["principal_outstanding_paise"], 1_200_000)

    def test_m4_declines_overpayment_and_unauthorized_action(self):
        for amount, actor, code in [(1_224_081, self.borrower, "AMOUNT_EXCEEDS_DUE"),
                                    (123, self.auditor, "FORBIDDEN"), (123, self.actor("borrower"), "NOT_FOUND")]:
            with self.assertRaises(CommandError) as failure:
                self.repay(amount, actor=actor)
            self.assertEqual(failure.exception.code, code)
        self.assertFalse(Operation.objects.filter(kind="repayment").exists())

    def test_m4_web_role_can_authorize_but_cannot_close(self):
        new_loan = self.accepted_loan()
        with connection.cursor() as cursor:
            cursor.execute("SET ROLE duespan_runtime")
            try:
                self.assertEqual(self.funding_intent(loan=new_loan)[0], 202)
                self.assertEqual(self.repay()[0], 202)
                with self.assertRaises(DatabaseError), transaction.atomic():
                    cursor.execute("SELECT public.duespan_can_close(%s,1)", [self.loan.pk])
            finally:
                cursor.execute("RESET ROLE")
        self.assertEqual(Operation.objects.filter(status="pending").count(), 2)

    def test_m4_concurrent_keys_get_single_hold(self):
        barrier = Barrier(2)

        def race():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    pid = cursor.fetchone()[0]
                barrier.wait(timeout=10)
                try:
                    return pid, self.repay()[0]
                except CommandError as problem:
                    return pid, problem.status
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(race) for _ in range(2)]
            results = [future.result(timeout=20) for future in futures]
        self.assertEqual(len({pid for pid, _ in results}), 2)
        self.assertEqual(sorted(status for _, status in results), [202, 409])
        self.assertEqual(Operation.objects.filter(kind="repayment").count(), 1)
        print(f"M4 concurrent repayment: {results}")

    def test_m4_application_rollback_and_statement_recovery(self):
        _, accepted = self.repay()
        operation = Operation.objects.get(pk=accepted["operation_id"])
        with patch("settlement.worker.audit", side_effect=DatabaseError("Synthetic rollback")):
            with self.assertRaises(DatabaseError):
                self.run_worker()
        self.assertEqual(rail.lookup_v1(operation.pk).status, "confirmed")
        self.assertFalse(Journal.objects.filter(origin_id=operation.pk).exists())
        operation.refresh_from_db()
        self.assertEqual(operation.status, "pending")
        run = self.reconcile()
        self.assertTrue(run.complete)
        self.assertEqual(run.totals["matched"], 2)
        operation.refresh_from_db()
        self.assertTrue(operation.recovered)
        self.assertEqual(Operation.objects.filter(pk=operation.pk, status="confirmed").count(), 1)
        self.assertEqual(Journal.objects.filter(origin_id=operation.pk).count(), 1)
        self.assertEqual(len(rail.statement_v1(self.scope.pk)["entries"]), 2)

    def test_m4_actual_process_crash_recovers_original_repayment(self):
        _, accepted = self.repay()
        operation = Operation.objects.get(pk=accepted["operation_id"])
        self.kill_worker(operation, after_commit=True)
        self.assertEqual(rail.lookup_v1(operation.pk).status, "confirmed")
        self.assertFalse(Journal.objects.filter(origin_id=operation.pk).exists())
        import subprocess
        import sys
        import time
        started = monotonic()
        with subprocess.Popen([sys.executable, "manage.py", "settlement_worker"], env=self.worker_env()) as process:
            try:
                while monotonic() - started < 60:
                    operation.refresh_from_db()
                    if operation.status == "confirmed":
                        break
                    self.assertIsNone(process.poll())
                    time.sleep(0.25)
                elapsed = monotonic() - started
                self.assertLess(elapsed, 60)
                self.assertEqual(operation.status, "confirmed")
                self.assertTrue(operation.recovered)
                self.assertEqual(Journal.objects.filter(origin_id=operation.pk).count(), 1)
                self.assertEqual(len(rail.statement_v1(self.scope.pk)["entries"]), 2)
                print(f"M4 repayment restart recovery: {elapsed:.3f} seconds, operation {operation.pk}")
            finally:
                process.terminate()
                process.wait(timeout=10)

    def test_m4_complete_cutoff_gate_and_late_evidence(self):
        funding_only = self.reconcile()
        self.assertFalse(self.close(funding_only.cutoff_position))
        payment = self.pay(1_224_080)
        self.assertFalse(self.close(funding_only.cutoff_position))
        expected_cutoff = payment.rail_position
        ReconciliationRun.objects.create(scope=self.scope, cutoff_position=expected_cutoff, updated_at=timezone.now())
        self.assertFalse(self.close(expected_cutoff))
        run = self.reconcile()
        self.assertEqual(run.totals["matched"], 2)
        self.assertEqual(ReconciliationMatch.objects.count(), 2)
        self.assertTrue(self.close(run.cutoff_position))
        self.assertFalse(self.close(run.cutoff_position))
        self.loan.refresh_from_db()
        self.assertEqual((self.loan.state, self.loan.closed_cutoff), ("closed", expected_cutoff))
        self.assertEqual(balance(self.loan, "loan-" + self.loan.pk.hex), 0)
        self.assertEqual(balance(self.loan, "int-" + self.loan.pk.hex), 0)
        movement = rail.lookup_v1(payment.pk).movement
        with funding_tests.as_worker():
            self.assertEqual(compare(run, replace(movement, amount_paise=movement.amount_paise + 1)), "duplicates")
        self.assertTrue(ReconciliationException.objects.filter(loan=self.loan, kind="duplicate_evidence").exists())
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.state, "closed")
        self.assertEqual(AuditEvent.objects.filter(action="close_loan").count(), 1)

    def test_m4_orphan_suspense_attestation_and_scoped_audit(self):
        orphan = rail.Transfer(uuid4(), self.scope.pk, self.loan.rail_account_ref, rail.lender_account(self.scope.pk),
                               701, timezone.now(), direction="inbound")
        movement = rail.submit_v1(orphan).movement
        self.pay(1_224_080)
        run = self.reconcile()
        self.assertEqual(run.totals["unmatched"], 1)
        self.assertEqual(self.reconcile().pk, run.pk)
        suspense = Journal.objects.get(economic_reference=f"cash:{movement.reference}")
        self.assertEqual(suspense.lines.get(side="C").account.code, "unapplied-receipts")
        issue = ReconciliationException.objects.get(kind="inbound_orphan")
        body = {"action": "attest", "reason": "Synthetic investigation", "expected_revision": 0,
                "evidence_ref": issue.evidence_ref}
        path = f"/api/v1/reconciliation/exceptions/{issue.pk}/attestations"
        key = str(uuid4())
        auditor = self.client_for(self.auditor)
        outside = self.client_for(self.actor("auditor", Scope.objects.create(code="external-auditor")))
        self.assertEqual(auditor.post(path, body, format="json", HTTP_IDEMPOTENCY_KEY=key).status_code, 403)
        self.assertEqual(auditor.get(f"/api/v1/audit/journals/{suspense.pk}").status_code, 200)
        self.assertEqual(auditor.post(f"/api/v1/audit/journals/{suspense.pk}", {}, format="json").status_code, 405)
        self.assertEqual(outside.get(f"/api/v1/audit/journals/{suspense.pk}").status_code, 404)
        operator = self.client_for(self.operator)
        self.assertEqual(operator.post(path, body, format="json", HTTP_IDEMPOTENCY_KEY=key).status_code, 201)
        self.assertEqual(operator.post(path, body, format="json", HTTP_IDEMPOTENCY_KEY=key).status_code, 201)
        self.assertEqual(Attestation.objects.count(), 1)
        self.assertFalse(self.close(run.cutoff_position))

    def test_m4_scope_only_exception_and_attestation_are_audited(self):
        borrower_without_loan = self.actor("borrower").borrowerprofile
        seed_scope(self.scope)
        orphan = rail.Transfer(uuid4(), self.scope.pk, borrower_without_loan.rail_account_ref,
                               rail.lender_account(self.scope.pk), 701, timezone.now(), direction="inbound")
        self.assertEqual(rail.submit_v1(orphan).status, "confirmed")
        self.reconcile()
        issue = ReconciliationException.objects.get(kind="inbound_orphan")
        self.assertIsNone(issue.loan_id)
        operator = self.client_for(self.operator)
        auditor = self.client_for(self.auditor)
        outside = self.client_for(self.actor("auditor", Scope.objects.create(code="external-orphan-auditor")))
        path = f"/api/v1/reconciliation/exceptions/{issue.pk}/attestations"
        body = {"action": "attest", "reason": "Synthetic investigation", "expected_revision": 0,
                "evidence_ref": issue.evidence_ref}
        key = str(uuid4())
        for _ in range(2):
            self.assertEqual(operator.post(path, body, format="json", HTTP_IDEMPOTENCY_KEY=key).status_code, 201)
        self.reconcile()
        audit_path = "/api/v1/audit/events"
        filters = {"target": str(issue.pk)}
        items = auditor.get(audit_path, filters).json()["items"]
        self.assertEqual(len(items), 2)
        self.assertCountEqual([item["action"] for item in items], ["attest", "reconciliation_exception"])
        for item in items:
            self.assertEqual(item["target_type"], "recon_exception")
            self.assertEqual(item["target_id"], str(issue.pk))
        attested = next(item for item in items if item["action"] == "attest")
        self.assertEqual(attested["references"]["attestation_id"], str(Attestation.objects.get().pk))
        self.assertEqual(outside.get(audit_path, filters).json()["items"], [])

    def test_m4_sql_denies_ungated_close_and_reservation_edit(self):
        _, accepted = self.repay()
        operation = Operation.objects.get(pk=accepted["operation_id"])
        with funding_tests.as_worker():
            with self.assertRaises(DatabaseError), transaction.atomic():
                Loan.objects.filter(pk=self.loan.pk).update(state="closed", closed_at=timezone.now(), closed_cutoff=1)
        with self.assertRaises(DatabaseError), transaction.atomic():
            operation.parts.update(principal_paise=1)

    def test_m4_interrupted_statement_never_certifies_cutoff(self):
        self.pay(12345)
        read = rail.statement_v1

        def first_page_only(scope, **kwargs):
            if kwargs.get("after_position"):
                raise DatabaseError("Synthetic interruption after first page.")
            return read(scope, limit=1, **kwargs)

        with patch("settlement.reconciliation.rail.statement_v1", side_effect=first_page_only):
            with self.assertRaises(DatabaseError):
                self.reconcile()
        run = ReconciliationRun.objects.get(scope=self.scope, cutoff_position=2)
        self.assertFalse(run.complete)
        self.assertEqual(run.totals, {"staged_through": 1})
        self.assertEqual(StatementMovement.objects.filter(scope=self.scope).count(), 1)
        self.assertEqual(ReconciliationMatch.objects.count(), 0)
        self.assertFalse(self.close(run.cutoff_position))
        self.assertTrue(self.reconcile().complete)

    def test_m4_verified_suspense_applies_once_after_local_error(self):
        _, accepted = self.repay()
        operation = Operation.objects.get(pk=accepted["operation_id"])
        movement = rail.submit_v1(worker.transfer_for(operation)).movement
        with patch("settlement.reconciliation.apply_outcome", side_effect=DatabaseError("Synthetic unavailable posting")):
            run = self.reconcile()
        issue = ReconciliationException.objects.get(kind="unapplied", operation=operation)
        self.assertEqual(issue.status, "open")
        self.assertEqual(Journal.objects.get(economic_reference=f"cash:{movement.reference}").lines.get(side="C")
                         .account.code, "unapplied-receipts")
        self.assertEqual(self.reconcile().pk, run.pk)
        issue.refresh_from_db()
        self.assertEqual(issue.status, "resolved")
        operation.refresh_from_db()
        self.assertEqual(operation.journal.economic_reference, f"apply_suspense:{movement.reference}")
        self.assertEqual(Journal.objects.filter(origin_id=operation.pk).count(), 2)
        self.assertEqual(operation.journal.lines.get(side="D").account.code, "unapplied-receipts")

    def test_m4_concurrent_closure_and_repayment_preserve_zero_balance(self):
        self.pay(1_224_080)
        cutoff = self.reconcile().cutoff_position
        barrier = Barrier(2)

        def compete(close):
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    pid = cursor.fetchone()[0]
                barrier.wait(timeout=10)
                try:
                    result = self.close(cutoff) if close else self.repay(1)[0]
                except CommandError as problem:
                    result = problem.code
                return pid, result
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            closing, repayment = pool.submit(compete, True), pool.submit(compete, False)
            outcomes = closing.result(timeout=20), repayment.result(timeout=20)
        self.assertNotEqual(outcomes[0][0], outcomes[1][0])
        self.assertIs(outcomes[0][1], True)
        self.assertIn(outcomes[1][1], {"AMOUNT_EXCEEDS_DUE", "STATE_CONFLICT", "STALE_REVISION"})
        self.assertEqual(Operation.objects.filter(kind="repayment").count(), 1)
        print(f"M4 closure versus repayment: {outcomes}")

    def test_m4_sql_rejects_cash_booking_without_applied_operation(self):
        _, accepted = self.repay()
        operation = Operation.objects.get(pk=accepted["operation_id"])
        movement = rail.submit_v1(worker.transfer_for(operation)).movement
        from settlement.servicing import post_repayment
        with self.assertRaises(DatabaseError), funding_tests.as_worker(), transaction.atomic():
            post_repayment(operation, movement)
        self.assertFalse(Journal.objects.filter(origin_id=operation.pk).exists())

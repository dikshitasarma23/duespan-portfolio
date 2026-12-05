import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from select import select
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from ledger.models import Journal
from origination.commands import CommandError, execute
from origination.models import (
    AccessGrant, Application, AuditEvent, BorrowerProfile, Loan, PolicyVersion, ProductVersion, Scope,
)
from settlement import rail, worker
from settlement.intent import disburse
from settlement.management.commands.seed_m3 import seed_scope
from settlement.models import Installment, IntentReceipt, Operation, WorkItem
from settlement.schedule import installments_for


@contextmanager
def as_worker():
    with connection.cursor() as cursor:
        cursor.execute("SET ROLE duespan_worker")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET ROLE")


class DisbursementTests(TransactionTestCase):
    databases = {"default", "rail"}

    def actor(self, role, scope=None):
        user = get_user_model().objects.create(username=str(uuid4()))
        AccessGrant.objects.create(user=user, role=role, scope=scope or self.scope)
        if role == "borrower":
            BorrowerProfile.objects.create(user=user, scope=scope or self.scope, display_name="Synthetic borrower")
        return user

    def setUp(self):
        ProductVersion.objects.get_or_create(version=1, defaults={
            "min_principal_paise": 100_000, "max_principal_paise": 5_000_000, "annual_rate_bps": 1200,
            "term": 3, "fee_paise": 0,
        })
        PolicyVersion.objects.get_or_create(version=1, defaults={
            "engine_version": 1, "recommended_max_percent": 35, "eligible_max_percent": 50,
        })
        self.scope = Scope.objects.create(code=str(uuid4()))
        self.borrower = self.actor("borrower")
        self.reviewer = self.actor("reviewer")
        self.operator = self.actor("operations")
        self.loan = self.accepted_loan()
        seed_scope(self.scope)

    def accepted_loan(self):
        def command(actor, name, payload, target=None):
            return execute(command=name, actor_id=actor.pk, target_id=target, data=payload,
                           key=str(uuid4()), correlation_id=uuid4())[1]
        draft = {"requested_principal_paise": 1_200_000, "monthly_income_paise": 5_000_000,
                 "monthly_obligations_paise": 300_000}
        target = command(self.borrower, "create_application", {"draft": draft})["target_id"]
        command(self.borrower, "submit", {"expected_revision": 0}, target)
        command(self.reviewer, "claim", {"expected_revision": 1}, target)
        case = Application.objects.get(pk=target)
        command(self.reviewer, "decide", {"expected_revision": 2, "submission_id": str(case.current_submission_id),
                                          "decision": "approve", "reason": "Synthetic test"}, target)
        case.refresh_from_db()
        result = command(self.borrower, "accept_offer", {"expected_revision": 3,
                         "offer_id": str(case.current_offer_id), "terms_version": 1}, target)
        return Loan.objects.get(pk=result["linked_id"])

    def intent(self, key=None, actor=None, revision=0, loan=None, seal=False):
        return disburse(actor=(actor or self.operator).pk, loan_id=(loan or self.loan).pk,
                        data={"expected_revision": revision}, key=str(key or uuid4()),
                        correlation_id=uuid4(), seal=seal)

    def queued(self):
        self.intent()
        return Operation.objects.get(loan=self.loan)

    def run_worker(self):
        with as_worker():
            return worker.run_once()

    def loan_state(self):
        self.loan.refresh_from_db()
        return self.loan.state

    def assert_booked(self, operation):
        operation.refresh_from_db()
        self.assertEqual(operation.status, "confirmed")
        self.assertEqual(self.loan_state(), "active")
        journal = Journal.objects.get(economic_reference=f"fund:{self.loan.pk}")
        self.assertEqual(journal.origin_id, operation.pk)
        self.assertEqual(list(journal.lines.order_by("number").values_list("side", "amount_paise", "account__code")), [
            ("D", 1_200_000, "loan-" + self.loan.pk.hex), ("C", 1_200_000, "simulated-cash"),
        ])
        schedule = list(Installment.objects.filter(loan=self.loan).order_by("number")
                        .values_list("principal_paise", "interest_paise"))
        self.assertEqual(schedule, [(396027, 12000), (399987, 8040), (403986, 4040)])
        self.assertEqual(AuditEvent.objects.filter(application_id=self.loan.application_id,
                                                   action="settlement_outcome").count(), 1)

    def test_intent_replay_seal_and_role_scope(self):
        other = self.actor("operations", Scope.objects.create(code="other"))
        with self.assertRaises(CommandError) as outside:
            self.intent(actor=other)
        self.assertEqual(outside.exception.status, 404)
        with self.assertRaises(CommandError) as role:
            self.intent(actor=self.borrower)
        self.assertEqual(role.exception.status, 403)
        closed_key = uuid4()
        self.assertEqual(self.intent(closed_key, seal=True)[1]["state"], "sealed_without_effect")
        with self.assertRaises(CommandError) as closed:
            self.intent(closed_key)
        self.assertEqual(closed.exception.code, "SEALED_WITHOUT_EFFECT")
        key = uuid4()
        status, created = self.intent(key)
        self.assertEqual(status, 202)
        self.assertEqual(self.intent(key)[1], created)
        self.assertEqual(self.intent(key, seal=True)[1]["operation_id"], created["operation_id"])
        with self.assertRaises(CommandError) as changed:
            self.intent(key, revision=1)
        self.assertEqual(changed.exception.code, "IDEMPOTENCY_CONFLICT")
        with self.assertRaises(CommandError):
            self.intent(revision=1)
        self.assertEqual(Operation.objects.count(), 1)
        self.assertEqual(WorkItem.objects.count(), 1)
        self.assertEqual(self.loan_state(), "disbursement_pending")

    def test_api_status_projection_redaction_csrf_and_activation(self):
        staff = APIClient(enforce_csrf_checks=True)
        staff.force_login(self.operator)
        path = f"/api/v1/loans/{self.loan.pk}/disbursements"
        headers = {"HTTP_IDEMPOTENCY_KEY": str(uuid4()), "HTTP_ORIGIN": "https://localhost:8443"}
        self.assertEqual(staff.post(path, {"expected_revision": 0}, format="json", secure=True, **headers).status_code, 403)
        session = staff.get("/api/v1/session", secure=True).json()
        headers["HTTP_X_CSRFTOKEN"] = session["csrf_token"]
        response = staff.post(path, {"expected_revision": 0}, format="json", secure=True,
                              HTTP_HOST="localhost:8443", **headers)
        self.assertEqual(response.status_code, 202, response.content)
        location = response["Location"]
        owner = APIClient()
        owner.force_login(self.borrower)
        denied = APIClient()
        denied.force_login(self.actor("borrower"))
        self.assertEqual(denied.get(location).status_code, 404)
        self.assertEqual(owner.get("/api/v1/operations").status_code, 403)
        status = owner.get(location).json()
        self.assertEqual(status["status"], "pending")
        self.assertNotIn("rail_reference", status)
        self.assertEqual(owner.get(f"/api/v1/loans/{self.loan.pk}").json()["schedule"], [])
        self.run_worker()
        self.assertEqual(owner.get(location).json()["status"], "confirmed")
        loan = owner.get(f"/api/v1/loans/{self.loan.pk}").json()
        self.assertEqual(loan["principal_outstanding_paise"], 1_200_000)
        self.assertEqual(len(loan["schedule"]), 3)
        self.assertEqual(staff.get("/api/v1/operations?status=confirmed").json()["items"][0]["effect_status"], "applied")

    def test_month_end_and_frozen_terms(self):
        rows = installments_for(self.loan, date(2024, 1, 31))
        self.assertEqual([row.due_date for row in rows], [date(2024, 2, 29), date(2024, 3, 31), date(2024, 4, 30)])
        self.assertEqual(sum(row.principal_paise for row in rows), self.loan.offer.terms["principal_paise"])
        self.assertEqual([row.principal_paise + row.interest_paise for row in rows],
                         [408027, 408027, 408026])

    def test_independent_worker_claim_race(self):
        operation = self.queued()
        barrier = threading.Barrier(2)

        def claim():
            try:
                with as_worker(), connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    pid = cursor.fetchone()[0]
                    barrier.wait(timeout=10)
                    item = worker.claim()
                    return pid, item and item.operation_id
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            left, right = pool.submit(claim), pool.submit(claim)
            claims = [left.result(timeout=20), right.result(timeout=20)]
        self.assertEqual(len({pid for pid, _ in claims}), 2)
        self.assertEqual([item for _, item in claims if item is not None], [operation.pk])
        print(f"M3 worker claim sessions: {claims}")

    def test_duplicate_intents_use_distinct_sessions(self):
        other = self.actor("operations")
        barrier = threading.Barrier(2)

        def authorize(actor):
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    pid = cursor.fetchone()[0]
                barrier.wait(timeout=10)
                try:
                    return pid, self.intent(actor=actor)[0]
                except CommandError as problem:
                    return pid, problem.status
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            one, two = pool.submit(authorize, self.operator), pool.submit(authorize, other)
            results = [one.result(timeout=20), two.result(timeout=20)]
        self.assertEqual(len({pid for pid, _ in results}), 2)
        self.assertEqual(sorted(status for _, status in results), [202, 409])
        self.assertEqual(Operation.objects.count(), 1)
        self.assertEqual(IntentReceipt.objects.count(), 1)
        print(f"M3 authorization sessions: {results}")

    def test_missing_timeout_and_conflicting_evidence_never_activate(self):
        operation = self.queued()
        with patch("settlement.rail.submit_v1", side_effect=TimeoutError):
            self.run_worker()
        operation.refresh_from_db()
        self.assertEqual(operation.status, "unknown")
        self.assertEqual(self.loan_state(), "disbursement_pending")
        WorkItem.objects.filter(operation=operation).update(run_at=timezone.now())
        transfer = worker.transfer_for(operation)
        outcome = rail.submit_v1(transfer)
        with patch("settlement.rail.lookup_v1", return_value=replace(
            outcome, movement=replace(outcome.movement, amount_paise=transfer.amount_paise + 1),
        )):
            self.run_worker()
        operation.refresh_from_db()
        self.assertEqual(operation.message_code, "CONFLICTING_EVIDENCE")
        self.assertTrue(operation.work.lookup_only)
        self.assertFalse(Journal.objects.filter(origin_id=operation.pk).exists())
        self.assertFalse(Installment.objects.filter(loan=self.loan).exists())
        WorkItem.objects.filter(operation=operation).update(run_at=timezone.now())
        with patch("settlement.rail.submit_v1", side_effect=AssertionError("Attention must only look up.")):
            self.run_worker()
        self.assert_booked(operation)
        self.assertTrue(operation.recovered)

    def test_retry_budget_never_dispatches_attention(self):
        operation = self.queued()
        with patch("settlement.rail.submit_v1", side_effect=TimeoutError) as submit:
            for _ in range(6):
                WorkItem.objects.filter(operation=operation).update(run_at=timezone.now())
                self.run_worker()
        operation.refresh_from_db()
        self.assertEqual(submit.call_count, 5)
        self.assertEqual(operation.work.state, "attention")
        self.assertEqual(operation.work.attempts, 5)
        self.assertEqual(operation.status, "unknown")
        self.assertEqual(self.loan_state(), "disbursement_pending")

    def test_expired_simulator_budget_cannot_dispatch(self):
        operation = self.queued()
        with self.assertRaises(TimeoutError):
            rail.submit_v1(worker.transfer_for(operation), deadline=monotonic() - 1)
        self.assertEqual(rail.lookup_v1(operation.pk).status, "inconclusive")

    def test_terminal_no_effect_can_be_reauthorized(self):
        operation = self.queued()
        with connections["rail"].cursor() as cursor:
            cursor.execute("UPDATE rail.account SET balance_paise = 0 WHERE id = %s", [operation.source])
        self.run_worker()
        self.assertEqual(self.loan_state(), "awaiting_disbursement")
        operation.refresh_from_db()
        self.assertEqual(operation.status, "definitively_failed")
        self.assertEqual(rail.lookup_v1(operation.pk).reason, "INSUFFICIENT_SIMULATED_FUNDS")
        self.assertFalse(Journal.objects.filter(origin_id=operation.pk).exists())
        self.assertEqual(self.intent(revision=self.loan.revision)[0], 202)
        self.assertEqual(Operation.objects.count(), 2)

    def test_app_rollback_retains_independent_evidence(self):
        operation = self.queued()
        with patch("settlement.worker.audit", side_effect=DatabaseError("fixture rollback after writes")):
            with self.assertRaises(DatabaseError):
                self.run_worker()
        self.assertEqual(rail.lookup_v1(operation.pk).status, "confirmed")
        self.assertFalse(Journal.objects.filter(origin_id=operation.pk).exists())
        self.assertFalse(Installment.objects.filter(loan=self.loan).exists())
        self.assertEqual(self.loan_state(), "disbursement_pending")
        WorkItem.objects.filter(operation=operation).update(lease_until=timezone.now() - timedelta(seconds=1))
        self.run_worker()
        self.assert_booked(operation)

    def test_db_rejects_active_loan_and_journal_without_full_effect(self):
        operation = self.queued()
        with self.assertRaises(DatabaseError), as_worker(), transaction.atomic():
            Loan.objects.filter(pk=self.loan.pk).update(state="active", activated_at=timezone.now())
        with self.assertRaises(DatabaseError), as_worker(), transaction.atomic():
            worker.post_funding(operation, date(2026, 12, 2))
        self.assertEqual(self.loan_state(), "disbursement_pending")
        self.assertFalse(Journal.objects.filter(origin_id=operation.pk).exists())
        with connection.cursor() as cursor:
            cursor.execute("SET ROLE duespan_runtime")
            try:
                with self.assertRaises(DatabaseError), transaction.atomic():
                    cursor.execute("SELECT * FROM rail.movement")
                with self.assertRaises(DatabaseError), transaction.atomic():
                    worker.post_funding(operation, date(2026, 12, 2))
            finally:
                cursor.execute("RESET ROLE")

    def test_db_protects_terminal_evidence_and_activated_schedule(self):
        operation = self.queued()
        self.run_worker()
        self.assert_booked(operation)
        with self.assertRaises(DatabaseError), as_worker(), transaction.atomic():
            Operation.objects.filter(pk=operation.pk).update(message_code="TRANSFER_PENDING")
        with self.assertRaises(DatabaseError), as_worker(), transaction.atomic():
            Installment.objects.create(loan=self.loan, number=4, due_date=date(2099, 1, 1),
                                       principal_paise=1, interest_paise=0)
        self.assert_booked(operation)

    def test_rail_replay_and_stable_cutoff_during_append(self):
        operation = self.queued()
        original = worker.transfer_for(operation)
        first = rail.submit_v1(original)
        self.assertEqual(rail.submit_v1(original), first)
        with self.assertRaises(rail.ConflictingRequest):
            rail.submit_v1(replace(original, amount_paise=original.amount_paise + 1))
        rail.submit_v1(replace(original, operation_id=uuid4()))
        page = rail.statement_v1(self.scope.pk, limit=1)
        self.assertEqual(page["cutoff"], 2)
        with ThreadPoolExecutor(max_workers=1) as pool:
            def append():
                try:
                    return rail.submit_v1(replace(original, operation_id=uuid4()))
                finally:
                    connections.close_all()
            self.assertEqual(pool.submit(append).result(timeout=10).movement.position, 3)
        last = rail.statement_v1(self.scope.pk, cutoff=page["cutoff"], after_position=page["next_position"], limit=1)
        self.assertEqual(last["complete_through"], 2)
        self.assertIsNone(last["next_position"])
        self.assertEqual([row.position for row in last["entries"]], [2])

    def test_process_kill_before_rail_commit(self):
        operation = self.queued()
        self.kill_worker(operation, after_commit=False)
        self.assertEqual(rail.lookup_v1(operation.pk).status, "inconclusive")
        self.assertEqual(rail.statement_v1(self.scope.pk)["cutoff"], 0)
        self.assertEqual(self.loan_state(), "disbursement_pending")
        # This case proves recovery of a rolled-back rail transaction without waiting out a second lease.
        WorkItem.objects.filter(operation=operation).update(lease_until=timezone.now() - timedelta(seconds=1))
        self.run_worker()
        self.assert_booked(operation)

    def test_process_kill_after_rail_commit_recovers_within_60_seconds(self):
        operation = self.queued()
        self.kill_worker(operation, after_commit=True)
        self.assertEqual(rail.lookup_v1(operation.pk).status, "confirmed")
        self.assertEqual(self.loan_state(), "disbursement_pending")
        self.assertFalse(Journal.objects.filter(origin_id=operation.pk).exists())
        started = monotonic()
        env = self.worker_env()
        with subprocess.Popen([sys.executable, "manage.py", "settlement_worker"], env=env) as process:
            try:
                while monotonic() - started < 60 and self.loan_state() != "active":
                    if process.poll() is not None:
                        self.fail(f"Worker exited with {process.returncode}")
                    threading.Event().wait(0.25)
                elapsed = monotonic() - started
                self.assertLess(elapsed, 60)
                self.assert_booked(operation)
                self.assertTrue(operation.recovered)
                self.assertEqual(len(rail.statement_v1(self.scope.pk)["entries"]), 1)
                print(f"M3 restart recovery: {elapsed:.3f} seconds, original operation {operation.pk}")
            finally:
                process.terminate()
                process.wait(timeout=10)

    def worker_env(self):
        return {**os.environ, "DB_NAME": connection.settings_dict["NAME"], "DB_USER": "duespan_worker",
                "DB_PASSWORD": os.environ["DUESPAN_WORKER_PASSWORD"], "DJANGO_SETTINGS_MODULE": "duespan.settings"}

    def kill_worker(self, operation, *, after_commit):
        script = """
import django, sys, time
django.setup()
from django.db import connections
from psycopg import ClientCursor
from settlement import rail, worker

def wait_for_kill():
    print("KILL_READY", flush=True)
    time.sleep(90)

submit = rail.submit_v1
if sys.argv[1] == "after":
    def stop_after(request, **kwargs):
        result = submit(request, **kwargs)
        wait_for_kill()
        return result
    rail.submit_v1 = stop_after
else:
    class StopBeforeCommit(ClientCursor):
        def execute(self, query, params=None, **kwargs):
            result = super().execute(query, params, **kwargs)
            if query.startswith("INSERT INTO rail.movement"):
                wait_for_kill()
            return result
    connections["rail"].ensure_connection()
    connections["rail"].connection.cursor_factory = StopBeforeCommit
worker.run_once()
"""
        args = [sys.executable, "-c", script, "after" if after_commit else "before"]
        with subprocess.Popen(args, env=self.worker_env(), stdout=subprocess.PIPE, text=True) as process:
            try:
                self.assertTrue(select([process.stdout], [], [], 15)[0], "Worker did not reach the rail boundary.")
                self.assertEqual(process.stdout.readline().strip(), "KILL_READY")
                self.assertEqual(WorkItem.objects.get(operation=operation).state, "leased")
            finally:
                process.kill()
                process.wait(timeout=10)
            self.assertEqual(process.returncode, -9)

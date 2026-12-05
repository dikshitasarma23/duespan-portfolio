"""Create a fresh local scope with due synthetic loans and actual simulator movements."""

import json
import os
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from origination.commands import execute
from origination.models import AccessGrant, Application, BorrowerProfile, Loan, Scope
from settlement import rail, worker
from settlement.intent import disburse
from settlement.management.commands.seed_m3 import seed_scope
from settlement.models import Operation, StatementMovement
from settlement.reconciliation import reconcile


class Command(BaseCommand):
    help = "Create a new local synthetic scope for M4 UI or performance verification."

    def add_arguments(self, parser):
        parser.add_argument("scope")
        parser.add_argument("--loans", type=int, default=2)
        parser.add_argument("--statement-rows", type=int, default=3)

    def handle(self, scope, **options):
        loan_count, row_count = options["loans"], options["statement_rows"]
        password = os.environ.get("DUESPAN_FIXTURE_PASSWORD")
        if (not password or "rail" not in self.settings_databases() or not scope.startswith("m4-")
                or Scope.objects.filter(code=scope).exists()
                or not 1 <= loan_count <= 100 or not loan_count <= row_count <= 1000):
            raise CommandError("Use a new m4- scope, valid local fixture credentials, and supported fixture counts.")
        scope = Scope.objects.create(code=scope)
        roles = {role: self.create_actor(scope, role, role, password)
                 for role in ("borrower", "reviewer", "operations", "auditor")}
        noise_actor = self.create_actor(scope, "borrower", "noise", password)
        seed_scope(scope)
        past = timezone.now() - timedelta(days=110)
        loans = []
        with patch("django.utils.timezone.now", return_value=past), patch("origination.commands.clock_now", return_value=past):
            for _ in range(loan_count):
                loan = self.fund_loan(roles)
                loans.append(str(loan.pk))
        for _ in range(row_count - loan_count):
            transfer = rail.Transfer(uuid4(), scope.pk, noise_actor.borrowerprofile.rail_account_ref,
                                     rail.lender_account(scope.pk), 1, timezone.now(), direction="inbound")
            if rail.submit_v1(transfer).status != "confirmed":
                raise CommandError("Synthetic statement transfer did not commit.")
        with connection.cursor() as cursor:
            cursor.execute("SET ROLE duespan_worker")
        try:
            run = reconcile(scope.pk)
        finally:
            with connection.cursor() as cursor:
                cursor.execute("RESET ROLE")
        staged = StatementMovement.objects.filter(scope=scope).count()
        if not run or not run.complete or run.cutoff_position != row_count or staged != row_count:
            raise CommandError("Fixture did not reach the requested complete statement cutoff.")
        self.stdout.write("M4_FIXTURE " + json.dumps({
            "scope": scope.code, "loans": loans, "statement_rows": staged,
            "users": {role: user.username for role, user in roles.items()},
        }))

    @staticmethod
    def settings_databases():
        from django.conf import settings
        return settings.DATABASES

    @staticmethod
    def create_actor(scope, role, label, password):
        user = get_user_model().objects.create_user(username=f"{scope.code}-{label}", password=password)
        AccessGrant.objects.create(user=user, scope=scope, role=role)
        if role == "borrower":
            BorrowerProfile.objects.create(user=user, scope=scope, display_name="Synthetic servicing borrower")
        return user

    @staticmethod
    def fund_loan(roles):
        borrower, reviewer, operator = (roles[key] for key in ("borrower", "reviewer", "operations"))

        def command(actor, name, data, target=None):
            return execute(actor_id=actor.pk, command=name, target_id=target, data=data,
                           key=str(uuid4()), correlation_id=uuid4())[1]

        case_id = command(borrower, "create_application", {"draft": {
            "requested_principal_paise": 120_000, "monthly_income_paise": 5_000_000,
            "monthly_obligations_paise": 300_000,
        }})["target_id"]
        command(borrower, "submit", {"expected_revision": 0}, case_id)
        command(reviewer, "claim", {"expected_revision": 1}, case_id)
        case = Application.objects.get(pk=case_id)
        command(reviewer, "decide", {"expected_revision": 2, "submission_id": str(case.current_submission_id),
                                    "decision": "approve", "reason": "Synthetic due-loan fixture"}, case_id)
        case.refresh_from_db()
        accepted = command(borrower, "accept_offer", {"expected_revision": 3, "offer_id": str(case.current_offer_id),
                                                    "terms_version": 1}, case_id)
        loan = Loan.objects.get(pk=accepted["linked_id"])
        _, intent = disburse(actor=operator.pk, loan_id=loan.pk, data={"expected_revision": loan.revision},
                             key=str(uuid4()), correlation_id=uuid4())
        worker.run_once()
        if Operation.objects.get(pk=intent["operation_id"]).status != "confirmed":
            raise CommandError("Synthetic funding did not commit.")
        return loan

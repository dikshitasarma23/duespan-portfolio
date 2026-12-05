from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase
from django.utils import timezone

from ledger.tests import runtime_role
from origination.affordability import evaluate_v1, offer_terms
from origination.commands import CommandError, execute
from origination.models import (
    AccessGrant, Application, Assessment, AuditEvent, BorrowerProfile, CommandReceipt,
    Loan, Offer, PolicyVersion, ProductVersion, ReviewDecision, Scope, Submission,
)

API = "/api/v1"
DRAFT = {"requested_principal_paise": 1_200_000, "monthly_income_paise": 5_000_000,
         "monthly_obligations_paise": 300_000}
PRODUCT = {"min_principal_paise": 100_000, "max_principal_paise": 5_000_000,
           "annual_rate_bps": 1200, "term": 3, "fee_paise": 0}
POLICY = {"engine_version": 1, "recommended_max_percent": 35, "eligible_max_percent": 50}


def create_actor(username, role, scope):
    user = get_user_model().objects.create_user(username)
    AccessGrant.objects.create(user=user, role=role, scope=scope)
    if role == "borrower":
        BorrowerProfile.objects.create(user=user, scope=scope, display_name=username)
    return user


def case_url(case_id, action=""):
    return f"{API}/applications/{case_id}" + (f"/{action}" if action else "")


def client_for(actor, **kwargs):
    client = Client(HTTP_HOST="localhost", **kwargs)
    client.force_login(actor)
    return client


def command(client, path, data, *, key=None, method="post"):
    return getattr(client, method)(path, data=data, content_type="application/json",
                                  HTTP_IDEMPOTENCY_KEY=str(key or uuid4()))


class AffordabilityMathTests(SimpleTestCase):
    def test_half_up_final_adjustment_and_zero_rate(self):
        product = ProductVersion(version=1, **PRODUCT)
        terms = offer_terms(120_000, ProductVersion(version=1, **{**PRODUCT, "term": 2}))
        self.assertEqual((terms["regular_installment_paise"], terms["final_installment_paise"],
                          terms["total_paise"]), (60_901, 60_902, 121_803))
        self.assertEqual(offer_terms(99_999, product), None)
        zero = offer_terms(120_001, ProductVersion(version=2, **{**PRODUCT, "annual_rate_bps": 0}))
        self.assertEqual((zero["regular_installment_paise"], zero["final_installment_paise"]), (40_000, 40_001))

    def test_exact_thresholds_and_neighbors(self):
        product = ProductVersion(version=1, **PRODUCT)
        policy = PolicyVersion(version=1, **POLICY)
        terms = offer_terms(DRAFT["requested_principal_paise"], product)
        largest = max(terms["final_installment_paise"], terms["regular_installment_paise"])
        income = 2_000_000
        for threshold, offset, expected in [
            (35, -1, "recommended"), (35, 0, "recommended"), (35, 1, "manual_review"),
            (50, -1, "manual_review"), (50, 0, "manual_review"), (50, 1, "ineligible"),
        ]:
            with self.subTest(threshold=threshold, offset=offset):
                result = evaluate_v1({**DRAFT, "monthly_income_paise": income,
                                      "monthly_obligations_paise": income * threshold // 100 - largest + offset},
                                     product, policy)
                self.assertEqual(result["result"], expected)

    def test_missing_inconsistent_and_nonpositive_evidence(self):
        product = ProductVersion(version=1, **PRODUCT)
        policy = PolicyVersion(version=1, **POLICY)
        cases = [
            ({"monthly_income_paise": None}, "MISSING_INPUT"),
            ({"monthly_income_paise": 0}, "NONPOSITIVE_INCOME"),
            ({"monthly_obligations_paise": -1}, "NEGATIVE_OBLIGATIONS"),
            ({"requested_principal_paise": 99_999}, "OUTSIDE_PRODUCT_BOUNDS"),
        ]
        for override, reason in cases:
            with self.subTest(reason=reason):
                result = evaluate_v1({**DRAFT, **override}, product, policy)
                self.assertEqual(result["reasons"][0]["code"], reason)
        self.assertEqual(evaluate_v1({**DRAFT, "unrelated": "A"}, product, policy),
                         evaluate_v1({**DRAFT, "unrelated": "B"}, product, policy))


class OriginationAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        scope = Scope.objects.create(code="m2")
        other = Scope.objects.create(code="m2-other")
        cls.borrower = create_actor("m2-borrower", "borrower", scope)
        cls.second = create_actor("m2-second", "borrower", scope)
        cls.reviewer = create_actor("m2-reviewer", "reviewer", scope)
        cls.other_reviewer = create_actor("m2-other-reviewer", "reviewer", other)
        cls.operator = create_actor("m2-operator", "operations", scope)

    def setUp(self):
        self.owner = client_for(self.borrower)
        self.staff = client_for(self.reviewer)

    def create_case(self, draft=None):
        response = command(self.owner, f"{API}/applications", {"draft": draft or DRAFT})
        self.assertEqual(response.status_code, 201, response.content)
        return Application.objects.get(pk=response.json()["target_id"])

    def submitted(self, draft=None):
        case = self.create_case(draft)
        response = command(self.owner, case_url(case.pk, "submit"), {"expected_revision": case.revision})
        self.assertEqual(response.status_code, 200, response.content)
        case.refresh_from_db()
        return case

    def claimed(self, draft=None):
        case = self.submitted(draft)
        response = command(self.staff, case_url(case.pk, "claim"), {"expected_revision": case.revision})
        self.assertEqual(response.status_code, 200, response.content)
        case.refresh_from_db()
        return case

    def decision_data(self, case, disposition="approve", **extra):
        return {"expected_revision": case.revision, "submission_id": str(case.current_submission_id),
                "decision": disposition, "reason": "Synthetic staff review", **extra}

    def offered(self):
        case = self.claimed()
        response = command(self.staff, case_url(case.pk, "decision"), self.decision_data(case))
        self.assertEqual(response.status_code, 200, response.content)
        case.refresh_from_db()
        return case

    def offer_data(self, case, **extra):
        return {"expected_revision": case.revision, "offer_id": str(case.current_offer_id),
                "terms_version": case.current_offer.terms_version, **extra}

    def test_authorized_journey_and_role_projections(self):
        draft = self.create_case()
        hidden = command(self.staff, case_url(draft.pk, "claim"), {"expected_revision": draft.revision})
        self.assertEqual(hidden.json()["error"]["code"], "NOT_FOUND")
        case = self.submitted()
        queue = self.staff.get(f"{API}/review-queue").json()["items"]
        self.assertEqual([item["id"] for item in queue], [str(case.id)])
        self.assertEqual(set(queue[0]), {"id", "state", "revision", "submitted_at"})
        self.assertEqual(self.staff.get(case_url(case.pk)).status_code, 404)
        self.assertEqual(client_for(self.other_reviewer).get(f"{API}/review-queue").json()["items"], [])
        self.assertEqual(command(client_for(self.other_reviewer), case_url(case.pk, "claim"),
                                 {"expected_revision": case.revision}).status_code, 404)
        self.assertEqual(command(self.owner, case_url(case.pk, "claim"),
                                 {"expected_revision": case.revision}).status_code, 403)
        self.assertEqual(command(self.staff, case_url(case.pk, "claim"),
                                 {"expected_revision": case.revision}).status_code, 200)
        case.refresh_from_db()
        reviewer_record = self.staff.get(case_url(case.pk)).json()
        self.assertEqual(reviewer_record["review_evidence"]["frozen_inputs"], DRAFT)
        self.assertNotIn("draft", reviewer_record)
        command(self.staff, case_url(case.pk, "decision"), self.decision_data(case, reason="Reviewer-only note"))
        case.refresh_from_db()
        borrower_record = self.owner.get(case_url(case.pk)).json()
        self.assertEqual(borrower_record["borrower_outcome"]["result"], "recommended")
        self.assertNotIn("review_evidence", borrower_record)
        self.assertNotIn("Reviewer-only note", str(borrower_record))
        self.assertEqual(command(client_for(self.second), case_url(case.pk, "accept"), self.offer_data(case)).status_code, 404)
        accepted = command(self.owner, case_url(case.pk, "accept"), self.offer_data(case))
        self.assertEqual(accepted.status_code, 201, accepted.content)
        loan_id = accepted.json()["linked_id"]
        detail = self.owner.get(f"{API}/loans/{loan_id}").json()
        self.assertEqual(detail["state"], "awaiting_disbursement")
        self.assertEqual(detail["schedule"], [])
        self.assertEqual(detail["terms"], case.current_offer.terms)
        self.assertEqual(client_for(self.second).get(f"{API}/loans/{loan_id}").status_code, 404)
        self.assertEqual(client_for(self.operator).get(f"{API}/loans/{loan_id}").status_code, 200)
        self.assertEqual(self.owner.get(case_url(case.pk)).json()["state"], "accepted")
        self.assertEqual(list(AuditEvent.objects.filter(application=case).order_by("occurred_at")
                              .values_list("action", flat=True)),
                         ["create_application", "submit", "claim", "decide", "accept_offer"])

    def test_durable_duplicate_and_altered_payload(self):
        key = uuid4()
        endpoint = f"{API}/applications"
        first = command(self.owner, endpoint, {"draft": DRAFT}, key=key)
        duplicate = command(self.owner, endpoint, {"draft": dict(reversed(list(DRAFT.items())))}, key=key)
        self.assertEqual((first.status_code, first.json()), (duplicate.status_code, duplicate.json()))
        changed = command(self.owner, endpoint, {"draft": {**DRAFT, "monthly_income_paise": 200}}, key=key)
        self.assertEqual(changed.json()["error"]["code"], "IDEMPOTENCY_CONFLICT")
        result = self.owner.get(f"{API}/command-outcomes/create_application", HTTP_IDEMPOTENCY_KEY=str(key))
        self.assertEqual(result.json()["result"], first.json())
        self.assertEqual(client_for(self.second).get(f"{API}/command-outcomes/create_application",
                         HTTP_IDEMPOTENCY_KEY=str(key)).status_code, 404)
        self.assertEqual((Application.objects.count(), CommandReceipt.objects.count(), AuditEvent.objects.count()), (1, 1, 1))

    def test_rejects_tampered_and_invalid_draft(self):
        for overrides in ({"monthly_income_paise": True}, {"monthly_income_paise": 75.5},
                          {"monthly_obligations_paise": -1}, {"requested_principal_paise": 2**53},
                          {"income_override": 999999}):
            response = command(self.owner, f"{API}/applications", {"draft": {**DRAFT, **overrides}})
            self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(command(self.owner, f"{API}/applications", {"draft": DRAFT, "state": "offered"}).status_code, 400)
        self.assertFalse(Application.objects.exists())

    def test_correction_resubmission_preserves_versioned_evidence(self):
        case = self.claimed({**DRAFT, "monthly_income_paise": None})
        snapshot = case.current_submission
        response = command(self.staff, case_url(case.pk, "decision"), self.decision_data(case))
        self.assertEqual(response.json()["error"]["code"], "INELIGIBLE_ASSESSMENT")
        self.assertEqual(command(self.staff, case_url(case.pk, "decision"),
                                 self.decision_data(case, "request_correction")).status_code, 200)
        PolicyVersion.objects.create(version=2, **{**POLICY, "recommended_max_percent": 20})
        case.refresh_from_db()
        save = command(self.owner, case_url(case.pk), {"draft": DRAFT, "expected_revision": case.revision}, method="put")
        self.assertEqual(save.status_code, 200, save.content)
        submit = command(self.owner, case_url(case.pk, "submit"), {"expected_revision": save.json()["revision"]})
        self.assertEqual(submit.status_code, 200, submit.content)
        case.refresh_from_db()
        snapshot.refresh_from_db()
        self.assertNotEqual(snapshot.pk, case.current_submission_id)
        self.assertEqual(snapshot.frozen_inputs["monthly_income_paise"], None)
        self.assertEqual((snapshot.policy_version_id, case.current_submission.policy_version_id), (1, 2))
        self.assertEqual(evaluate_v1(snapshot.frozen_inputs, snapshot.product_version, snapshot.policy_version)["reasons"],
                         snapshot.assessment.reasons)
        self.assertIsNone(case.assigned_reviewer_id)

    def test_replaying_valid_snapshot_ignores_new_policy(self):
        original = self.submitted().current_submission
        newer = PolicyVersion.objects.create(version=2, **{**POLICY, "recommended_max_percent": 10})
        replay = evaluate_v1(original.frozen_inputs, original.product_version, original.policy_version)
        self.assertEqual(replay["result"], "recommended")
        self.assertEqual(replay["ratio_numerator"], original.assessment.ratio_numerator)
        self.assertEqual(replay["ratio_denominator"], original.assessment.ratio_denominator)
        self.assertEqual(replay["largest_installment_paise"], original.assessment.largest_installment_paise)
        self.assertEqual(replay["reasons"], original.assessment.reasons)
        self.assertEqual(evaluate_v1(original.frozen_inputs, original.product_version, newer)["result"], "manual_review")
        self.assertEqual(self.submitted().current_submission.policy_version_id, 2)

    def test_manual_reason_and_hard_eligibility_guards(self):
        case = self.claimed({**DRAFT, "monthly_obligations_paise": 1_700_000})
        self.assertEqual(case.current_submission.assessment.result, "manual_review")
        missing = command(self.staff, case_url(case.pk, "decision"), self.decision_data(case))
        self.assertIn("exception_reason", missing.json()["error"]["fields"])
        allowed = command(self.staff, case_url(case.pk, "decision"),
                          self.decision_data(case, exception_reason="Documented synthetic exception"))
        self.assertEqual(allowed.status_code, 200, allowed.content)
        ineligible = self.claimed({**DRAFT, "monthly_obligations_paise": 4_500_000})
        refused = command(self.staff, case_url(ineligible.pk, "decision"),
                          self.decision_data(ineligible, exception_reason="Attempted override"))
        self.assertEqual(refused.json()["error"]["code"], "INELIGIBLE_ASSESSMENT")
        declined = command(self.staff, case_url(ineligible.pk, "decision"), self.decision_data(ineligible, "decline"))
        self.assertEqual(declined.status_code, 200)
        ineligible.refresh_from_db()
        self.assertEqual(ineligible.state, "declined")
        self.assertIsNone(ineligible.current_offer_id)

    def test_stale_offer_and_exact_expiry(self):
        case = self.offered()
        for changes in ({"offer_id": str(uuid4())}, {"terms_version": 999}, {"expected_revision": case.revision - 1}):
            stale = command(self.owner, case_url(case.pk, "accept"), self.offer_data(case, **changes))
            self.assertEqual(stale.json()["error"]["code"], "STALE_REVISION")
        with patch("origination.commands.clock_now", return_value=case.current_offer.expires_at):
            expired = command(self.owner, case_url(case.pk, "accept"), self.offer_data(case))
            self.assertEqual(expired.json()["error"]["code"], "OFFER_EXPIRED")
            from origination.commands import materialize_expired
            self.assertTrue(materialize_expired(case.pk))
            self.assertFalse(materialize_expired(case.pk))
        self.assertFalse(Loan.objects.exists())
        self.assertEqual(self.owner.get(case_url(case.pk)).json()["state"], "expired")
        self.assertEqual(AuditEvent.objects.filter(application=case, action="expire_offer").count(), 1)

    def test_approval_refuses_missing_assessment(self):
        case = self.create_case()
        snapshot = Submission.objects.create(
            application=case, ordinal=1, product_version_id=1, policy_version_id=1,
            frozen_inputs=DRAFT, submitted_at=timezone.now(),
        )
        case.current_submission = snapshot
        case.assigned_reviewer = self.reviewer
        case.state = "under_review"
        case.save()
        response = command(self.staff, case_url(case.pk, "decision"), self.decision_data(case))
        self.assertEqual(response.json()["error"]["code"], "ASSESSMENT_REQUIRED")
        self.assertFalse(ReviewDecision.objects.exists())
        self.assertFalse(Offer.objects.exists())

    def test_frozen_tables_and_case_associations_are_database_enforced(self):
        case = self.offered()
        frozen = [(Submission, "ordinal", 9), (Assessment, "result", "ineligible"),
                  (ReviewDecision, "reason", "updated"), (Offer, "terms_version", 9), (AuditEvent, "outcome", "changed")]
        for model, field, value in frozen:
            with self.subTest(model=model.__name__), self.assertRaisesMessage(IntegrityError, "append-only"):
                with transaction.atomic():
                    model.objects.update(**{field: value})
        other_case = self.create_case()
        with self.assertRaisesMessage(IntegrityError, "different case or scope"):
            with transaction.atomic():
                Application.objects.filter(pk=other_case.pk).update(current_submission_id=case.current_submission_id)

    def test_audit_failure_rolls_back_acceptance_and_receipt(self):
        case = self.offered()
        client = client_for(self.borrower, raise_request_exception=False)
        key = uuid4()
        with patch("origination.commands.AuditEvent.objects.create", side_effect=RuntimeError("injected audit failure")):
            response = command(client, case_url(case.pk, "accept"), self.offer_data(case), key=key)
        self.assertEqual(response.status_code, 500)
        case.refresh_from_db()
        self.assertEqual(case.state, "offered")
        self.assertFalse(Loan.objects.exists())
        self.assertFalse(CommandReceipt.objects.filter(key=key).exists())
        self.assertEqual(command(self.owner, case_url(case.pk, "accept"), self.offer_data(case), key=key).status_code, 201)


class OriginationConcurrencyTests(TransactionTestCase):
    def setUp(self):
        ProductVersion.objects.get_or_create(version=1, defaults=PRODUCT)
        PolicyVersion.objects.get_or_create(version=1, defaults=POLICY)
        scope = Scope.objects.create(code="concurrent")
        self.borrower = create_actor("m2-borrower", "borrower", scope)
        self.reviewer = create_actor("m2-reviewer", "reviewer", scope)
        self.second_reviewer = create_actor("m2-second-reviewer", "reviewer", scope)
        created = self.service(self.borrower.pk, "create_application", None, {"draft": DRAFT})
        self.case = Application.objects.get(pk=created[1]["target_id"])
        self.service(self.borrower.pk, "submit", self.case.pk, {"expected_revision": self.case.revision})
        self.case.refresh_from_db()

    @staticmethod
    def service(actor_id, command_name, target_id, data, key=None):
        return execute(actor_id=actor_id, command=command_name, target_id=target_id, data=data,
                       key=str(key or uuid4()), correlation_id=uuid4())

    def race(self, left, right, description):
        self.assertEqual(connection.vendor, "postgresql")
        barrier = Barrier(2, timeout=10)

        def run(arguments):
            try:
                with runtime_role():
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT pg_backend_pid()")
                        pid = cursor.fetchone()[0]
                    barrier.wait()
                    try:
                        status, body = self.service(*arguments)
                        return pid, status, body
                    except CommandError as error:
                        return pid, error.status, error.code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run, args) for args in (left, right)]
            results = [future.result(timeout=20) for future in futures]
        self.assertEqual(len({result[0] for result in results}), 2)
        print(f"M2 {description}: PostgreSQL backends {[(pid, status) for pid, status, _ in results]}.")
        return results

    def offer_case(self):
        self.service(self.reviewer.pk, "claim", self.case.pk, {"expected_revision": self.case.revision})
        self.case.refresh_from_db()
        self.service(self.reviewer.pk, "decide", self.case.pk, {
            "expected_revision": self.case.revision, "submission_id": str(self.case.current_submission_id),
            "decision": "approve", "reason": "Synthetic reviewer approval",
        })
        self.case.refresh_from_db()
        return {"expected_revision": self.case.revision, "offer_id": str(self.case.current_offer_id),
                "terms_version": self.case.current_offer.terms_version}

    def test_two_reviewers_can_claim_only_once(self):
        payload = {"expected_revision": self.case.revision}
        first = (self.reviewer.pk, "claim", self.case.pk, payload)
        second = (self.second_reviewer.pk, "claim", self.case.pk, payload)
        results = self.race(first, second, "claim race")
        self.assertCountEqual([result[1] for result in results], [200, 404])
        self.assertEqual(AuditEvent.objects.filter(application=self.case, action="claim").count(), 1)

    def test_simultaneous_accept_creates_only_one_loan(self):
        payload = self.offer_case()
        keys = [uuid4(), uuid4()]
        args = [(self.borrower.pk, "accept_offer", self.case.pk, payload, key) for key in keys]
        results = self.race(*args, "accept race")
        self.assertCountEqual([result[1] for result in results], [201, 409])
        self.assertEqual(Loan.objects.count(), 1)
        winner = next(index for index, result in enumerate(results) if result[1] == 201)
        self.assertEqual(self.service(*args[winner]), (201, results[winner][2]))
        self.assertEqual(AuditEvent.objects.filter(application=self.case, action="accept_offer").count(), 1)

    def test_accept_and_withdraw_have_one_winner(self):
        payload = self.offer_case()
        results = self.race((self.borrower.pk, "accept_offer", self.case.pk, payload),
                            (self.borrower.pk, "withdraw", self.case.pk, {"expected_revision": self.case.revision}),
                            "accept versus withdraw")
        self.assertEqual(sorted(result[1] for result in results)[-1], 409)
        self.case.refresh_from_db()
        self.assertIn(self.case.state, {"accepted", "withdrawn"})
        self.assertEqual(Loan.objects.count(), int(self.case.state == "accepted"))

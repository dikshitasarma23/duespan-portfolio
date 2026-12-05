import hashlib
import json
from datetime import timedelta
from uuid import UUID, uuid4

from django.db import connection, transaction
from django.utils.timezone import now as clock_now

from origination.affordability import MAX_SAFE_PAISE, MONEY_FIELDS, draft_values, evaluate_v1, offer_terms
from origination.models import (
    AccessGrant, Application, Assessment, AuditEvent, BorrowerProfile, CommandReceipt,
    Loan, Offer, PolicyVersion, ProductVersion, ReviewDecision, Submission,
)

State = Application.State
Role = AccessGrant.Role
Decision = ReviewDecision.Disposition

COMMAND_ROLES = {
    "create_application": Role.BORROWER, "save_draft": Role.BORROWER,
    "submit": Role.BORROWER, "withdraw": Role.BORROWER, "accept_offer": Role.BORROWER,
    "claim": Role.REVIEWER, "decide": Role.REVIEWER,
}
EDITABLE = {State.DRAFT, State.CHANGES_REQUESTED}
WITHDRAWABLE = EDITABLE | {State.SUBMITTED, State.UNDER_REVIEW, State.OFFERED}
APPROVABLE = {Assessment.Result.RECOMMENDED, Assessment.Result.MANUAL_REVIEW}


class CommandError(Exception):
    def __init__(self, status, code, message, fields=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.fields = fields


def invalid(field, message):
    raise CommandError(400, "INVALID_REQUEST", message, {field: [message]})


def conflict(code="STATE_CONFLICT", message="This action is unavailable in the current application state."):
    raise CommandError(409, code, message)


def uuid_field(value, field):
    try:
        return str(UUID(value))
    except (ValueError, AttributeError, TypeError):
        invalid(field, "Provide a valid UUID.")


def validate(command, data, key):
    required = {
        "create_application": {"draft"},
        "save_draft": {"draft", "expected_revision"},
        "submit": {"expected_revision"}, "withdraw": {"expected_revision"}, "claim": {"expected_revision"},
        "decide": {"expected_revision", "submission_id", "decision", "reason"},
        "accept_offer": {"expected_revision", "offer_id", "terms_version"},
    }[command]
    optional = {"exception_reason"} if command == "decide" else set()
    if not isinstance(data, dict) or not required <= set(data) <= required | optional:
        invalid("request", "Submit only the required command fields.")
    result = dict(data)
    for field in required & {"expected_revision", "terms_version"}:
        if type(result[field]) is not int or not 0 <= result[field] <= 2_147_483_647:
            invalid(field, "Provide a non-negative integer.")
    for field in required & {"submission_id", "offer_id"}:
        result[field] = uuid_field(result[field], field)
    if "draft" in required:
        draft = result["draft"]
        if not isinstance(draft, dict) or set(draft) != set(MONEY_FIELDS):
            invalid("draft", "Provide the three income, obligation and principal fields.")
        for field, value in draft.items():
            if value is not None and (type(value) is not int or not 0 <= value <= MAX_SAFE_PAISE):
                invalid(field, "Enter a non-negative integer amount in paise.")
    if command == "decide":
        if result["decision"] not in Decision.values:
            invalid("decision", "Choose approve, decline or request correction.")
        for field in ("reason", "exception_reason"):
            value = result.get(field, "")
            if not isinstance(value, str) or len(value.strip()) > 500 or (field == "reason" and not value.strip()):
                invalid(field, "Provide a reason of up to 500 characters.")
            result[field] = value.strip()
    return result, uuid_field(key, "Idempotency-Key")


def fingerprint(command, target, payload):
    canonical = json.dumps([1, command, str(target) if target else None, payload], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def locked_grant(user_id):
    # The narrow SQL routine takes the lock without granting runtime write access to identities.
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.duespan_lock_access_grant(%s)", [user_id])
    grant = AccessGrant.objects.filter(user_id=user_id, active=True).first()
    if grant is None:
        raise CommandError(403, "AUTH_REQUIRED", "Sign in to continue.")
    return grant


def locked_application(grant, target_id, *, allow_claim=False):
    records = Application.objects.select_related("borrower", "current_submission", "current_offer").filter(
        scope_id=grant.scope_id, borrower__scope_id=grant.scope_id,
    )
    if grant.role == Role.BORROWER:
        records = records.filter(borrower__user_id=grant.user_id)
    elif not allow_claim:
        records = records.filter(assigned_reviewer_id=grant.user_id)
    target = records.select_for_update(of=("self",)).filter(pk=target_id).first()
    unclaimable = target is not None and allow_claim and target.assigned_reviewer_id != grant.user_id and (
        target.assigned_reviewer_id is not None or target.state != State.SUBMITTED
    )
    if target is None or unclaimable:
        raise CommandError(404, "NOT_FOUND", "This record is unavailable.")
    return target


def submit(application, now):
    if application.state not in EDITABLE:
        conflict()
    product = ProductVersion.objects.order_by("-version").first()
    policy = PolicyVersion.objects.order_by("-version").first()
    if product is None or policy is None:
        raise CommandError(503, "TEMPORARY_UNAVAILABLE", "Underwriting configuration is unavailable.")
    frozen_inputs = draft_values(application)
    snapshot = Submission.objects.create(
        application=application, product_version=product, policy_version=policy,
        ordinal=application.current_submission.ordinal + 1 if application.current_submission else 1,
        frozen_inputs=frozen_inputs, submitted_at=now,
    )
    Assessment.objects.create(submission=snapshot, evaluated_at=now, **evaluate_v1(frozen_inputs, product, policy))
    application.current_submission = snapshot
    application.current_offer = None
    application.assigned_reviewer_id = None
    application.state = State.SUBMITTED


def decide(application, payload, actor_id, now):
    if application.state != State.UNDER_REVIEW:
        conflict()
    snapshot = application.current_submission
    if snapshot is None or str(snapshot.id) != payload["submission_id"]:
        conflict("STALE_REVISION", "The submitted evidence has changed. Refresh this case.")
    assessment = Assessment.objects.filter(submission=snapshot).first()
    if assessment is None:
        conflict("ASSESSMENT_REQUIRED", "This case has no valid assessment.")
    disposition = payload["decision"]
    if disposition == Decision.REQUEST_CORRECTION and assessment.result != Assessment.Result.NEEDS_CORRECTION:
        conflict("STATE_CONFLICT", "This assessment does not require a correction.")
    if disposition == Decision.APPROVE:
        if assessment.result not in APPROVABLE:
            conflict("INELIGIBLE_ASSESSMENT", "This assessment does not permit approval.")
        if assessment.result == Assessment.Result.MANUAL_REVIEW and not payload["exception_reason"]:
            invalid("exception_reason", "Explain why approval is appropriate in the manual review band.")
        terms = offer_terms(snapshot.frozen_inputs["requested_principal_paise"], snapshot.product_version)
        if terms is None:
            conflict("INELIGIBLE_ASSESSMENT", "The submitted terms are unavailable.")
        application.current_offer = Offer.objects.create(
            submission=snapshot, terms_version=snapshot.product_version_id, terms=terms,
            issued_at=now, expires_at=now + timedelta(hours=168),
        )
        application.state = State.OFFERED
    else:
        application.state = State.DECLINED if disposition == Decision.DECLINE else State.CHANGES_REQUESTED
    ReviewDecision.objects.create(
        submission=snapshot, actor_id=actor_id, disposition=disposition,
        reason=payload["reason"], exception_reason=payload["exception_reason"], decided_at=now,
    )


def accept(application, payload, now):
    if application.state != State.OFFERED or application.current_offer is None:
        conflict()
    offer = application.current_offer
    if (str(offer.id) != payload["offer_id"] or offer.terms_version != payload["terms_version"]
            or offer.submission_id != application.current_submission_id):
        conflict("STALE_REVISION", "These terms are no longer the current offer.")
    loan = Loan.objects.create(
        application=application, offer=offer, scope=application.scope, borrower=application.borrower,
        rail_account_ref=application.borrower.rail_account_ref, accepted_at=now,
    )
    application.state = State.ACCEPTED
    return loan.id


def audit(application, actor_id, role, command, correlation_id, now, linked_id=None):
    refs = {}
    if application.current_submission_id:
        refs["submission_id"] = str(application.current_submission_id)
    if application.current_offer_id:
        refs["offer_id"] = str(application.current_offer_id)
    if linked_id:
        refs["loan_id"] = str(linked_id)
    AuditEvent.objects.create(
        application=application, scope_id=application.scope_id, actor_id=actor_id, actor_role=role,
        action=command, outcome=application.state, correlation_id=correlation_id, occurred_at=now,
        policy_version_id=application.current_submission.policy_version_id if application.current_submission else None,
        references=refs,
    )


def offer_expired(application, now):
    return application.state == State.EXPIRED or (
        application.state == State.OFFERED and application.current_offer is not None
        and application.current_offer.expires_at <= now
    )


@transaction.atomic
def execute(*, command, actor_id, target_id, data, key, correlation_id):
    grant = locked_grant(actor_id)
    if grant.role != COMMAND_ROLES[command]:
        raise CommandError(403, "FORBIDDEN", "This action is unavailable to your account.")
    payload, key = validate(command, data, key)
    digest = fingerprint(command, target_id, payload)
    receipt = CommandReceipt.objects.filter(actor_id=actor_id, command=command, key=key).first()
    application = None
    if receipt:
        locked_application(grant, receipt.target_id)
        if receipt.fingerprint != digest:
            conflict("IDEMPOTENCY_CONFLICT", "This idempotency key already represents a different request.")
        return receipt.response_status, receipt.result
    if target_id:
        application = locked_application(grant, target_id, allow_claim=command == "claim")

    now = clock_now()
    linked_id = None
    if command == "create_application":
        profile = BorrowerProfile.objects.filter(user_id=actor_id, scope_id=grant.scope_id).first()
        if profile is None:
            raise CommandError(403, "FORBIDDEN", "A borrower profile is required.")
        application = Application.objects.create(borrower=profile, scope_id=grant.scope_id, **payload["draft"])
    else:
        if command in {"accept_offer", "withdraw"} and offer_expired(application, now):
            conflict("OFFER_EXPIRED", "This offer has expired.")
        if application.revision != payload["expected_revision"]:
            conflict("STALE_REVISION", "This application has changed. Refresh and review it before continuing.")
        if command == "save_draft":
            if application.state not in EDITABLE:
                conflict()
            for field, value in payload["draft"].items():
                setattr(application, field, value)
        elif command == "submit":
            submit(application, now)
        elif command == "withdraw":
            if application.state not in WITHDRAWABLE:
                conflict()
            application.state = State.WITHDRAWN
        elif command == "claim":
            if application.state != State.SUBMITTED or application.assigned_reviewer_id:
                conflict()
            application.assigned_reviewer_id = actor_id
            application.state = State.UNDER_REVIEW
        elif command == "decide":
            decide(application, payload, actor_id, now)
        elif command == "accept_offer":
            linked_id = accept(application, payload, now)
        application.revision += 1
        application.save(update_fields=[
            "state", "revision", "updated_at", "assigned_reviewer", "current_offer", "current_submission", *MONEY_FIELDS,
        ])

    audit(application, actor_id, grant.role, command, correlation_id, now, linked_id)
    result = {"command": command, "target_type": "application", "target_id": str(application.pk),
              "revision": application.revision}
    if linked_id:
        result["linked_id"] = str(linked_id)
    status = 201 if command in {"create_application", "accept_offer"} else 200
    CommandReceipt.objects.create(actor_id=actor_id, command=command, key=key, target=application,
                                  fingerprint=digest, response_status=status, result=result)
    return status, result


@transaction.atomic
def materialize_expired(application_id):
    application = (Application.objects.select_related("current_offer", "current_submission")
                   .select_for_update(of=("self",)).filter(pk=application_id, state=State.OFFERED).first())
    now = clock_now()
    if application is None or not offer_expired(application, now):
        return False
    application.state = State.EXPIRED
    application.revision += 1
    application.save(update_fields=["state", "revision", "updated_at"])
    audit(application, None, "system", "expire_offer", uuid4(), now)
    return True

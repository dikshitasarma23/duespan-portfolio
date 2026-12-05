from django.utils import timezone
from origination.affordability import display_ratio, draft_values, offer_terms
from origination.commands import APPROVABLE, EDITABLE, WITHDRAWABLE, offer_expired
from origination.models import AccessGrant, Application, ProductVersion, ReviewDecision
from settlement.models import Operation
from settlement.servicing import balance, installment_rows

State = Application.State
Role = AccessGrant.Role

REASON_MESSAGES = {
    "MISSING_INPUT": "Complete the missing application information.",
    "NONPOSITIVE_INCOME": "Monthly income must be greater than zero.",
    "NEGATIVE_OBLIGATIONS": "Monthly obligations must be zero or greater.",
    "OUTSIDE_PRODUCT_BOUNDS": "The requested principal is outside the product range.",
    "SCHEDULE_INFEASIBLE": "The requested terms cannot produce a valid payment estimate.",
    "ABOVE_ELIGIBILITY_LIMIT": "The estimated monthly obligations exceed the eligibility threshold.",
    "MANUAL_REVIEW_BAND": "The estimated monthly obligations require manual review.",
    "WITHIN_RECOMMENDED_LIMIT": "The estimated monthly obligations are within the recommended limit.",
}


def allowed_actions(application, role, state):
    if role == Role.BORROWER:
        actions = []
        if state in EDITABLE:
            actions.extend(("save_draft", "submit"))
        if state in WITHDRAWABLE:
            actions.append("withdraw")
        if state == State.OFFERED:
            actions.append("accept_offer")
        return actions
    return ["decide"] if state == State.UNDER_REVIEW else []


def audit_summary(event):
    target_type = "application" if event.application_id else "recon_exception"
    target_id = str(event.application_id) if event.application_id else event.references["exception_id"]
    return {
        "id": str(event.id), "occurred_at": event.occurred_at,
        "actor_label": event.actor_role, "action": event.action, "target_type": target_type,
        "target_id": target_id, "outcome": event.outcome, "correlation_id": str(event.correlation_id),
        "policy_version": event.policy_version_id, "references": event.references,
    }


def application_record(application, role, *, detail=False, now=None):
    now = now or timezone.now()
    state = State.EXPIRED if offer_expired(application, now) else application.state
    record = {
        "id": str(application.pk), "state": state, "revision": application.revision,
        "updated_at": application.updated_at, "allowed_actions": allowed_actions(application, role, state),
    }
    if not detail:
        return record

    submission = application.current_submission
    assessment = getattr(submission, "assessment", None)
    if role == Role.BORROWER:
        record["draft"] = draft_values(application)
        product = (ProductVersion.objects.order_by("-version").first() if state in EDITABLE
                   else submission.product_version if submission else None)
        if product:
            principal = (application.requested_principal_paise if state in EDITABLE
                         else submission.frozen_inputs["requested_principal_paise"])
            record["estimate"] = offer_terms(principal, product)
        if assessment:
            record["borrower_outcome"] = {
                "result": assessment.result,
                "reasons": [
                    {"code": reason["code"], "message": REASON_MESSAGES[reason["code"]],
                     **({"field": reason["values"]["field"]} if reason["code"] == "MISSING_INPUT" else {})}
                    for reason in assessment.reasons
                ],
            }
    elif assessment:
        record["review_evidence"] = {
            "product_version": submission.product_version_id,
            "policy_version": submission.policy_version_id,
            "frozen_inputs": submission.frozen_inputs,
            "largest_installment_paise": assessment.largest_installment_paise,
            "ratio_percent_display": display_ratio(assessment),
            "recommended_max_percent": submission.policy_version.recommended_max_percent,
            "eligible_max_percent": submission.policy_version.eligible_max_percent,
            "result": assessment.result, "reasons": assessment.reasons,
            "evaluated_at": assessment.evaluated_at,
            "approval_permitted": assessment.result in APPROVABLE,
            "review_history": list(ReviewDecision.objects.filter(submission__application=application)
                                   .order_by("-decided_at", "-id")
                                   .values("disposition", "reason", "exception_reason", "decided_at")[:25]),
        }
    if submission:
        record["submission_id"] = str(submission.pk)
    if application.current_offer:
        offer = application.current_offer
        record["offer"] = {**offer.terms, "id": str(offer.pk), "terms_version": offer.terms_version,
                           "expires_at": offer.expires_at}
    if state == State.ACCEPTED:
        record["loan_id"] = str(application.loan.id)
    record["timeline"] = [
        audit_summary(event) for event in application.audit_events.order_by("-occurred_at", "-id")[:25]
    ]
    return record


def loan_record(loan, *, role, detail=False):
    today = timezone.localdate()
    activated = loan.state in {loan.State.ACTIVE, loan.State.CLOSED}
    principal = balance(loan, "loan-" + loan.pk.hex) if activated else 0
    result = {
        "id": str(loan.pk), "state": loan.state, "revision": loan.revision, "currency": "INR",
        "principal_outstanding_paise": principal or 0, "as_of_date": today,
        "allowed_actions": ["disburse"] if role == Role.OPERATIONS and loan.state == loan.State.AWAITING else [],
    }
    if detail:
        schedule = [{
            "number": row.number, "due_date": row.due_date, "principal_paise": row.principal_paise,
            "interest_paise": row.interest_paise, "paid_principal_paise": row.paid_principal,
            "paid_interest_paise": row.paid_interest,
            "remaining_paise": row.principal_paise + row.interest_paise - row.paid_principal - row.paid_interest,
            "status": "paid" if (row.paid_principal, row.paid_interest) == (row.principal_paise, row.interest_paise)
            else "overdue" if row.due_date < today else "due" if row.due_date == today else "upcoming",
        } for row in installment_rows(loan)] if activated else []
        current_due = sum(row["remaining_paise"] for row in schedule if row["due_date"] <= today)
        overdue = sum(row["remaining_paise"] for row in schedule if row["due_date"] < today)
        pending = loan.disbursements.filter(status__in=[Operation.Status.PENDING, Operation.Status.UNKNOWN]).exists()
        if role == Role.BORROWER and loan.state == loan.State.ACTIVE and current_due and not pending:
            result["allowed_actions"].append("repay")
        receipts = (loan.disbursements.filter(kind=Operation.Kind.REPAYMENT, status=Operation.Status.CONFIRMED)
                    .order_by("-settled_at").values_list("id", flat=True))
        result.update(terms=loan.offer.terms, activation_at=loan.activated_at,
                      closed_at=loan.closed_at, closed_cutoff=str(loan.closed_cutoff) if loan.closed_cutoff else None,
                      current_due_paise=current_due, overdue_paise=overdue,
                      booked_interest_due_paise=balance(loan, "int-" + loan.pk.hex) if activated else 0,
                      schedule=schedule, receipt_links=[str(pk) for pk in receipts] if role in {Role.BORROWER, Role.AUDITOR} else [])
    return result

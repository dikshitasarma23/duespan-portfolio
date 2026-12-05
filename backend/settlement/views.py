from django.http import JsonResponse
from django.urls import reverse
from rest_framework.decorators import api_view

from duespan.http import api_error, not_found
from origination.commands import CommandError, uuid_field
from origination.models import AccessGrant
from origination.views import denied, grant_for, page
from settlement.intent import disburse, result, scoped_loans
from settlement.models import IntentReceipt, Operation
from settlement.servicing import receipt_record

Role = AccessGrant.Role


def operation_record(operation, *, staff=False):
    status = operation.status
    data = {
        "id": str(operation.pk), "loan_id": str(operation.loan_id), "kind": operation.kind,
        "status": status, "effect_status": "applied" if status == Operation.Status.CONFIRMED else "none",
        "amount_paise": operation.amount_paise, "currency": "INR", "requested_at": operation.requested_at,
        "updated_at": operation.updated_at, "recovered": operation.recovered,
        "settled_at": operation.settled_at,
        "message_code": operation.message_code if staff or status == Operation.Status.CONFIRMED else {
            Operation.Status.PENDING: "TRANSFER_PENDING", Operation.Status.UNKNOWN: "SETTLEMENT_UNCERTAIN",
            Operation.Status.FAILED: "TRANSFER_NOT_SENT",
        }[status],
    }
    if operation.kind == Operation.Kind.REPAYMENT and status == Operation.Status.CONFIRMED:
        data["receipt_id"] = str(operation.pk)
    if staff:
        data.update(attempts=operation.work.attempts, attention=operation.work.lookup_only and status == "unknown",
                    rail_reference=operation.rail_reference,
                    rail_position=str(operation.rail_position) if operation.rail_position else None,
                    journal_id=operation.journal_id)
    return data


def command_error(request, problem):
    return api_error(request, problem.status, problem.code, problem.message, fields=problem.fields)


def intent_response(request, loan_id, *, seal=False, command="disburse"):
    try:
        status, payload = disburse(actor=request.user.pk, loan_id=loan_id, data=request.data,
                                   key=request.headers.get("Idempotency-Key"),
                                   correlation_id=request.correlation_id, seal=seal, command=command)
    except CommandError as problem:
        return command_error(request, problem)
    response = JsonResponse(payload, status=status)
    if status == 202:
        response["Location"] = reverse("operation-detail", args=[payload["operation_id"]])
    return response


@api_view(["POST"])
def authorize(request, loan_id, command="disburse"):
    return intent_response(request, loan_id, command=command)


@api_view(["GET"])
def intent_outcome(request, command="disburse"):
    grant = grant_for(request.user)
    failure = denied(request, grant, {Role.BORROWER if command == "repay" else Role.OPERATIONS})
    if failure:
        return failure
    try:
        key = uuid_field(request.headers.get("Idempotency-Key"), "Idempotency-Key")
    except CommandError as problem:
        return command_error(request, problem)
    row = IntentReceipt.objects.filter(actor=request.user, command=command, key=key, loan__in=scoped_loans(grant)).first()
    if row is None:
        return not_found(request, None)
    if not row.operation_id:
        return JsonResponse({"state": "sealed_without_effect"})
    return JsonResponse({"state": "accepted", "response_status": 202, "result": result(row)})


@api_view(["POST"])
def seal_outcome(request, command="disburse"):
    try:
        if not isinstance(request.data, dict) or set(request.data) != {"loan_id"}:
            raise CommandError(400, "INVALID_REQUEST", "Provide the loan ID.")
        loan_id = uuid_field(request.data["loan_id"], "loan_id")
    except CommandError as problem:
        return command_error(request, problem)
    return intent_response(request, loan_id, seal=True, command=command)


@api_view(["GET"])
def operations(request, operation_id=None):
    grant = grant_for(request.user)
    roles = {Role.OPERATIONS, Role.AUDITOR, Role.BORROWER} if operation_id else {Role.OPERATIONS}
    failure = denied(request, grant, roles)
    if failure:
        return failure
    records = Operation.objects.filter(loan__in=scoped_loans(grant)).select_related("work")
    if operation_id:
        row = records.filter(pk=operation_id).first()
        if row is None:
            return not_found(request, None)
        return JsonResponse(operation_record(row, staff=grant.role != Role.BORROWER))
    params = request.query_params
    kind = params.get("kind")
    if kind:
        if kind not in Operation.Kind.values:
            return api_error(request, 400, "INVALID_REQUEST", "Choose disbursement or repayment.")
        records = records.filter(kind=kind)
    if "loan_id" in params:
        try:
            records = records.filter(loan_id=uuid_field(params["loan_id"], "loan_id"))
        except CommandError as problem:
            return command_error(request, problem)
    return page(request, records, grant, lambda row: operation_record(row, staff=True),
                kind="financial_operation", states=Operation.Status.values, sort="updated_at",
                state_parameter="status", extra_filters=("kind", "loan_id"))


@api_view(["GET"])
def receipt(request, loan_id, receipt_id):
    grant = grant_for(request.user)
    failure = denied(request, grant, {Role.BORROWER, Role.AUDITOR})
    if failure:
        return failure
    operation = Operation.objects.filter(pk=receipt_id, loan_id=loan_id, loan__in=scoped_loans(grant),
                                         kind=Operation.Kind.REPAYMENT, status=Operation.Status.CONFIRMED).first()
    return JsonResponse(receipt_record(operation)) if operation else not_found(request, None)

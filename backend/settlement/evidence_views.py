from uuid import UUID, uuid4

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.decorators import api_view

from duespan.http import api_error, not_found
from ledger.models import Journal
from origination.commands import CommandError, conflict, fingerprint, invalid, locked_grant, uuid_field
from origination.models import AccessGrant, AuditEvent, Loan
from origination.projections import audit_summary
from origination.views import denied, grant_for, page
from settlement.models import Attestation, ReconciliationException, ReconciliationRun

Role = AccessGrant.Role


def run_record(row):
    return {"id": str(row.pk), "scope_id": str(row.scope_id), "cutoff_position": str(row.cutoff_position),
            "complete": row.complete, "state": "complete" if row.complete else "incomplete",
            "staged_through": str(row.cutoff_position if row.complete else row.totals.get("staged_through", 0)),
            "updated_at": row.updated_at, "totals": row.totals if row.complete else None}


def exception_record(row, *, detail=False):
    record = {"id": str(row.pk), "run_id": str(row.run_id), "kind": row.kind, "status": row.status,
              "revision": row.revision, "blocking": row.status == "open", "loan_id": row.loan_id,
              "operation_id": row.operation_id, "observed_at": row.observed_at, "evidence_ref": row.evidence_ref}
    if detail:
        record.update(application=row.application, simulator=row.simulator, attestations=list(
            row.attestations.order_by("-occurred_at").values("id", "action", "reason", "occurred_at")[:100],
        ))
    return record


@api_view(["GET"])
def runs(request, record_id=None):
    grant = grant_for(request.user)
    failure = denied(request, grant, {Role.OPERATIONS, Role.AUDITOR})
    if failure:
        return failure
    records = ReconciliationRun.objects.filter(scope_id=grant.scope_id)
    if record_id:
        row = records.filter(pk=record_id).first()
        return JsonResponse(run_record(row)) if row else not_found(request, None)
    return page(request, records, grant, run_record, kind="reconciliation_run", sort="updated_at")


@api_view(["GET"])
def exceptions(request, record_id=None):
    grant = grant_for(request.user)
    failure = denied(request, grant, {Role.OPERATIONS, Role.AUDITOR})
    if failure:
        return failure
    records = ReconciliationException.objects.filter(scope_id=grant.scope_id)
    if record_id:
        row = records.filter(pk=record_id).first()
        return JsonResponse(exception_record(row, detail=True)) if row else not_found(request, None)
    params = request.query_params
    if params.get("kind"):
        records = records.filter(kind=params["kind"])
    if params.get("run"):
        try:
            records = records.filter(run_id=UUID(params["run"]))
        except ValueError:
            return api_error(request, 400, "INVALID_REQUEST", "Provide a valid statement run ID.")
    return page(request, records, grant, exception_record, kind="reconciliation_exception", sort="observed_at",
                states=("open", "resolved"), state_parameter="status", extra_filters=("kind", "run"))


@transaction.atomic
def save_attestation(actor, record_id, key, payload, correlation_id):
    grant = locked_grant(actor)
    if grant.role != Role.OPERATIONS:
        raise CommandError(403, "FORBIDDEN", "Only operations staff can record an attestation.")
    key = uuid_field(key, "Idempotency-Key")
    evidence = ReconciliationException.objects.filter(pk=record_id, scope_id=grant.scope_id)
    row = evidence.first()
    if row is None:
        raise CommandError(404, "NOT_FOUND", "This record is unavailable.")
    if (not isinstance(payload, dict) or set(payload) != {"action", "evidence_ref", "reason", "expected_revision"}
            or payload["action"] not in ("attest", "escalate") or payload["evidence_ref"] != row.evidence_ref
            or type(payload["expected_revision"]) is not int or not isinstance(payload["reason"], str)
            or not 1 <= len(payload["reason"].strip()) <= 500):
        invalid("request", "Provide current evidence and a reason of up to 500 characters.")
    digest = fingerprint("attest_exception", record_id, payload)
    prior = Attestation.objects.filter(actor_id=actor, key=key).first()
    if prior:
        if prior.fingerprint != digest:
            conflict("IDEMPOTENCY_CONFLICT", "This key represents a different request.")
        return prior.pk
    if row.loan_id:
        Loan.objects.select_for_update().get(pk=row.loan_id)
    row = evidence.select_for_update().get()
    if row.revision != payload["expected_revision"] or row.status != "open":
        conflict("STALE_REVISION", "The exception has changed. Refresh the current evidence.")
    result = Attestation.objects.create(exception=row, actor_id=actor, key=key, fingerprint=digest,
                                        action=payload["action"], reason=payload["reason"].strip(),
                                        occurred_at=timezone.now())
    row.revision += 1
    row.save(update_fields=["revision"])
    references = {"exception_id": str(row.pk), "attestation_id": str(result.pk)}
    if row.loan_id:
        references["loan_id"] = str(row.loan_id)
    AuditEvent.objects.create(application_id=row.loan.application_id if row.loan_id else None,
                              scope_id=grant.scope_id, actor_id=actor, actor_role="operations",
                              action=payload["action"], outcome="evidence_recorded", correlation_id=correlation_id,
                              occurred_at=result.occurred_at, references=references)
    return result.pk


@api_view(["POST"])
def attest(request, record_id):
    try:
        result = save_attestation(request.user.pk, record_id, request.headers.get("Idempotency-Key"),
                                  request.data, request.correlation_id)
    except CommandError as problem:
        return api_error(request, problem.status, problem.code, problem.message, fields=problem.fields)
    return JsonResponse({"command": "attest_exception", "target_type": "recon_exception",
                         "target_id": str(record_id), "linked_id": str(result), "outcome": "evidence_recorded"}, status=201)


def event_record(event):
    row = audit_summary(event)
    row["actor_id"] = event.actor_id
    return row


@api_view(["GET"])
def events(request, record_id=None):
    grant = grant_for(request.user)
    failure = denied(request, grant, {Role.AUDITOR})
    if failure:
        return failure
    records = AuditEvent.objects.filter(scope_id=grant.scope_id)
    if record_id:
        row = records.filter(pk=record_id).first()
        return JsonResponse(event_record(row)) if row else not_found(request, None)
    params = request.query_params
    try:
        if params.get("actor"):
            records = records.filter(actor_id=int(params["actor"]))
        if params.get("action"):
            records = records.filter(action=params["action"])
        for name, lookup in (("from", "occurred_at__date__gte"), ("to", "occurred_at__date__lte")):
            if params.get(name):
                day = parse_date(params[name])
                if not day:
                    raise ValueError
                records = records.filter(**{lookup: day})
        if params.get("target"):
            target = str(UUID(params["target"]))
            from django.db.models import Q
            records = records.filter(Q(application_id=target) | Q(references__loan_id=target)
                                     | Q(references__operation_id=target) | Q(references__exception_id=target))
    except (ValueError, OverflowError):
        return api_error(request, 400, "INVALID_REQUEST", "Audit filters are invalid.")
    return page(request, records, grant, event_record, kind="audit_event", sort="occurred_at",
                extra_filters=("actor", "action", "from", "to", "target"))


def journal_record(row, detail=False):
    result = {"id": str(row.pk), "economic_reference": row.economic_reference, "origin_id": str(row.origin_id),
              "effective_date": row.effective_date, "booked_at": row.booked_at, "currency": row.currency}
    if detail:
        result["lines"] = [{"number": part.number, "side": part.side, "account_code": part.account.code,
                            "amount_paise": part.amount_paise} for part in row.lines.select_related("account").order_by("number")]
    return result


@api_view(["GET"])
def journals(request, record_id=None):
    grant = grant_for(request.user)
    failure = denied(request, grant, {Role.AUDITOR})
    if failure:
        return failure
    records = Journal.objects.filter(scope_id=grant.scope_id)
    if record_id:
        row = records.filter(pk=record_id).first()
        return JsonResponse(journal_record(row, detail=True)) if row else not_found(request, None)
    return page(request, records, grant, journal_record, kind="audit_journal", sort="booked_at")

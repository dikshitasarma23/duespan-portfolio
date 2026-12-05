import json
import logging

from django.contrib.auth import authenticate, login, logout
from django.core import signing
from django.db import DatabaseError, OperationalError, connection
from django.db.models import F, Q
from django.http import HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.utils.dateparse import parse_datetime
from django.utils import timezone
from django.views.decorators.csrf import csrf_protect
from rest_framework.decorators import api_view

from duespan.http import api_error, not_found
from origination.commands import COMMAND_ROLES, CommandError, execute, uuid_field
from origination.login_throttle import exceeded_login_limit
from origination.models import AccessGrant, Application, CommandReceipt, Loan
from origination.projections import application_record, loan_record

CURSOR_SALT = "duespan.applications.v1"
logger = logging.getLogger(__name__)
Role = AccessGrant.Role
State = Application.State


def grant_for(user):
    if user.is_authenticated:
        return AccessGrant.objects.filter(user=user, active=True).first()
    return None


def session_payload(request, grant):
    user = None
    if grant:
        user = {
            "id": str(request.user.pk),
            "display_name": request.user.first_name or request.user.get_username(),
            "role": grant.role,
        }
    return JsonResponse({"authenticated": bool(grant), "csrf_token": get_token(request), "user": user})


def only_method(request, expected):
    if request.method != expected:
        response = api_error(request, 405, "INVALID_REQUEST", "This method is unavailable.")
        response["Allow"] = expected
        return response
    return None


def session_state(request):
    wrong_method = only_method(request, "GET")
    if wrong_method:
        return wrong_method
    grant = grant_for(request.user)
    if request.user.is_authenticated and grant is None:
        logout(request)
    return session_payload(request, grant)


@csrf_protect
def sign_in(request):
    wrong_method = only_method(request, "POST")
    if wrong_method:
        return wrong_method
    if request.content_type != "application/json":
        return api_error(request, 400, "INVALID_REQUEST", "Send a JSON request.")
    try:
        payload = json.loads(request.body)
        if not isinstance(payload, dict) or set(payload) != {"username", "password"}:
            raise ValueError()
        username, password = payload["username"], payload["password"]
        if not all(isinstance(value, str) and 0 < len(value) <= 256 for value in (username, password)):
            raise ValueError()
        username = username.strip()
        if not username:
            raise ValueError()
    except (ValueError, UnicodeDecodeError):
        return api_error(request, 400, "INVALID_REQUEST", "Enter a username and password.")

    try:
        limited = exceeded_login_limit(request, username)
    except DatabaseError:
        logger.warning("Login throttle unavailable")
        return api_error(request, 503, "SERVICE_UNAVAILABLE", "Sign-in is temporarily unavailable.", retryable=True)
    if limited:
        response = api_error(request, 429, "RATE_LIMITED", "Please wait before signing in again.", retryable=True)
        response["Retry-After"] = "60"
        return response
    user = authenticate(request, username=username, password=password)
    grant = grant_for(user) if user else None
    if not grant:
        return api_error(request, 403, "INVALID_CREDENTIALS", "Username or password is incorrect.")
    if request.user.is_authenticated:
        logout(request)
    login(request, user)
    return session_payload(request, grant)


@csrf_protect
def sign_out(request):
    wrong_method = only_method(request, "POST")
    if wrong_method:
        return wrong_method
    logout(request)
    return HttpResponse(status=204)


def health(request):
    wrong_method = only_method(request, "GET")
    if wrong_method:
        return wrong_method
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except OperationalError:
        return api_error(request, 503, "TEMPORARY_UNAVAILABLE", "The database is unavailable.", retryable=True)
    return JsonResponse({"status": "ready"})


def page(request, queryset, grant, projection, *, kind, states=(), sort="updated_at", now=None,
         state_parameter="state", extra_filters=()):
    params = request.query_params
    try:
        allowed = {"cursor", "limit", *extra_filters} | ({state_parameter} if states else set())
        if set(params) - allowed or any(len(values) != 1 for _, values in params.lists()):
            raise ValueError()
        state = params.get(state_parameter, "")
        limit = int(params.get("limit", "25"))
        if not 1 <= limit <= 100 or (state and state not in states):
            raise ValueError()
        if state:
            if kind == "application" and state == State.EXPIRED:
                queryset = queryset.filter(Q(state=State.EXPIRED) | Q(state=State.OFFERED, current_offer__expires_at__lte=now))
            elif kind == "application" and state == State.OFFERED:
                queryset = queryset.filter(state=State.OFFERED, current_offer__expires_at__gt=now)
            else:
                queryset = queryset.filter(**{state_parameter: state})
        binding = [str(grant.user_id), str(grant.scope_id), grant.role, state, kind,
                   *[params.get(name, "") for name in extra_filters]]
        if cursor := params.get("cursor"):
            payload = signing.loads(cursor, salt=CURSOR_SALT, max_age=7200)
            if not isinstance(payload, list) or len(payload) != 3 or payload[0] != binding:
                raise ValueError()
            updated_at = parse_datetime(payload[1])
            if updated_at is None:
                raise ValueError()
            queryset = queryset.filter(
                Q(**{f"{sort}__lt": updated_at}) | Q(**{sort: updated_at, "pk__lt": payload[2]}),
            )
    except (ValueError, signing.BadSignature):
        return api_error(request, 400, "INVALID_REQUEST", "The application filters are invalid.")
    results = list(queryset.order_by(f"-{sort}", "-pk")[: limit + 1])
    next_cursor = None
    if len(results) > limit:
        results = results[:limit]
        last = results[-1]
        next_cursor = signing.dumps([binding, getattr(last, sort).isoformat(), str(last.pk)], salt=CURSOR_SALT)
    return JsonResponse({"items": [projection(row) for row in results], "next_cursor": next_cursor})


def visible_applications(grant):
    records = Application.objects.filter(scope_id=grant.scope_id, borrower__scope_id=grant.scope_id)
    if grant.role == Role.BORROWER:
        return records.filter(borrower__user_id=grant.user_id)
    return records.filter(assigned_reviewer_id=grant.user_id)


def denied(request, grant, roles):
    if grant is None:
        return api_error(request, 403, "AUTH_REQUIRED", "Sign in to continue.")
    if grant.role not in roles:
        return api_error(request, 403, "FORBIDDEN", "This workspace is unavailable to your account.")
    return None


def command_response(request, command, target_id=None):
    try:
        status, result = execute(
            command=command, actor_id=request.user.pk, target_id=target_id,
            data=request.data, key=request.headers.get("Idempotency-Key"), correlation_id=request.correlation_id,
        )
    except CommandError as error:
        if error.status in {403, 404}:
            logger.warning("origination_denied command=%s code=%s correlation_id=%s",
                           command, error.code, request.correlation_id)
        return api_error(request, error.status, error.code, error.message,
                         retryable=error.status == 503, fields=error.fields)
    return JsonResponse(result, status=status)


@api_view(["GET", "POST", "PUT"])
def applications(request, application_id=None):
    if request.method != "GET":
        if request.method == "POST" and application_id is None:
            return command_response(request, "create_application")
        if request.method == "PUT" and application_id:
            return command_response(request, "save_draft", application_id)
        return api_error(request, 405, "INVALID_REQUEST", "This method is unavailable.")
    grant = grant_for(request.user)
    failure = denied(request, grant, {Role.BORROWER, Role.REVIEWER})
    if failure:
        return failure
    now = timezone.now()
    records = visible_applications(grant).select_related("current_offer")
    if application_id is None:
        return page(request, records, grant, lambda row: application_record(row, grant.role, now=now),
                    kind="application", states=State.values, now=now)
    records = records.select_related("current_submission__assessment", "current_submission__policy_version",
                                     "current_submission__product_version", "loan")
    record = records.filter(pk=application_id).first()
    if record is None:
        return not_found(request, None)
    return JsonResponse(application_record(record, grant.role, detail=True, now=now))


@api_view(["POST"])
def application_action(request, application_id, command):
    return command_response(request, command, application_id)


@api_view(["GET"])
def review_queue(request):
    grant = grant_for(request.user)
    failure = denied(request, grant, {Role.REVIEWER})
    if failure:
        return failure
    queue = Application.objects.filter(
        scope_id=grant.scope_id, borrower__scope_id=grant.scope_id, state=State.SUBMITTED,
        assigned_reviewer__isnull=True, current_submission__isnull=False,
    ).annotate(submitted_at=F("current_submission__submitted_at"))
    return page(request, queue, grant, lambda row: {
        "id": str(row.pk), "state": row.state, "revision": row.revision, "submitted_at": row.submitted_at,
    }, kind="review_queue", sort="submitted_at")


@api_view(["GET"])
def command_outcome(request, command):
    if command not in COMMAND_ROLES:
        return not_found(request, None)
    grant = grant_for(request.user)
    failure = denied(request, grant, {COMMAND_ROLES[command]})
    if failure:
        return failure
    try:
        key = uuid_field(request.headers.get("Idempotency-Key"), "Idempotency-Key")
    except CommandError as error:
        return api_error(request, error.status, error.code, error.message, fields=error.fields)
    receipt = CommandReceipt.objects.filter(actor=request.user, command=command, key=key,
                                             target__in=visible_applications(grant)).first()
    if receipt is None:
        return not_found(request, None)
    return JsonResponse({"state": "accepted", "response_status": receipt.response_status, "result": receipt.result})


@api_view(["GET"])
def loans(request, loan_id=None):
    from settlement.intent import scoped_loans
    from settlement.views import operation_record

    grant = grant_for(request.user)
    failure = denied(request, grant, {Role.BORROWER, Role.OPERATIONS, Role.AUDITOR})
    if failure:
        return failure
    from django.db import connection, transaction

    outer_transaction = connection.in_atomic_block
    with transaction.atomic():
        # Request authorization is already resolved. Read financial data from one committed snapshot.
        if not outer_transaction:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        records = scoped_loans(grant).select_related("offer")
        if loan_id is None:
            return page(request, records, grant, lambda row: loan_record(row, role=grant.role),
                        kind="loan", states=Loan.State.values, sort="accepted_at")
        loan = records.filter(pk=loan_id).first()
        if loan is None:
            return not_found(request, None)
        payload = loan_record(loan, role=grant.role, detail=True)
        payload["settlement_history"] = [
            operation_record(operation, staff=grant.role != Role.BORROWER)
            for operation in loan.disbursements.select_related("work").order_by("-requested_at", "-id")[:25]
        ]
        for operation in payload["settlement_history"]:
            if operation["status"] in {"pending", "unknown"}:
                payload["active_operation_id"] = operation["id"]
                break
        return JsonResponse(payload)

from uuid import uuid4

from django.http import JsonResponse
from rest_framework.views import exception_handler


def api_headers(get_response):
    def middleware(request):
        request.correlation_id = str(uuid4())
        response = get_response(request)
        if request.path.startswith("/api/"):
            response["Cache-Control"] = "private, no-store"
            response["X-Request-ID"] = request.correlation_id
        return response

    return middleware


def api_error(request, status, code, message, *, retryable=False, fields=None):
    error = {"code": code, "message": message, "retryable": retryable}
    if fields:
        error["fields"] = fields
    return JsonResponse(
        {
            "error": error,
            "correlation_id": request.correlation_id,
        },
        status=status,
    )


def csrf_failure(request, reason=""):
    return api_error(request, 403, "CSRF_FAILED", "Refresh your session and try again.")


def not_found(request, exception):
    return api_error(request, 404, "NOT_FOUND", "This record is unavailable.")


def bad_request(request, exception):
    return api_error(request, 400, "INVALID_REQUEST", "The request was invalid.")


def server_error(request):
    return api_error(request, 500, "INTERNAL_ERROR", "The request could not be completed.")


def api_exception(exc, context):
    response = exception_handler(exc, context)
    if response is None:
        return None
    request = context["request"]
    code = getattr(exc, "default_code", "")
    if code in {"not_authenticated", "authentication_failed"}:
        return api_error(request, 403, "AUTH_REQUIRED", "Sign in to continue.")
    if code == "permission_denied":
        if str(getattr(exc, "detail", "")).startswith("CSRF Failed:"):
            return csrf_failure(request)
        return api_error(request, 403, "FORBIDDEN", "This action is unavailable.")
    if response.status_code == 404:
        return not_found(request, exc)
    result = api_error(request, response.status_code, "INVALID_REQUEST", "The request was invalid.")
    for key, value in response.items():
        if key.lower() not in {"content-type", "content-length"}:
            result[key] = value
    return result

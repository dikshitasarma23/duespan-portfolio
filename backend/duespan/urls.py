from django.urls import path

from origination import views
from settlement import views as settlement
from settlement import evidence_views as evidence

handler400 = "duespan.http.bad_request"
handler404 = "duespan.http.not_found"
handler500 = "duespan.http.server_error"

urlpatterns = [
    path("api/v1/health", views.health),
    path("api/v1/session", views.session_state),
    path("api/v1/session/login", views.sign_in),
    path("api/v1/session/logout", views.sign_out),
    path("api/v1/applications", views.applications),
    path("api/v1/applications/<uuid:application_id>", views.applications),
    path("api/v1/applications/<uuid:application_id>/submit", views.application_action, {"command": "submit"}),
    path("api/v1/applications/<uuid:application_id>/withdraw", views.application_action, {"command": "withdraw"}),
    path("api/v1/applications/<uuid:application_id>/claim", views.application_action, {"command": "claim"}),
    path("api/v1/applications/<uuid:application_id>/decision", views.application_action, {"command": "decide"}),
    path("api/v1/applications/<uuid:application_id>/accept", views.application_action, {"command": "accept_offer"}),
    path("api/v1/review-queue", views.review_queue),
    path("api/v1/command-outcomes/disburse", settlement.intent_outcome),
    path("api/v1/command-outcomes/disburse/seal", settlement.seal_outcome),
    path("api/v1/command-outcomes/repay", settlement.intent_outcome, {"command": "repay"}),
    path("api/v1/command-outcomes/repay/seal", settlement.seal_outcome, {"command": "repay"}),
    path("api/v1/command-outcomes/<str:command>", views.command_outcome),
    path("api/v1/loans", views.loans),
    path("api/v1/loans/<uuid:loan_id>", views.loans),
    path("api/v1/loans/<uuid:loan_id>/disbursements", settlement.authorize),
    path("api/v1/loans/<uuid:loan_id>/repayments", settlement.authorize, {"command": "repay"}),
    path("api/v1/loans/<uuid:loan_id>/receipts/<uuid:receipt_id>", settlement.receipt),
    path("api/v1/operations", settlement.operations),
    path("api/v1/operations/<uuid:operation_id>", settlement.operations, name="operation-detail"),
    path("api/v1/reconciliation/runs", evidence.runs),
    path("api/v1/reconciliation/runs/<uuid:record_id>", evidence.runs),
    path("api/v1/reconciliation/exceptions", evidence.exceptions),
    path("api/v1/reconciliation/exceptions/<uuid:record_id>", evidence.exceptions),
    path("api/v1/reconciliation/exceptions/<uuid:record_id>/attestations", evidence.attest),
    path("api/v1/audit/events", evidence.events),
    path("api/v1/audit/events/<uuid:record_id>", evidence.events),
    path("api/v1/audit/journals", evidence.journals),
    path("api/v1/audit/journals/<uuid:record_id>", evidence.journals),
]

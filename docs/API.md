# API and role boundaries

The browser uses JSON under `/api/v1`. Start with `GET /session` to obtain the current session and masked CSRF token. Unsafe requests send the current `X-CSRFToken`. Login rotates the session and token. Business mutations take a UUID `Idempotency-Key`. Writes to an existing aggregate also carry `expected_revision` so a stale view cannot overwrite newer state.

| Route family | Behavior |
| --- | --- |
| `/health`, `/session`, `/session/login`, `/session/logout` | Readiness, session bootstrap, CSRF-protected login and logout. |
| `/applications`, `/applications/{id}` | Borrowers create, read and edit their own drafts. Assigned reviewers read role-appropriate case evidence. |
| `/review-queue`, `/applications/{id}/claim` | Scoped reviewers list and claim submitted, unassigned cases. |
| `/applications/{id}/submit`, `/withdraw`, `/decision`, `/accept` | Submit or withdraw a borrower application, record a staff decision, or accept the current offer. The reviewer supplies the submission identifier and a rationale. Acceptance supplies the offer identifier and terms version. |
| `/loans`, `/loans/{id}`, `/loans/{id}/receipts/{receipt_id}` | Scoped loan and schedule views, amount due, principal outstanding, and confirmed receipt allocation. |
| `/loans/{id}/disbursements`, `/loans/{id}/repayments`, `/operations/{id}` | Scoped operations staff authorize funding, borrowers request permitted repayments, and permitted roles read the operation. A 202 response confirms durable acceptance for processing. The operation state reflects later settlement. |
| `/command-outcomes/{command}` and financial `/seal` routes | Look up an original command key. A financial seal returns an accepted operation or fences an unused key. It cannot cancel an accepted operation. |
| `/reconciliation/runs`, `/reconciliation/exceptions`, `/reconciliation/exceptions/{id}/attestations` | Read scoped cutoffs and exceptions. Operations staff record attestations or escalations. |
| `/audit/events`, `/audit/journals`, `/audit/journals/{id}` | Scoped, read-only evidence. |

Amounts are integers in paise. Business dates use Asia/Kolkata. Lists use scoped cursors. Errors contain `error.code`, `error.message`, optional `error.fields`, a retryability flag, and a correlation ID. Response projections omit fields outside the viewer's authority. Permissions are checked server-side on every request, including command replay.

[URL definitions](../backend/duespan/urls.py) · [Borrower and reviewer projections](../backend/origination/projections.py) · [Settlement views](../backend/settlement/views.py) · [Audit and reconciliation views](../backend/settlement/evidence_views.py)

# Security boundaries

The local stack exposes one loopback HTTPS origin. Caddy supplies the trusted scheme and network context. Django and PostgreSQL listen on the Compose network. Session cookies are Secure, HttpOnly, SameSite=Lax, and host-only. Login and logout use Django’s CSRF protection. Authenticated API responses use private, no-store caching. A shared PostgreSQL throttle serializes login counters across Django processes.

Django checks current grants, scope, ownership, assignment, and lifecycle state on the relevant operations. Borrowers access their own records. Reviewers receive allocated case evidence. Operations can authorize funding in scope and record reconciliation evidence. Auditors have read-only access to scoped evidence.

Database provisioning separates runtime, migration, worker, simulator, and ledger ownership. Runtime cannot directly change posted history or use the simulator schema. Role-scoped projections limit financial evidence returned to different users. Tests exercise scope denial, CSRF, role permissions, stale revisions, and financial races.

Keep generated fixture credentials, databases, local certificates and browser artifacts outside version control. The Compose setup is for synthetic data on a local machine. An exposed service needs independently reviewed access controls, credential lifecycle, monitoring, backup restoration, and incident ownership.

[Application settings](../backend/duespan/settings.py) · [Shared throttle](../backend/origination/login_throttle.py) · [PostgreSQL bootstrap](../infra/db/init.sql)

# Verification

Run the backend tests from a local Compose workspace after database and role initialization:

```powershell
docker compose run --rm --no-deps migrate python manage.py check
docker compose run --rm --no-deps migrate python manage.py makemigrations --check --dry-run
docker compose run --rm --no-deps migrate python manage.py migrate --check
docker compose run --rm --no-deps migrate python manage.py test -v 2
```

Django uses isolated PostgreSQL test databases. Its suite exercises financial calculations, posting permissions, concurrent decisions and repayment, idempotency, reconciliation, and restart recovery. The frontend builds from `frontend/package-lock.json`:

```text
cd frontend
npm ci
npm run typecheck
npm run build
```

To run stateful browser tests, use a disposable local Compose project. Start its stack, stop its continuous worker, and seed a fresh scope as shown in the [demo walkthrough](DEMO.md). Set `M4_BROWSER_FIXTURE` to the JSON after the `M4_FIXTURE ` prefix. Start the worker again and run:

```powershell
docker compose --profile verification run --rm --no-deps --build -e M4_BROWSER_FIXTURE browser
```

The browser container shares the router’s network namespace and trusts the local Caddy CA. Output lives in the ignored `.local/browser/` directory. Browser coverage includes borrower and reviewer journeys, funding, repayment, audit, keyboard focus, and narrow-screen checks.

The [GitHub Actions workflow](../.github/workflows/ci.yml) runs migrations, PostgreSQL tests, TypeScript, the production build, dependency audits, and a history secret scan. It has no deployment job.

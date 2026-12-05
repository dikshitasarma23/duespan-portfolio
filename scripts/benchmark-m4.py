"""Run the approved 50-request, concurrency-five benchmark inside the local browser container."""

import json
import math
import os
import ssl
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import CookieJar
from statistics import median
from time import perf_counter
from urllib.request import HTTPCookieProcessor, HTTPSHandler, Request, build_opener, urlopen
from uuid import uuid4

ORIGIN = "https://localhost:8443"
CA = "/router-data/caddy/pki/authorities/local/root.crt"


def main():
    fixture = json.loads(os.environ["M4_PERFORMANCE_FIXTURE"])
    loans = fixture["loans"]
    if len(loans) < 100 or fixture["statement_rows"] < 1000:
        raise RuntimeError("Benchmark needs at least 100 loans and 1,000 imported statement rows.")
    password = os.environ["DUESPAN_FIXTURE_PASSWORD"]
    context = ssl.create_default_context(cafile=CA)

    def session(role):
        cookies = CookieJar()
        opener = build_opener(HTTPCookieProcessor(cookies), HTTPSHandler(context=context))
        with opener.open(ORIGIN + "/api/v1/session", timeout=10) as response:
            initial = json.load(response)
        request = Request(ORIGIN + "/api/v1/session/login",
                          data=json.dumps({"username": fixture["users"][role], "password": password}).encode(),
                          headers={"Content-Type": "application/json", "X-CSRFToken": initial["csrf_token"],
                                   "Origin": ORIGIN})
        with opener.open(request, timeout=10) as response:
            token = json.load(response)["csrf_token"]
        return {"Cookie": "; ".join(f"{cookie.name}={cookie.value}" for cookie in cookies),
                "X-CSRFToken": token, "Origin": ORIGIN}

    borrower, operator, auditor = (session(role) for role in ("borrower", "operations", "auditor"))
    revisions = {}
    for target in loans[:20]:
        request = Request(f"{ORIGIN}/api/v1/loans/{target}", headers=borrower)
        with urlopen(request, context=context, timeout=10) as response:
            revisions[target] = json.load(response)["revision"]

    requests = []
    for index in range(20):
        loan = loans[index]
        body = json.dumps({"expected_revision": revisions[loan], "currency": "INR", "amount_paise": 1}).encode()
        requests.append(("repay_202", Request(f"{ORIGIN}/api/v1/loans/{loan}/repayments", data=body,
                          headers={**borrower, "Content-Type": "application/json", "Idempotency-Key": str(uuid4())}), 202))
        requests.append(("loan_read", Request(f"{ORIGIN}/api/v1/loans/{loans[20+index]}", headers=borrower), 200))
        if index % 2 == 0:
            route, headers = (("reconciliation/runs", operator) if index % 4 == 0 else ("audit/journals", auditor))
            requests.append((route, Request(f"{ORIGIN}/api/v1/{route}", headers=headers), 200))

    def timed(task):
        label, request, expected = task
        started = perf_counter()
        with urlopen(request, context=context, timeout=12) as response:
            response.read()
            if response.status != expected:
                raise RuntimeError(f"{label}: expected {expected}, received {response.status}")
        return label, (perf_counter() - started) * 1000

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(timed, requests))

    def stats(samples):
        samples.sort()
        return {"count": len(samples), "median_ms": round(median(samples), 3),
                "p95_ms": round(samples[math.ceil(len(samples) * .95) - 1], 3), "max_ms": round(samples[-1], 3)}

    report = {"fixture_loans": len(loans), "statement_rows": fixture["statement_rows"], "concurrency": 5,
              "overall": stats([value for _, value in results])}
    for label in sorted({label for label, _ in results}):
        report[label] = stats([value for kind, value in results if kind == label])
    print(json.dumps(report, indent=2))
    if any(value["p95_ms"] > 2000 for value in report.values() if isinstance(value, dict)):
        raise SystemExit("The two-second p95 target was exceeded.")


if __name__ == "__main__":
    main()

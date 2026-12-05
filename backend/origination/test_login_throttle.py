from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.core.management import call_command
from django.db import OperationalError, connection, connections
from django.test import RequestFactory, TestCase, TransactionTestCase
from django.utils import timezone

from origination.login_throttle import exceeded_login_limit
from origination.models import LoginThrottle


def request_for(address):
    return RequestFactory().post("/api/v1/session/login", REMOTE_ADDR=address)


class LoginThrottleTests(TestCase):
    def test_account_limit_is_case_insensitive_and_resets_after_expiry(self):
        request = request_for("192.0.2.1")
        for _ in range(8):
            self.assertFalse(exceeded_login_limit(request, "synthetic-borrower"))
        self.assertTrue(exceeded_login_limit(request_for("192.0.2.2"), "SYNTHETIC-BORROWER"))
        self.assertFalse(exceeded_login_limit(request, "other-borrower"))
        LoginThrottle.objects.update(window_start=timezone.now() - timedelta(seconds=61))
        self.assertFalse(exceeded_login_limit(request, "synthetic-borrower"))

    def test_network_limit_combines_different_names(self):
        request = request_for("192.0.2.3")
        for number in range(40):
            self.assertFalse(exceeded_login_limit(request, f"borrower-{number}"))
        self.assertTrue(exceeded_login_limit(request, "another-borrower"))
        self.assertFalse(exceeded_login_limit(request_for("192.0.2.4"), "another-borrower"))

    def test_throttle_failure_blocks_authentication_and_returns_503(self):
        with patch("origination.views.exceeded_login_limit", side_effect=OperationalError), \
                patch("origination.views.authenticate") as authenticate:
            response = self.client.post("/api/v1/session/login", {"username": "borrower", "password": "invalid"},
                                        content_type="application/json")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "SERVICE_UNAVAILABLE")
        authenticate.assert_not_called()

    def test_runtime_grants_and_pruning_preserve_recent_buckets(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT has_table_privilege('duespan_runtime', 'origination_loginthrottle', 'SELECT'),
                       has_table_privilege('duespan_runtime', 'origination_loginthrottle', 'INSERT'),
                       has_table_privilege('duespan_runtime', 'origination_loginthrottle', 'UPDATE'),
                       has_table_privilege('duespan_runtime', 'origination_loginthrottle', 'DELETE'),
                       has_table_privilege('duespan_worker', 'origination_loginthrottle', 'INSERT')
            """)
            self.assertEqual(cursor.fetchone(), (True, True, True, False, False))
        LoginThrottle.objects.create(key="expired", window_start=timezone.now() - timedelta(days=2), attempts=1)
        LoginThrottle.objects.create(key="recent", window_start=timezone.now(), attempts=1)
        call_command("prune_login_throttle", verbosity=0)
        self.assertQuerySetEqual(LoginThrottle.objects.values_list("key", flat=True), ["recent"])


class LoginThrottleRaceTests(TransactionTestCase):
    def test_twelve_sessions_share_one_account_budget(self):
        gate = Barrier(12)

        def attempt(_):
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    process = cursor.fetchone()[0]
                gate.wait(timeout=15)
                return process, exceeded_login_limit(request_for("192.0.2.5"), "synthetic-borrower")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(attempt, range(12)))
        self.assertEqual(len({process for process, _ in results}), 12)
        self.assertEqual(sum(deny for _, deny in results), 4)
        self.assertEqual(list(LoginThrottle.objects.values_list("attempts", flat=True)), [12, 12])

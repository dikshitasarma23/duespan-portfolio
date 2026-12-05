import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase

from origination.models import AccessGrant, Application, BorrowerProfile, Scope

PASSWORD = "synthetic-unit-test-password"


class SessionAndScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        scope = Scope.objects.create(code="first")
        second = Scope.objects.create(code="second")
        users = get_user_model()

        def actor(username, role, member_scope=scope):
            user = users.objects.create_user(username, password=PASSWORD)
            AccessGrant.objects.create(user=user, scope=member_scope, role=role)
            return user

        cls.user_a = actor("borrower-a", "borrower")
        cls.user_b = actor("borrower-b", "borrower")
        cls.reviewer = actor("reviewer-a", "reviewer")
        cls.operator = actor("operations-a", "operations")
        cls.outside = actor("borrower-c", "borrower", second)
        profile_a = BorrowerProfile.objects.create(user=cls.user_a, scope=scope, display_name="A")
        profile_b = BorrowerProfile.objects.create(user=cls.user_b, scope=scope, display_name="B")
        profile_c = BorrowerProfile.objects.create(user=cls.outside, scope=second, display_name="C")
        cls.application_a = Application.objects.create(
            borrower=profile_a, scope=scope, assigned_reviewer=cls.reviewer, requested_principal_paise=250_000,
        )
        cls.application_b = Application.objects.create(borrower=profile_b, scope=scope, requested_principal_paise=450_000)
        cls.application_c = Application.objects.create(borrower=profile_c, scope=second)

    def setUp(self):
        cache.clear()
        self.client = Client(enforce_csrf_checks=True, HTTP_HOST="localhost:8443")

    def bootstrap(self):
        response = self.client.get("/api/v1/session", secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        return response.json()["csrf_token"]

    def login(self, token, origin="https://localhost:8443", password=PASSWORD):
        return self.client.post(
            "/api/v1/session/login", data=json.dumps({"username": "borrower-a", "password": password}),
            content_type="application/json", secure=True, HTTP_X_CSRFTOKEN=token, HTTP_ORIGIN=origin,
        )

    def test_unauthenticated_read_denied(self):
        response = self.client.get("/api/v1/applications", secure=True)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "AUTH_REQUIRED")
        self.assertEqual(response["Cache-Control"], "private, no-store")

    def test_csrf_bootstrap_bad_origin_and_credential_error(self):
        self.assertEqual(self.login("").json()["error"]["code"], "CSRF_FAILED")
        token = self.bootstrap()
        self.assertEqual(self.login(token, "https://invalid.example").json()["error"]["code"], "CSRF_FAILED")
        self.assertEqual(self.login(token, password="invalid").json()["error"]["code"], "INVALID_CREDENTIALS")

    def test_login_rotates_session_and_csrf_then_logout_flushes(self):
        anonymous_token = self.bootstrap()
        before = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        response = self.login(anonymous_token)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["user"]["role"], "borrower")
        cookie = response.cookies[settings.SESSION_COOKIE_NAME]
        self.assertNotEqual(cookie.value, before)
        self.assertTrue(cookie["secure"])
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertEqual(cookie["path"], "/")
        self.assertEqual(cookie["domain"], "")
        self.assertNotIn("csrftoken", response.cookies)
        stale = self.client.post("/api/v1/session/logout", secure=True, HTTP_X_CSRFTOKEN=anonymous_token,
                                 HTTP_ORIGIN="https://localhost:8443")
        self.assertEqual(stale.json()["error"]["code"], "CSRF_FAILED")
        fresh = self.client.post("/api/v1/session/logout", secure=True, HTTP_X_CSRFTOKEN=response.json()["csrf_token"],
                                 HTTP_ORIGIN="https://localhost:8443")
        self.assertEqual(fresh.status_code, 204)
        self.assertEqual(self.client.get("/api/v1/applications").status_code, 403)

    def test_borrower_reads_only_own_record(self):
        self.client.force_login(self.user_a)
        response = self.client.get("/api/v1/applications", secure=True)
        self.assertEqual([row["id"] for row in response.json()["items"]], [str(self.application_a.pk)])
        self.assertEqual(self.client.get(f"/api/v1/applications/{self.application_a.pk}").json()["draft"],
                         {"requested_principal_paise": 250_000, "monthly_income_paise": None,
                          "monthly_obligations_paise": None})
        for other in [self.application_b, self.application_c]:
            self.assertEqual(self.client.get(f"/api/v1/applications/{other.pk}").status_code, 404)

    def test_reviewer_assignment_and_role_denial(self):
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.get(f"/api/v1/applications/{self.application_a.pk}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/v1/applications/{self.application_b.pk}").status_code, 404)
        self.client.force_login(self.operator)
        response = self.client.get("/api/v1/applications")
        self.assertEqual(response.json()["error"]["code"], "FORBIDDEN")

    def test_revoked_grant_and_cross_actor_cursor(self):
        self.client.force_login(self.user_a)
        Application.objects.create(borrower=self.application_a.borrower, scope=self.application_a.scope)
        cursor = self.client.get("/api/v1/applications", {"limit": 1}).json()["next_cursor"]
        self.assertEqual(len(self.client.get("/api/v1/applications", {"cursor": cursor}).json()["items"]), 1)
        self.client.force_login(self.user_b)
        self.assertEqual(self.client.get("/api/v1/applications", {"cursor": cursor}).status_code, 400)
        AccessGrant.objects.filter(user=self.user_b).update(active=False)
        self.assertEqual(self.client.get("/api/v1/applications").status_code, 403)
        self.assertFalse(self.client.get("/api/v1/session").json()["authenticated"])

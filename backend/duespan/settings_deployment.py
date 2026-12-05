"""Deployment settings for the private, same-origin reverse proxy."""

import os

from .settings import *  # noqa: F403

ALLOWED_HOSTS = [os.environ["DUESPAN_HOST"]]
if not ALLOWED_HOSTS[0] or "*" in ALLOWED_HOSTS[0]:
    raise ValueError("Deployment requires one explicit HTTPS hostname.")

SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 3600
CSRF_COOKIE_SECURE = True
MIDDLEWARE = [*MIDDLEWARE, "django.middleware.clickjacking.XFrameOptionsMiddleware"]  # noqa: F405

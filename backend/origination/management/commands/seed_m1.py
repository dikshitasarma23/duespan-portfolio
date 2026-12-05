import os
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from origination.models import AccessGrant, Application, BorrowerProfile, Scope


class Command(BaseCommand):
    help = "Seed only the approved synthetic M1 records."

    @transaction.atomic
    def handle(self, *args, **options):
        password = os.environ.get("DUESPAN_FIXTURE_PASSWORD", "")
        if len(password) < 12:
            raise CommandError("Set a local synthetic DUESPAN_FIXTURE_PASSWORD of at least 12 characters.")
        scope, _ = Scope.objects.get_or_create(code="duespan-m1")
        users = get_user_model()
        for index, (username, name, role) in enumerate(
            [
                ("borrower-a", "Demo Borrower A", AccessGrant.Role.BORROWER),
                ("borrower-b", "Demo Borrower B", AccessGrant.Role.BORROWER),
                ("reviewer-a", "Demo Reviewer", AccessGrant.Role.REVIEWER),
                ("operations-a", "Demo Operator", AccessGrant.Role.OPERATIONS),
                ("auditor-a", "Demo Auditor", AccessGrant.Role.AUDITOR),
                ("borrower-c", "Demo Funding Borrower", AccessGrant.Role.BORROWER),
            ],
            start=1,
        ):
            user, created = users.objects.get_or_create(username=username, defaults={"first_name": name})
            if created or not user.check_password(password):
                user.set_password(password)
                user.save(update_fields=["password"])
            AccessGrant.objects.update_or_create(user=user, defaults={"scope": scope, "role": role, "active": True})
            if role == AccessGrant.Role.BORROWER:
                profile, _ = BorrowerProfile.objects.get_or_create(user=user, defaults={
                    "scope": scope, "display_name": name,
                })
                Application.objects.get_or_create(
                    pk=UUID(int=index),
                    defaults={"scope": scope, "borrower": profile, "requested_principal_paise": index * 250_000},
                )
        self.stdout.write(self.style.SUCCESS("M1 synthetic fixtures are available."))

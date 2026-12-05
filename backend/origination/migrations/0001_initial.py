import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("sessions", "0001_initial"),
    ]
    operations = [
        migrations.CreateModel(
            name="Scope",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("code", models.SlugField(max_length=40, unique=True)),
            ],
        ),
        migrations.CreateModel(
            name="AccessGrant",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("role", models.CharField(choices=[
                    ("borrower", "Borrower"), ("reviewer", "Reviewer"),
                    ("operations", "Operations"), ("auditor", "Auditor"),
                ], max_length=12)),
                ("active", models.BooleanField(default=True)),
                ("scope", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="origination.scope")),
                ("user", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name="BorrowerProfile",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("display_name", models.CharField(max_length=100)),
                ("rail_account_ref", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("scope", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="origination.scope")),
                ("user", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name="Application",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("state", models.CharField(default="draft", max_length=24)),
                ("revision", models.PositiveIntegerField(default=0)),
                ("requested_principal_paise", models.PositiveBigIntegerField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("assigned_reviewer", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("borrower", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="origination.borrowerprofile")),
                ("scope", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="origination.scope")),
            ],
            options={
                "indexes": [
                    models.Index(fields=["borrower", "-updated_at", "-id"], name="applications_borrower_cursor"),
                    models.Index(fields=["scope", "state"], name="applications_scope_state"),
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(requested_principal_paise__lte=9_007_199_254_740_991),
                        name="application_safe_paise",
                    ),
                ],
            },
        ),
    ]

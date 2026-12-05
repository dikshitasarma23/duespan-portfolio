import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True
    dependencies = [("origination", "0001_initial")]
    operations = [
        migrations.CreateModel(
            name="Account",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("code", models.SlugField(max_length=40)),
                ("currency", models.CharField(default="INR", max_length=3)),
                ("scope", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="origination.scope")),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("scope", "code"), name="ledger_account_scope_code"),
                models.CheckConstraint(condition=models.Q(currency="INR"), name="ledger_account_inr"),
            ]},
        ),
        migrations.CreateModel(
            name="Journal",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("economic_reference", models.CharField(max_length=128, unique=True)),
                ("origin_id", models.UUIDField()),
                ("effective_date", models.DateField()),
                ("booked_at", models.DateTimeField(auto_now_add=True)),
                ("currency", models.CharField(default="INR", max_length=3)),
                ("scope", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="origination.scope")),
            ],
            options={"constraints": [
                models.CheckConstraint(condition=models.Q(currency="INR"), name="ledger_journal_inr"),
                models.CheckConstraint(condition=~models.Q(economic_reference=""), name="ledger_reference_nonempty"),
            ]},
        ),
        migrations.CreateModel(
            name="JournalLine",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("number", models.PositiveIntegerField()),
                ("side", models.CharField(choices=[("D", "Debit"), ("C", "Credit")], max_length=1)),
                ("amount_paise", models.BigIntegerField()),
                ("account", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="ledger.account")),
                ("journal", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="lines", to="ledger.journal")),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("journal", "number"), name="ledger_line_number"),
                models.CheckConstraint(condition=models.Q(number__gt=0), name="ledger_line_number_positive"),
                models.CheckConstraint(condition=models.Q(amount_paise__gt=0), name="ledger_line_paise_positive"),
                models.CheckConstraint(condition=models.Q(side__in=["D", "C"]), name="ledger_line_side"),
            ]},
        ),
    ]

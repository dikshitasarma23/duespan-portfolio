from uuid import uuid4

from django.db import models


class Account(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    scope = models.ForeignKey("origination.Scope", on_delete=models.PROTECT)
    code = models.SlugField(max_length=40)
    currency = models.CharField(max_length=3, default="INR")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["scope", "code"], name="ledger_account_scope_code"),
            models.CheckConstraint(condition=models.Q(currency="INR"), name="ledger_account_inr"),
        ]


class Journal(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    scope = models.ForeignKey("origination.Scope", on_delete=models.PROTECT)
    economic_reference = models.CharField(max_length=128, unique=True)
    origin_id = models.UUIDField()
    effective_date = models.DateField()
    booked_at = models.DateTimeField(auto_now_add=True)
    currency = models.CharField(max_length=3, default="INR")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(currency="INR"), name="ledger_journal_inr"),
            models.CheckConstraint(condition=~models.Q(economic_reference=""), name="ledger_reference_nonempty"),
        ]


class JournalLine(models.Model):
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name="lines")
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    number = models.PositiveIntegerField()
    side = models.CharField(max_length=1, choices=[("D", "Debit"), ("C", "Credit")])
    amount_paise = models.BigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["journal", "number"], name="ledger_line_number"),
            models.CheckConstraint(condition=models.Q(number__gt=0), name="ledger_line_number_positive"),
            models.CheckConstraint(condition=models.Q(amount_paise__gt=0), name="ledger_line_paise_positive"),
            models.CheckConstraint(condition=models.Q(side__in=["D", "C"]), name="ledger_line_side"),
        ]

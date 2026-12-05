from uuid import uuid4

from django.conf import settings
from django.db import models

from origination.models import Loan


class Operation(models.Model):
    class Kind(models.TextChoices):
        DISBURSEMENT = "disbursement"
        REPAYMENT = "repayment"

    class Status(models.TextChoices):
        PENDING = "pending"
        UNKNOWN = "unknown"
        CONFIRMED = "confirmed"
        FAILED = "definitively_failed"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    loan = models.ForeignKey(Loan, on_delete=models.PROTECT, related_name="disbursements")
    kind = models.CharField(max_length=16, choices=Kind, default=Kind.DISBURSEMENT)
    initiator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    source = models.UUIDField()
    destination = models.UUIDField()
    amount_paise = models.BigIntegerField()
    requested_at = models.DateTimeField()
    updated_at = models.DateTimeField()
    status = models.CharField(max_length=24, choices=Status, default=Status.PENDING)
    message_code = models.CharField(max_length=40, default="TRANSFER_PENDING")
    recovered = models.BooleanField(default=False)
    rail_reference = models.UUIDField(unique=True, null=True)
    rail_position = models.BigIntegerField(null=True)
    settled_at = models.DateTimeField(null=True)
    journal = models.OneToOneField("ledger.Journal", on_delete=models.PROTECT, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["loan"], condition=models.Q(kind="disbursement") & ~models.Q(status="definitively_failed"),
                                    name="m4_one_funding_per_loan"),
            models.UniqueConstraint(fields=["loan"], condition=models.Q(kind="repayment", status__in=["pending", "unknown"]),
                                    name="m4_one_repayment_hold"),
            models.CheckConstraint(condition=models.Q(kind__in=["disbursement", "repayment"]), name="m4_operation_kind"),
            models.CheckConstraint(condition=models.Q(amount_paise__gt=0, amount_paise__lte=9007199254740991),
                                   name="m3_positive_transfer"),
            models.CheckConstraint(condition=(
                models.Q(status="confirmed", rail_reference__isnull=False, rail_position__gt=0,
                         rail_position__isnull=False, journal__isnull=False, settled_at__isnull=False)
                | models.Q(status__in=["pending", "unknown", "definitively_failed"], rail_reference__isnull=True,
                           rail_position__isnull=True, journal__isnull=True, settled_at__isnull=True)
            ), name="m3_effect_requires_evidence"),
        ]


class WorkItem(models.Model):
    operation = models.OneToOneField(Operation, on_delete=models.PROTECT, primary_key=True, related_name="work")
    state = models.CharField(max_length=12, default="ready")
    run_at = models.DateTimeField()
    lease_token = models.UUIDField(null=True)
    lease_until = models.DateTimeField(null=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    lookup_only = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["state", "run_at"], name="m3_work_due")]
        constraints = [models.CheckConstraint(condition=(
            models.Q(state="leased", lease_token__isnull=False, lease_until__isnull=False)
            | models.Q(state__in=["ready", "complete", "attention"], lease_token__isnull=True, lease_until__isnull=True)
        ), name="m3_work_lease_shape")]


class Installment(models.Model):
    loan = models.ForeignKey(Loan, on_delete=models.PROTECT, related_name="installments")
    number = models.PositiveSmallIntegerField()
    due_date = models.DateField()
    principal_paise = models.BigIntegerField()
    interest_paise = models.BigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["loan", "number"], name="m3_installment_number_unique"),
            models.UniqueConstraint(fields=["loan", "due_date"], name="m3_installment_date_unique"),
            models.CheckConstraint(condition=models.Q(number__gt=0, principal_paise__gt=0, interest_paise__gte=0),
                                   name="m3_installment_positive"),
        ]


class IntentReceipt(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    key = models.UUIDField()
    command = models.CharField(max_length=10, default="disburse")
    loan = models.ForeignKey(Loan, on_delete=models.PROTECT)
    fingerprint = models.CharField(max_length=64, blank=True)
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, null=True)
    revision = models.PositiveIntegerField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["actor", "command", "key"], name="m4_unique_intent_key"),
            models.CheckConstraint(condition=(
                models.Q(operation__isnull=True, revision__isnull=True, fingerprint="")
                | (models.Q(operation__isnull=False, revision__isnull=False) & ~models.Q(fingerprint=""))
            ), name="m3_intent_receipt_shape"),
        ]


class PaymentPart(models.Model):
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, related_name="parts")
    installment = models.ForeignKey(Installment, on_delete=models.PROTECT, related_name="payment_parts")
    principal_paise = models.BigIntegerField()
    interest_paise = models.BigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["operation", "installment"], name="m4_unique_payment_part"),
            models.CheckConstraint(condition=models.Q(principal_paise__gte=0, interest_paise__gte=0)
                                   & (models.Q(principal_paise__gt=0) | models.Q(interest_paise__gt=0)),
                                   name="m4_positive_payment_part"),
        ]


class ReconciliationRun(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    scope = models.ForeignKey("origination.Scope", on_delete=models.PROTECT)
    cutoff_position = models.BigIntegerField()
    complete = models.BooleanField(default=False)
    updated_at = models.DateTimeField()
    totals = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["scope", "cutoff_position"], name="m4_unique_cutoff")]
        indexes = [models.Index(fields=["scope", "complete", "-cutoff_position"], name="m4_scope_watermark")]


class StatementMovement(models.Model):
    scope = models.ForeignKey("origination.Scope", on_delete=models.PROTECT)
    position = models.BigIntegerField()
    reference = models.UUIDField()
    operation_id = models.UUIDField()
    facts = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["scope", "position"], name="m4_statement_position"),
            models.UniqueConstraint(fields=["scope", "reference"], name="m4_statement_reference"),
            models.UniqueConstraint(fields=["scope", "operation_id"], name="m4_statement_operation"),
        ]


class ReconciliationMatch(models.Model):
    movement = models.OneToOneField(StatementMovement, on_delete=models.PROTECT)
    operation = models.OneToOneField(Operation, on_delete=models.PROTECT)
    journal = models.OneToOneField("ledger.Journal", on_delete=models.PROTECT)


class ReconciliationException(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    scope = models.ForeignKey("origination.Scope", on_delete=models.PROTECT)
    run = models.ForeignKey(ReconciliationRun, on_delete=models.PROTECT)
    loan = models.ForeignKey(Loan, on_delete=models.PROTECT, null=True)
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, null=True)
    evidence_ref = models.CharField(max_length=48)
    kind = models.CharField(max_length=32)
    status = models.CharField(max_length=12, default="open")
    revision = models.PositiveIntegerField(default=0)
    observed_at = models.DateTimeField()
    application = models.JSONField(default=dict)
    simulator = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["scope", "kind", "evidence_ref"], name="m4_stable_exception")]
        indexes = [models.Index(fields=["scope", "status", "-observed_at"], name="m4_exception_scope_status")]


class Attestation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    exception = models.ForeignKey(ReconciliationException, on_delete=models.PROTECT, related_name="attestations")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    key = models.UUIDField()
    fingerprint = models.CharField(max_length=64)
    action = models.CharField(max_length=12)
    reason = models.CharField(max_length=500)
    occurred_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["actor", "key"], name="m4_unique_attestation_key")]

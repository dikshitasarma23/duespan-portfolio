from uuid import uuid4

from django.conf import settings
from django.db import models


class LoginThrottle(models.Model):
    key = models.CharField(max_length=80, primary_key=True)
    window_start = models.DateTimeField(db_index=True)
    attempts = models.PositiveSmallIntegerField()


class Scope(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    code = models.SlugField(max_length=40, unique=True)


class AccessGrant(models.Model):
    class Role(models.TextChoices):
        BORROWER = "borrower"
        REVIEWER = "reviewer"
        OPERATIONS = "operations"
        AUDITOR = "auditor"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    scope = models.ForeignKey(Scope, on_delete=models.PROTECT)
    role = models.CharField(max_length=12, choices=Role)
    active = models.BooleanField(default=True)


class BorrowerProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    scope = models.ForeignKey(Scope, on_delete=models.PROTECT)
    display_name = models.CharField(max_length=100)
    rail_account_ref = models.UUIDField(default=uuid4, unique=True, editable=False)


class Application(models.Model):
    class State(models.TextChoices):
        DRAFT = "draft"
        SUBMITTED = "submitted"
        UNDER_REVIEW = "under_review"
        CHANGES_REQUESTED = "changes_requested"
        OFFERED = "offered"
        DECLINED = "declined"
        WITHDRAWN = "withdrawn"
        ACCEPTED = "accepted"
        EXPIRED = "expired"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    scope = models.ForeignKey(Scope, on_delete=models.PROTECT)
    borrower = models.ForeignKey(BorrowerProfile, on_delete=models.PROTECT)
    assigned_reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
    )
    state = models.CharField(max_length=24, choices=State, default=State.DRAFT)
    revision = models.PositiveIntegerField(default=0)
    requested_principal_paise = models.PositiveBigIntegerField(null=True, blank=True)
    monthly_income_paise = models.PositiveBigIntegerField(null=True, blank=True)
    monthly_obligations_paise = models.PositiveBigIntegerField(null=True, blank=True)
    current_submission = models.ForeignKey("Submission", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    current_offer = models.ForeignKey("Offer", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["borrower", "-updated_at", "-id"], name="applications_borrower_cursor"),
            models.Index(fields=["scope", "state"], name="applications_scope_state"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(requested_principal_paise__lte=9_007_199_254_740_991),
                name="application_safe_paise",
            ),
            models.CheckConstraint(
                condition=models.Q(monthly_income_paise__lte=9_007_199_254_740_991),
                name="application_income_safe_paise",
            ),
            models.CheckConstraint(
                condition=models.Q(monthly_obligations_paise__lte=9_007_199_254_740_991),
                name="application_debt_safe_paise",
            ),
            models.CheckConstraint(condition=models.Q(state__in=[
                "draft", "submitted", "under_review", "changes_requested", "offered",
                "declined", "withdrawn", "accepted", "expired",
            ]), name="application_valid_state"),
        ]


class ProductVersion(models.Model):
    version = models.PositiveIntegerField(primary_key=True)
    min_principal_paise = models.PositiveBigIntegerField()
    max_principal_paise = models.PositiveBigIntegerField()
    annual_rate_bps = models.PositiveIntegerField()
    term = models.PositiveSmallIntegerField()
    fee_paise = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(term__gt=0, fee_paise=0), name="m2_fixed_product_terms"),
            models.CheckConstraint(
                condition=models.Q(min_principal_paise__gt=0, max_principal_paise__gte=models.F("min_principal_paise")),
                name="m2_product_bounds",
            ),
        ]


class PolicyVersion(models.Model):
    version = models.PositiveIntegerField(primary_key=True)
    engine_version = models.PositiveSmallIntegerField(default=1)
    recommended_max_percent = models.PositiveSmallIntegerField()
    eligible_max_percent = models.PositiveSmallIntegerField()

    class Meta:
        constraints = [models.CheckConstraint(
            condition=models.Q(recommended_max_percent__gt=0, eligible_max_percent__lte=100,
                               eligible_max_percent__gte=models.F("recommended_max_percent")),
            name="m2_policy_threshold_order",
        )]


class Submission(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    application = models.ForeignKey(Application, on_delete=models.PROTECT)
    ordinal = models.PositiveIntegerField()
    product_version = models.ForeignKey(ProductVersion, on_delete=models.PROTECT)
    policy_version = models.ForeignKey(PolicyVersion, on_delete=models.PROTECT)
    frozen_inputs = models.JSONField()
    submitted_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["application", "ordinal"], name="m2_submission_ordinal")]


class Assessment(models.Model):
    class Result(models.TextChoices):
        NEEDS_CORRECTION = "needs_correction"
        INELIGIBLE = "ineligible"
        MANUAL_REVIEW = "manual_review"
        RECOMMENDED = "recommended"

    submission = models.OneToOneField(Submission, on_delete=models.PROTECT, related_name="assessment")
    largest_installment_paise = models.PositiveBigIntegerField(null=True)
    ratio_numerator = models.PositiveBigIntegerField(null=True)
    ratio_denominator = models.PositiveBigIntegerField(null=True)
    result = models.CharField(max_length=24, choices=Result)
    reasons = models.JSONField()
    evaluated_at = models.DateTimeField()


class ReviewDecision(models.Model):
    class Disposition(models.TextChoices):
        APPROVE = "approve"
        DECLINE = "decline"
        REQUEST_CORRECTION = "request_correction"

    submission = models.OneToOneField(Submission, on_delete=models.PROTECT, related_name="decision")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    disposition = models.CharField(max_length=24, choices=Disposition)
    reason = models.CharField(max_length=500)
    exception_reason = models.CharField(max_length=500, blank=True)
    decided_at = models.DateTimeField()


class Offer(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    submission = models.OneToOneField(Submission, on_delete=models.PROTECT, related_name="offer")
    terms_version = models.PositiveIntegerField()
    terms = models.JSONField()
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()

    class Meta:
        constraints = [models.CheckConstraint(
            condition=models.Q(expires_at__gt=models.F("issued_at")), name="m2_offer_expiry_after_issue",
        )]


class Loan(models.Model):
    class State(models.TextChoices):
        AWAITING = "awaiting_disbursement"
        PENDING = "disbursement_pending"
        ACTIVE = "active"
        CLOSED = "closed"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    application = models.OneToOneField(Application, on_delete=models.PROTECT)
    offer = models.OneToOneField(Offer, on_delete=models.PROTECT)
    scope = models.ForeignKey(Scope, on_delete=models.PROTECT)
    borrower = models.ForeignKey(BorrowerProfile, on_delete=models.PROTECT)
    rail_account_ref = models.UUIDField()
    state = models.CharField(max_length=24, choices=State, default=State.AWAITING)
    revision = models.PositiveIntegerField(default=0)
    accepted_at = models.DateTimeField()
    activated_at = models.DateTimeField(null=True)
    closed_at = models.DateTimeField(null=True)
    closed_cutoff = models.BigIntegerField(null=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=(
            models.Q(state__in=["awaiting_disbursement", "disbursement_pending"], activated_at__isnull=True,
                     closed_at__isnull=True, closed_cutoff__isnull=True)
            | models.Q(state="active", activated_at__isnull=False, closed_at__isnull=True, closed_cutoff__isnull=True)
            | models.Q(state="closed", activated_at__isnull=False, closed_at__isnull=False,
                       closed_cutoff__isnull=False, closed_cutoff__gt=0)
        ), name="m4_loan_state_shape")]


class CommandReceipt(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    command = models.CharField(max_length=32)
    key = models.UUIDField()
    target = models.ForeignKey(Application, on_delete=models.PROTECT)
    fingerprint = models.CharField(max_length=64)
    response_status = models.PositiveSmallIntegerField()
    result = models.JSONField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["actor", "command", "key"], name="m2_unique_command_receipt")]


class AuditEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    application = models.ForeignKey(Application, on_delete=models.PROTECT, related_name="audit_events", null=True)
    scope = models.ForeignKey(Scope, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True)
    actor_role = models.CharField(max_length=16)
    action = models.CharField(max_length=32)
    outcome = models.CharField(max_length=24)
    correlation_id = models.UUIDField()
    occurred_at = models.DateTimeField()
    policy_version = models.ForeignKey(PolicyVersion, on_delete=models.PROTECT, null=True)
    references = models.JSONField(default=dict)

    class Meta:
        indexes = [models.Index(fields=["scope", "occurred_at", "id"], name="m2_audit_scope_order")]
        constraints = [models.CheckConstraint(
            condition=models.Q(application__isnull=False) | models.Q(references__has_key="exception_id"),
            name="audit_requires_case_or_exception",
        )]

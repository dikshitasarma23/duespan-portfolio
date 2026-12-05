from uuid import uuid4

from django.db import connection
from django.db.models import BigIntegerField, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from ledger.models import JournalLine
from origination.commands import CommandError
from settlement.models import Operation


def installment_rows(loan):
    applied = Q(payment_parts__operation__status=Operation.Status.CONFIRMED)
    return loan.installments.annotate(
        paid_principal=Coalesce(Sum("payment_parts__principal_paise", filter=applied), 0, output_field=BigIntegerField()),
        paid_interest=Coalesce(Sum("payment_parts__interest_paise", filter=applied), 0, output_field=BigIntegerField()),
    ).order_by("number")


def reserve(loan, today, amount):
    parts = []
    remaining = amount
    for row in installment_rows(loan).filter(due_date__lte=today):
        interest = min(remaining, row.interest_paise - row.paid_interest)
        remaining -= interest
        principal = min(remaining, row.principal_paise - row.paid_principal)
        remaining -= principal
        if principal or interest:
            parts.append({"installment_id": row.pk, "principal_paise": principal, "interest_paise": interest})
        if not remaining:
            return parts
    raise CommandError(400, "AMOUNT_EXCEEDS_DUE", "Repayment cannot exceed outstanding installments due today.")


def book_interest(loan, business_date):
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.duespan_book_due_interest(%s, %s)", [loan.pk, business_date])


def post_repayment(operation, movement):
    business_date = timezone.localdate(movement.settled_at)
    book_interest(operation.loan, business_date)
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.duespan_post_repayment(%s, %s, %s, %s)",
                       [operation.pk, uuid4(), movement.reference, business_date])
        return cursor.fetchone()[0]


def balance(loan, code):
    lines = JournalLine.objects.filter(account__scope_id=loan.scope_id, account__code=code)
    sums = lines.aggregate(debits=Sum("amount_paise", filter=Q(side="D")),
                           credits=Sum("amount_paise", filter=Q(side="C")))
    return (sums["debits"] or 0) - (sums["credits"] or 0)


def receipt_record(operation):
    return {
        "id": str(operation.pk), "loan_id": str(operation.loan_id), "operation_id": str(operation.pk),
        "settled_at": operation.settled_at, "amount_paise": operation.amount_paise, "currency": "INR",
        "allocations": [{
            "installment_number": part.installment.number,
            "principal_paise": part.principal_paise, "interest_paise": part.interest_paise,
        } for part in operation.parts.select_related("installment").order_by("installment__number")],
    }

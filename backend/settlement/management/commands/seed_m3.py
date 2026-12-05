from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.utils import timezone
from uuid import uuid4

from ledger.models import Account, Journal
from ledger.posting import post_opening_balance
from origination.models import Scope
from settlement.rail import lender_account

SEED_CASH_PAISE = 100_000_000


def seed_scope(scope, cash=SEED_CASH_PAISE):
    with transaction.atomic():
        for code in ("simulated-cash", "opening-equity"):
            Account.objects.get_or_create(scope=scope, code=code)
        if not Journal.objects.filter(economic_reference=f"opening:{scope.pk}").exists():
            post_opening_balance(scope_id=scope.pk, origin_id=uuid4(),
                                 effective_date=timezone.localdate(), amount_paise=cash)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("INSERT INTO rail.cursor (scope) VALUES (%s) ON CONFLICT DO NOTHING", [scope.pk])
        cursor.execute("""INSERT INTO rail.account (id, scope, kind, balance_paise)
                       VALUES (%s, %s, 'lender', %s) ON CONFLICT DO NOTHING""",
                       [lender_account(scope.pk), scope.pk, cash])
        cursor.executemany("""INSERT INTO rail.account (id, scope, kind, balance_paise)
                           VALUES (%s, %s, 'borrower', 0) ON CONFLICT DO NOTHING""",
                           [(account, scope.pk) for account in scope.borrowerprofile_set.values_list(
                               "rail_account_ref", flat=True)])
        cursor.execute("""
            WITH seeded AS (
                INSERT INTO rail.borrower_fixture_funding (account)
                SELECT id FROM rail.account WHERE scope=%s AND kind='borrower'
                ON CONFLICT DO NOTHING RETURNING account
            )
            UPDATE rail.account SET balance_paise=balance_paise+10000000
            WHERE id IN (SELECT account FROM seeded)
        """, [scope.pk])


class Command(BaseCommand):
    help = "Provision opening cash and simulator accounts for the synthetic demo scope."

    def handle(self, *args, **options):
        seed_scope(Scope.objects.get(code="duespan-m1"))
        self.stdout.write(self.style.SUCCESS("M3 synthetic opening balances and rail accounts are available."))

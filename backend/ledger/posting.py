from uuid import uuid4

from django.db import connection, transaction


@transaction.atomic
def post_opening_balance(*, scope_id, origin_id, effective_date, amount_paise):
    """Book a synthetic opening position through the database-owned posting path."""
    if type(amount_paise) is not int or not 0 < amount_paise <= 9_007_199_254_740_991:
        raise ValueError("The opening amount must be positive integer paise in range.")
    journal_id = uuid4()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.duespan_post_opening(%s, %s, %s, %s, %s)",
            [journal_id, scope_id, origin_id, effective_date, amount_paise],
        )
        return cursor.fetchone()[0]

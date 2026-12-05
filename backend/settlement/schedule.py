from calendar import monthrange
from datetime import date
from decimal import Decimal, localcontext

from origination.affordability import installment_amounts
from settlement.models import Installment


class ScheduleMismatch(Exception):
    pass


def installments_for(loan, business_date):
    terms = loan.offer.terms
    principal = terms["principal_paise"]
    term = terms["term"]
    regular = terms["regular_installment_paise"]
    with localcontext() as context:
        context.prec = 48
        rate = Decimal(terms["annual_rate_bps"]) / 120_000
        amounts = installment_amounts(principal, rate, term, regular)
    if (not amounts or sum(amounts[-1]) != terms["final_installment_paise"]
            or sum(map(sum, amounts)) + terms["fee_paise"] != terms["total_paise"]):
        raise ScheduleMismatch("Accepted terms do not match the amortization schedule.")
    schedule = []
    for number, (part, interest) in enumerate(amounts, 1):
        year, month_index = divmod(business_date.year * 12 + business_date.month - 1 + number, 12)
        month = month_index + 1
        due = date(year, month, min(business_date.day, monthrange(year, month)[1]))
        schedule.append(Installment(loan=loan, number=number, due_date=due,
                                    principal_paise=part, interest_paise=interest))
    return schedule

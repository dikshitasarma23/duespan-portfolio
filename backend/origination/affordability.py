from decimal import ROUND_HALF_UP, Decimal, localcontext

from origination.models import Assessment

MONEY_FIELDS = ("requested_principal_paise", "monthly_income_paise", "monthly_obligations_paise")
MAX_SAFE_PAISE = 9_007_199_254_740_991


def draft_values(application):
    return {field: getattr(application, field) for field in MONEY_FIELDS}


def rounded_paise(value):
    return int(Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def installment_amounts(principal, rate, term, regular):
    remaining = principal
    rows = []
    for number in range(1, term + 1):
        interest = rounded_paise(remaining * rate)
        part = remaining if number == term else regular - interest
        if part <= 0 or (number < term and part >= remaining):
            return None
        rows.append((part, interest))
        remaining -= part
    return rows


def offer_terms(principal, product):
    if principal is None or not product.min_principal_paise <= principal <= product.max_principal_paise:
        return None
    with localcontext() as context:
        context.prec = 48
        rate = Decimal(product.annual_rate_bps) / 120_000
        term = product.term
        regular = rounded_paise(principal * rate / (1 - (1 + rate) ** -term) if rate else Decimal(principal) / term)
        rows = installment_amounts(principal, rate, term, regular)
        if rows is None:
            return None
        final = sum(rows[-1])
        total = regular * (term - 1) + final + product.fee_paise
        if not 0 < final <= total <= MAX_SAFE_PAISE:
            return None
    return {
        "currency": "INR", "principal_paise": principal, "annual_rate_bps": product.annual_rate_bps,
        "term": term, "fee_paise": product.fee_paise, "regular_installment_paise": regular,
        "final_installment_paise": final, "total_paise": total,
    }


def evaluate_v1(inputs, product, policy):
    if policy.engine_version != 1:
        raise ValueError("Unsupported underwriting evaluator version.")
    principal, income, obligations = (inputs[field] for field in MONEY_FIELDS)
    reasons = [{"code": "MISSING_INPUT", "values": {"field": field}} for field in MONEY_FIELDS if inputs[field] is None]
    if income == 0:
        reasons.append({"code": "NONPOSITIVE_INCOME", "values": {}})
    if obligations is not None and obligations < 0:
        reasons.append({"code": "NEGATIVE_OBLIGATIONS", "values": {}})
    result = {
        "result": Assessment.Result.NEEDS_CORRECTION, "reasons": reasons,
        "largest_installment_paise": None, "ratio_numerator": None, "ratio_denominator": None,
    }
    if reasons:
        return result
    terms = offer_terms(principal, product)
    if terms is None:
        bounds_hit = not product.min_principal_paise <= principal <= product.max_principal_paise
        return {**result, "result": Assessment.Result.INELIGIBLE,
                "reasons": [{"code": "OUTSIDE_PRODUCT_BOUNDS" if bounds_hit else "SCHEDULE_INFEASIBLE",
                             "values": {"minimum_paise": product.min_principal_paise,
                                        "maximum_paise": product.max_principal_paise}}]}
    installment = max(terms["regular_installment_paise"], terms["final_installment_paise"])
    numerator = obligations + installment
    if 100 * numerator > income * policy.eligible_max_percent:
        outcome, code, limit = Assessment.Result.INELIGIBLE, "ABOVE_ELIGIBILITY_LIMIT", policy.eligible_max_percent
    elif 100 * numerator > income * policy.recommended_max_percent:
        outcome, code, limit = Assessment.Result.MANUAL_REVIEW, "MANUAL_REVIEW_BAND", policy.recommended_max_percent
    else:
        outcome, code, limit = Assessment.Result.RECOMMENDED, "WITHIN_RECOMMENDED_LIMIT", policy.recommended_max_percent
    return {
        "result": outcome, "largest_installment_paise": installment,
        "ratio_numerator": numerator, "ratio_denominator": income,
        "reasons": [{"code": code, "values": {"threshold_percent": limit}}],
    }


def display_ratio(assessment):
    if assessment.ratio_denominator is None:
        return None
    return str((Decimal(assessment.ratio_numerator) * 100 / assessment.ratio_denominator)
               .quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

"""Currency, in one place, pinned and dated.

Foreign budgets convert **once, at parse time**, and everything downstream is ₹. The
alternative — carrying a currency around and converting where it's needed — means every
agent has an opportunity to convert twice, or not at all, and a budget that is silently
5× wrong is the one failure mode this system is least able to detect.

Conversion is Python, never the LLM. Not because a model can't multiply, but because it
can multiply by a rate it half-remembers from training, and the result looks exactly like
a correct one.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from planner.config import FX_RATE_DATE, USD_TO_INR

#: Pinned against USD_TO_INR so there is one rate to update, not four.
RATES_TO_INR: dict[str, Decimal] = {
    "INR": Decimal("1"),
    "USD": Decimal(str(USD_TO_INR)),
    "EUR": Decimal(str(USD_TO_INR)) * Decimal("1.08"),
    "GBP": Decimal(str(USD_TO_INR)) * Decimal("1.27"),
}

#: What the user might have typed. "₹"/"Rs"/"INR" all mean the same thing.
SYMBOLS: dict[str, str] = {
    "₹": "INR", "rs": "INR", "rs.": "INR", "inr": "INR", "rupees": "INR", "rupee": "INR",
    "$": "USD", "usd": "USD", "dollars": "USD", "dollar": "USD",
    "€": "EUR", "eur": "EUR", "euros": "EUR", "euro": "EUR",
    "£": "GBP", "gbp": "GBP", "pounds": "GBP", "pound": "GBP",
}

#: A budget in a foreign currency means a foreign traveller — who pays foreigner rates
#: at every monument in India. This is an *inference*, and it moves the activities
#: budget ~5×, so it is always recorded in `unstated` rather than treated as a fact.
FOREIGN = {"USD", "EUR", "GBP"}


class UnknownCurrency(ValueError):
    """A currency we hold no rate for. Better to stop than to invent an exchange rate."""


@dataclass(frozen=True)
class Converted:
    inr: Decimal
    note: str | None  # None when the user already spoke in ₹ — nothing to disclose
    implies_foreigner: bool


def to_inr(amount: Decimal, currency: str) -> Converted:
    code = normalize(currency)
    if code not in RATES_TO_INR:
        raise UnknownCurrency(
            f"No pinned rate for {currency!r}. Known: {', '.join(sorted(RATES_TO_INR))}."
        )

    rate = RATES_TO_INR[code]
    inr = (amount * rate).quantize(Decimal("1"))
    if code == "INR":
        return Converted(inr=inr, note=None, implies_foreigner=False)

    return Converted(
        inr=inr,
        note=(
            f"user said {SYMBOL_FOR.get(code, code)}{amount:,.0f}; "
            f"converted at ₹{rate:,.2f}/{code} (rate pinned {FX_RATE_DATE})"
        ),
        implies_foreigner=code in FOREIGN,
    )


SYMBOL_FOR = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}


def normalize(currency: str) -> str:
    c = (currency or "").strip().lower()
    return SYMBOLS.get(c, c.upper())

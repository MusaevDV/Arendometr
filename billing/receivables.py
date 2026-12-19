"""Реестр дебиторки: зачёт оплат и возраст долга.

Оплату можно привязать к начислению (``Payment.accrual``) или внести только по
договору. В реестре учитываются оба вида: сначала оплата закрывает указанное
начисление, а остаток и платежи без привязки распределяются по самым старым
открытым начислениям договора (FIFO).
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from django.utils import timezone

ZERO = Decimal("0.00")

BUCKETS = (
    ("current", "Не просрочено"),
    ("days_1_30", "1–30 дней"),
    ("days_31_60", "31–60 дней"),
    ("days_61_90", "61–90 дней"),
    ("days_90_plus", "90+ дней"),
)


def _bucket_for(days: int) -> str:
    if days <= 0:
        return "current"
    if days <= 30:
        return "days_1_30"
    if days <= 60:
        return "days_31_60"
    if days <= 90:
        return "days_61_90"
    return "days_90_plus"


@dataclass
class ReceivableRow:
    contract: object
    accrued: Decimal
    paid: Decimal
    debt: Decimal
    advance: Decimal
    overdue: Decimal
    buckets: dict[str, Decimal] = field(default_factory=dict)
    oldest_due: date | None = None
    last_payment: date | None = None
    open_items: list[dict] = field(default_factory=list)


def contract_receivables(contracts, *, as_of: date | None = None) -> list[ReceivableRow]:
    """Посчитать дебиторку по договорам на дату ``as_of``.

    ``contracts`` должен быть queryset с ``prefetch_related("accruals",
    "payments")``; функция не делает запросов сама.
    """
    as_of = as_of or timezone.localdate()
    rows: list[ReceivableRow] = []

    for contract in contracts:
        accruals = sorted(
            (a for a in contract.accruals.all() if a.period <= as_of),
            key=lambda a: (a.period, a.pk),
        )
        for accrual in accruals:
            # Для срока оплаты нужен payment_day договора; не подгружаем
            # связанный договор по одному на каждое начисление.
            accrual.contract = contract
        payments = [
            p for p in contract.payments.all() if p.paid_on <= as_of
        ]
        accrual_ids = {a.pk for a in accruals}

        direct: dict[int, Decimal] = {}
        general = ZERO
        for payment in payments:
            if payment.accrual_id and payment.accrual_id in accrual_ids:
                direct[payment.accrual_id] = (
                    direct.get(payment.accrual_id, ZERO) + payment.amount
                )
            else:
                # Платёж без привязки или привязка к ещё не начисленному
                # периоду работает как аванс по договору.
                general += payment.amount

        remaining: dict[int, Decimal] = {}
        credit = ZERO
        for accrual in accruals:
            total = accrual.total_amount or ZERO
            direct_amount = direct.get(accrual.pk, ZERO)
            applied = min(total, direct_amount)
            remaining[accrual.pk] = total - applied
            credit += direct_amount - applied

        pool = general + credit
        for accrual in accruals:
            if pool <= 0:
                break
            applied = min(remaining[accrual.pk], pool)
            remaining[accrual.pk] -= applied
            pool -= applied

        accrued = sum((a.total_amount or ZERO for a in accruals), ZERO)
        paid = sum((p.amount for p in payments), ZERO)
        debt = max(accrued - paid, ZERO)
        advance = max(paid - accrued, ZERO)
        buckets = {code: ZERO for code, _label in BUCKETS}
        overdue = ZERO
        oldest_due = None
        open_items: list[dict] = []

        for accrual in accruals:
            residual = remaining[accrual.pk]
            if residual <= 0:
                continue
            days = accrual.days_overdue(as_of)
            bucket = _bucket_for(days)
            buckets[bucket] += residual
            if days > 0:
                overdue += residual
            if oldest_due is None or accrual.due_date < oldest_due:
                oldest_due = accrual.due_date
            open_items.append(
                {
                    "accrual": accrual,
                    "residual": residual,
                    "due_date": accrual.due_date,
                    "days_overdue": days,
                }
            )

        rows.append(
            ReceivableRow(
                contract=contract,
                accrued=accrued,
                paid=paid,
                debt=debt,
                advance=advance,
                overdue=overdue,
                buckets=buckets,
                oldest_due=oldest_due,
                last_payment=max((p.paid_on for p in payments), default=None),
                open_items=open_items,
            )
        )

    return rows


def receivables_summary(rows) -> dict:
    codes = [code for code, _label in BUCKETS]
    summary = {
        "accrued": ZERO,
        "paid": ZERO,
        "debt": ZERO,
        "advance": ZERO,
        "overdue": ZERO,
        "buckets": {code: ZERO for code in codes},
    }
    for row in rows:
        summary["accrued"] += row.accrued
        summary["paid"] += row.paid
        summary["debt"] += row.debt
        summary["advance"] += row.advance
        summary["overdue"] += row.overdue
        for code in codes:
            summary["buckets"][code] += row.buckets.get(code, ZERO)
    return summary

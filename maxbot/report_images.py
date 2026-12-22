"""Красивые таблицы-картинки для отчётов MAX-бота.

В мессенджере обычный текст с колонками переносится и теряет выравнивание,
поэтому отчёты рендерятся в PNG через Pillow.
"""

from calendar import monthrange
from decimal import Decimal
from functools import lru_cache
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

WIDTH = 1200
MARGIN = 40
INK = "#1b2634"
MUTED = "#617182"
LINE = "#dbe4ec"
HEADER_BG = "#1f5f8b"
ALT_BG = "#f5f8fb"
TOTAL_BG = "#eaf1f7"
ACCENT = "#c8a04a"

_FONT_CANDIDATES = {
    False: (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ),
    True: (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ),
}


@lru_cache(maxsize=64)
def _font(size: int, bold: bool = False):
    for path in _FONT_CANDIDATES[bold]:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _number(value) -> str:
    return f"{value:,.2f}".replace(",", " ").replace(".", ",")


def _fit(draw: ImageDraw.ImageDraw, text: str, font, width: int) -> str:
    text = str(text)
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…"


def _render_table(
    *,
    title: str,
    meta: list[str],
    headers: list[str],
    rows: list[list[str]],
    weights: list[float],
    aligns: list[str],
    footer: list[str] | None = None,
    notes: list[str] | None = None,
) -> bytes:
    width = WIDTH
    title_font = _font(36, True)
    meta_font = _font(20)
    header_font = _font(20, True)
    cell_font = _font(19)
    footer_font = _font(20, True)
    note_font = _font(17)
    row_height = 44
    header_height = 50

    top = 32
    y = top + 52
    meta_line_height = 28
    y += len(meta) * meta_line_height + 14
    table_top = y
    table_height = header_height + row_height * (len(rows) + (1 if footer else 0))
    y = table_top + table_height + 22
    if notes:
        y += len(notes) * 25
    y += 34

    image = Image.new("RGB", (width, y), "#ffffff")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, width, 9), fill=ACCENT)
    draw.text((MARGIN, top), title, font=title_font, fill=INK)
    meta_y = top + 52
    for line in meta:
        draw.text((MARGIN, meta_y), line, font=meta_font, fill=MUTED)
        meta_y += meta_line_height

    inner = width - MARGIN * 2
    total_weight = sum(weights)
    col_widths = [int(inner * weight / total_weight) for weight in weights]
    col_widths[-1] += inner - sum(col_widths)
    col_starts = []
    cursor = MARGIN
    for col_width in col_widths:
        col_starts.append(cursor)
        cursor += col_width

    draw.rectangle(
        (MARGIN, table_top, width - MARGIN, table_top + header_height),
        fill=HEADER_BG,
    )
    for index, header in enumerate(headers):
        align = aligns[index]
        x = col_starts[index] + (col_widths[index] / 2 if align == "center" else 16)
        if align == "right":
            x = col_starts[index] + col_widths[index] - 16
        anchor = {"left": "lm", "right": "rm", "center": "mm"}[align]
        draw.text(
            (x, table_top + header_height / 2),
            _fit(draw, header, header_font, col_widths[index] - 28),
            font=header_font,
            fill="#ffffff",
            anchor=anchor,
        )

    row_y = table_top + header_height
    for row_index, row in enumerate(rows):
        if row_index % 2:
            draw.rectangle(
                (MARGIN, row_y, width - MARGIN, row_y + row_height), fill=ALT_BG
            )
        for index, cell in enumerate(row):
            align = aligns[index]
            x = col_starts[index] + (col_widths[index] / 2 if align == "center" else 16)
            if align == "right":
                x = col_starts[index] + col_widths[index] - 16
            anchor = {"left": "lm", "right": "rm", "center": "mm"}[align]
            draw.text(
                (x, row_y + row_height / 2),
                _fit(draw, cell, cell_font, col_widths[index] - 28),
                font=cell_font,
                fill=INK,
                anchor=anchor,
            )
        draw.line(
            (MARGIN, row_y + row_height, width - MARGIN, row_y + row_height),
            fill=LINE,
            width=1,
        )
        row_y += row_height

    if footer:
        draw.rectangle(
            (MARGIN, row_y, width - MARGIN, row_y + row_height), fill=TOTAL_BG
        )
        for index, cell in enumerate(footer):
            align = aligns[index]
            x = col_starts[index] + (col_widths[index] / 2 if align == "center" else 16)
            if align == "right":
                x = col_starts[index] + col_widths[index] - 16
            anchor = {"left": "lm", "right": "rm", "center": "mm"}[align]
            draw.text(
                (x, row_y + row_height / 2),
                _fit(draw, cell, footer_font, col_widths[index] - 28),
                font=footer_font,
                fill=INK,
                anchor=anchor,
            )
        row_y += row_height

    note_y = table_top + table_height + 22
    for note in notes or []:
        draw.text((MARGIN, note_y), note, font=note_font, fill=MUTED)
        note_y += 25
    draw.text(
        (width - MARGIN, y - 28),
        "Арендометр",
        font=note_font,
        fill="#a1aebb",
        anchor="rm",
    )

    out = BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _period_text(start, end) -> str:
    return f"{start:%d.%m.%Y} — {end.replace(day=monthrange(end.year, end.month)[1]):%d.%m.%Y}"


def accruals_report_image(accruals, start, end) -> bytes:
    rows = [
        [
            f"{accrual.period:%m.%Y}",
            accrual.contract.number,
            _number(accrual.rent_amount),
            _number(accrual.equipment_amount),
            _number(accrual.utilities_amount),
            _number(accrual.total_amount),
        ]
        for accrual in accruals
    ]
    total_rent = sum((a.rent_amount for a in accruals), Decimal("0.00"))
    total_equipment = sum((a.equipment_amount for a in accruals), Decimal("0.00"))
    total_utilities = sum((a.utilities_amount for a in accruals), Decimal("0.00"))
    total = sum((a.total_amount for a in accruals), Decimal("0.00"))
    return _render_table(
        title="Начисления за 12 месяцев",
        meta=[f"Период: {_period_text(start, end)}", "Суммы в рублях"],
        headers=["Месяц", "Договор", "Аренда", "Оборуд.", "Коммун.", "Итого"],
        rows=rows,
        weights=[0.11, 0.27, 0.14, 0.14, 0.14, 0.16],
        aligns=["center", "left", "right", "right", "right", "right"],
        footer=["Итого", "", _number(total_rent), _number(total_equipment),
                _number(total_utilities), _number(total)],
        notes=[] if rows else ["Начислений нет."],
    )


def payments_report_image(payments, start, end, pending=()) -> bytes:
    rows = [
        [
            f"{payment.paid_on:%d.%m.%Y}",
            payment.contract.number,
            f"{payment.accrual.period:%m.%Y}" if payment.accrual_id else "—",
            _number(payment.amount),
        ]
        for payment in payments
    ]
    total = sum((payment.amount for payment in payments), 0)
    notes = []
    if pending:
        notes.append("На проверке у собственника (в итог не входят):")
        notes.extend(
            f"{item.reported_on:%d.%m.%Y} · {item.tenant.display_name} · "
            f"№ {item.contract.number} · {_number(item.amount)}"
            for item in pending
        )
    return _render_table(
        title="Оплаты за 12 месяцев",
        meta=[f"Период: {_period_text(start, end)}", "Суммы в рублях"],
        headers=["Дата", "Договор", "Начисление", "Сумма"],
        rows=rows,
        weights=[0.19, 0.36, 0.21, 0.24],
        aligns=["center", "left", "center", "right"],
        footer=["Итого", "", "", _number(total)],
        notes=notes or (["Оплат нет."] if not rows else []),
    )


def reconciliation_report_image(reconciliation) -> bytes:
    rows = [
        [
            f"{row.month:%m.%Y}",
            _number(row.accrued),
            _number(row.paid),
            _number(row.balance),
        ]
        for row in reconciliation.rows
    ]
    contract = reconciliation.contract
    end = reconciliation.end.replace(
        day=monthrange(reconciliation.end.year, reconciliation.end.month)[1]
    )
    return _render_table(
        title="Акт сверки взаиморасчётов",
        meta=[
            f"Договор № {contract.number} от {contract.signed_on:%d.%m.%Y}",
            f"Арендодатель: {contract.premises.building.landlord.name}",
            f"Арендатор: {contract.tenant.display_name}",
            f"Период: {_period_text(reconciliation.start, reconciliation.end)}",
            f"Сальдо на начало: {_number(reconciliation.opening_balance)} руб.",
            "Суммы в рублях; закрытые месяцы — нули.",
        ],
        headers=["Месяц", "Начислено", "Оплачено", "Сальдо"],
        rows=rows,
        weights=[0.19, 0.27, 0.27, 0.27],
        aligns=["center", "right", "right", "right"],
        footer=[
            "Итого за период",
            _number(reconciliation.accrued),
            _number(reconciliation.paid),
            _number(reconciliation.closing_balance),
        ],
        notes=[
            f"Сальдо на {end:%d.%m.%Y} "
            f"(конец периода): {_number(reconciliation.closing_balance)} руб."
        ],
    )

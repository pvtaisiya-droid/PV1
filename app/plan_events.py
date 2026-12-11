from calendar import monthrange
from datetime import date


EVENT_LABELS = {"audit": "Аудит", "inspection": "Инспекция"}
MONTH_NAMES = (
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
)


def period_end(precision: str, month: str, year: int | None, quarter: int | None) -> date:
    if precision == "month" and len(month) == 7:
        first = date.fromisoformat(f"{month}-01")
        return first.replace(day=monthrange(first.year, first.month)[1])
    if precision == "quarter" and year and quarter in (1, 2, 3, 4):
        last_month = quarter * 3
        return date(year, last_month, monthrange(year, last_month)[1])
    raise ValueError


def period_start(end: date, precision: str | None) -> date:
    if precision == "month":
        return end.replace(day=1)
    if precision == "quarter":
        return end.replace(month=((end.month - 1) // 3) * 3 + 1, day=1)
    return end


def display_deadline(end: date, precision: str | None) -> str:
    if precision == "month":
        return f"{MONTH_NAMES[end.month - 1]} {end.year}"
    if precision == "quarter":
        return f"{(end.month - 1) // 3 + 1} квартал {end.year}"
    return end.strftime("%d.%m.%Y")

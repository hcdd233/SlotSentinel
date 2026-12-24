import re
from dataclasses import dataclass
from datetime import date


DATE_LABEL = re.compile(r"^(?:(\d{4})年\s*)?(\d{1,2})月\s*(\d{1,2})日(?=\s|[，,]|$)")


@dataclass(frozen=True)
class Doctor:
    name: str
    row_name: str


@dataclass(frozen=True)
class Slot:
    day: date
    details: str
    available: bool


class AmbiguousSlot(ValueError):
    """More than one available row matches a requested date."""


def date_from_label(label: str, today: date) -> date | None:
    match = DATE_LABEL.match(label)
    if match is None:
        return None
    year, month, day = match.groups()
    years = (int(year),) if year else (today.year, today.year + 1)
    for candidate_year in years:
        try:
            candidate = date(candidate_year, int(month), int(day))
        except ValueError:
            continue
        if candidate >= today:
            return candidate
    return None


def select_slot(slots: list[Slot], preferences: tuple[date, ...]) -> Slot | None:
    for day in preferences:
        matches = [slot for slot in slots if slot.day == day and slot.available]
        if len(matches) > 1:
            raise AmbiguousSlot(f"{day.isoformat()} 有多个可预约项，请在微信里核对。")
        if matches:
            return matches[0]
    return None

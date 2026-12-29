"""定时查号。只操作已核对的微信页面，所有 UIA 对象留在工作线程。"""

import re
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from threading import Event
from time import monotonic
from typing import Callable

from slots import Slot, select_slot
from wechat import (
    DATES, TIMES, Page, PageError, appointment_page, date_page_doctor, date_rows,
    invoke, open_date, refresh_button, release_hint, time_buttons, time_dialog_day,
)


DIALOG_TIMEOUT = 8
FAST_SECONDS = 10
FAST_INTERVAL = 0.2
NORMAL_INTERVAL = 1.0
REFRESH_TIMEOUT = 8
COUNTDOWN_CHECK = 5
CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
Report = Callable[[str], None]


@dataclass(frozen=True)
class Plan:
    days: tuple[date, ...]
    release: time | None
    refresh: bool
    preferred: time | None


@dataclass(frozen=True)
class Target:
    window: int
    section_id: tuple[int, ...]
    doctor: str | None
    campuses: tuple[str, ...]
    start: datetime | None
    source: str
    can_refresh: bool

    def matches(self, page: Page) -> bool:
        return (page.window == self.window and page.title == DATES
                and page.campuses == self.campuses and page.section.runtime_id == self.section_id
                and date_page_doctor(page.section) == self.doctor)


def parse_clock(value: str) -> time:
    if not CLOCK.fullmatch(value.strip()):
        raise ValueError("时间请用 24 小时制 HH:MM，例如 20:00。")
    return time.fromisoformat(value.strip())


def prepare(plan: Plan) -> Target:
    page = appointment_page()
    if not page or page.title != DATES or not page.section.runtime_id:
        raise PageError("请在微信打开目标医生或门诊的「选择就诊日期」页。")
    now = datetime.now()
    doctor = date_page_doctor(page.section)
    start = None
    source = "立即"
    if plan.release is not None:
        hint = release_hint(page.section, plan.days[0], now.date())
        start = datetime.combine(now.date(), hint or plan.release)
        source = "首选日期行" if hint else "手动设置"
        if start <= now:
            raise PageError(f"{source}的放号时间 {start:%H:%M} 已到，请取消定时，立即查号。")
        if not doctor or len(page.campuses) != 1:
            raise PageError("定时前须识别到唯一医生或门诊和院区，请核对页面或使用立即查号。")
    if plan.preferred and (not doctor or len(page.campuses) != 1):
        raise PageError("未识别到唯一医生或门诊和院区，请清空时段后手动选号。")
    return Target(page.window, page.section.runtime_id, doctor, page.campuses, start, source,
                  refresh_button(page) is not None)


def checked_page(target: Target) -> Page:
    page = appointment_page(target.window)
    if not page or not target.matches(page):
        raise PageError("挂号页、医生或院区已变化，请检查登录和预约对象后重新开始。")
    return page


def countdown(target: Target, stop: Event, report: Report) -> None:
    if target.start is None:
        return
    next_check = monotonic() + COUNTDOWN_CHECK
    while not stop.is_set():
        remaining = (target.start - datetime.now()).total_seconds()
        if remaining <= 0:
            return
        if remaining > 1 and monotonic() >= next_check:
            checked_page(target)
            next_check = monotonic() + COUNTDOWN_CHECK
            continue
        minutes, seconds = divmod(int(remaining + 0.999), 60)
        phase = "待放号" if target.source == "首选日期行" else "待查号"
        report(f"{phase} · {target.source} {target.start:%H:%M} · 还剩 {minutes:02d}:{seconds:02d}")
        stop.wait(min(remaining, 1.0))


def visible_slots(page: Page) -> list[Slot]:
    return [row.value for row in date_rows(page.section, date.today())]


def refresh_once(target: Target, plan: Plan, stop: Event, report: Report) -> Target:
    """刷新后可能重建控件。只在本次刷新期间允许重新绑定同一医生和院区。"""
    page = checked_page(target)
    button = refresh_button(page)
    if not button or not target.doctor or len(target.campuses) != 1:
        report("没有唯一刷新按钮，继续读取当前页。若号源未更新，请在微信手动刷新。")
        return replace(target, can_refresh=False)
    label = button.name
    if label not in ("刷新", "刷新页面"):
        raise PageError("刷新按钮发生变化，请在微信手动更新。")
    before = visible_slots(page)
    if select_slot(before, plan.days) or stop.is_set():
        return target
    if not invoke(button, "Button", label, stop):
        return target
    report("已触发一次刷新，正在核对医生、院区和日期页…")
    deadline = monotonic() + REFRESH_TIMEOUT
    while not stop.is_set() and monotonic() < deadline:
        page = appointment_page(target.window)
        if page and page.title == DATES and page.section.runtime_id:
            updated = replace(target, section_id=page.section.runtime_id)
            if not updated.matches(page):
                raise PageError("刷新后医生或院区无法核对，请在微信确认后重新开始。")
            after = visible_slots(page)
            if updated.section_id != target.section_id or (after and before != after):
                report("刷新后已观察到页面变化，继续查号。")
                return updated
        elif page:
            raise PageError("刷新后出现其他页面或弹窗，请在微信核对。")
        stop.wait(FAST_INTERVAL)
    if not stop.is_set():
        raise PageError("刷新后未能确认页面变化，请在微信核对并重新开始。")
    return target


def handoff(target: Target, slot: Slot, preferred: time | None, stop: Event) -> str:
    deadline = monotonic() + DIALOG_TIMEOUT
    while not stop.is_set() and monotonic() < deadline:
        page = appointment_page(target.window)
        if page and page.title == TIMES:
            if page.selected_day != slot.day or page.campuses != target.campuses:
                return "弹窗日期或院区不匹配，请手动核对。"
            if preferred is None:
                return f"已打开 {slot.day} 的时间选择弹窗，请在微信选号并确认。"
            matches = [(label, button) for start, label, button in time_buttons(page.section)
                       if start == preferred]
            if len(matches) != 1:
                return f"{preferred:%H:%M} 无唯一可用时段，请在微信手动选择。"
            label, button = matches[0]
            if time_dialog_day(page.section, date.today()) != slot.day:
                raise PageError("时段弹窗已变化，请在微信核对。")
            if invoke(button, "Button", label, stop):
                return f"已触发 {label}，请在微信核对就诊人和结果。尚未确认预约成功。"
            break
        if page and (page.title != DATES or not target.matches(page)):
            return "出现其他页面或弹窗，请立即在微信核对。"
        stop.wait(FAST_INTERVAL)
    return "已触发日期入口，未确认时间弹窗，请查看微信。"


def watch_dates(target: Target, plan: Plan, stop: Event, report: Report) -> str:
    countdown(target, stop, report)
    started = monotonic()
    refresh_pending = bool(target.start and plan.refresh and target.can_refresh)
    note = "仅监测可见日期，页面未更新时请手动刷新。"
    if plan.refresh and not target.can_refresh:
        note = "未发现唯一刷新按钮，请手动更新；页面重建后需重新开始。"
    scans = 0
    while not stop.is_set():
        if target.start and date.today() != target.start.date():
            raise PageError("已跨日，请重新核对放号时间。")
        scan_start = monotonic()
        page = checked_page(target)
        slots = visible_slots(page)
        scans += 1
        slot = select_slot(slots, plan.days)
        detected = monotonic()
        if slot:
            if open_date(target.window, target.section_id, slot, plan.days, stop,
                         doctor=target.doctor, campuses=target.campuses):
                opened = monotonic()
                metrics = (f"查号至发现 {(detected - started) * 1000:.0f} ms · "
                           f"复核及触发 {(opened - detected) * 1000:.0f} ms")
                report(metrics + " · 正在核对时间弹窗…")
                result = handoff(target, slot, plan.preferred, stop)
                return f"{result}\n{metrics} · 总计 {(monotonic() - started) * 1000:.0f} ms"
        elif refresh_pending:
            refresh_pending = False
            target = refresh_once(target, plan, stop, report)
            note = "已执行刷新检查，不会重复刷新。" if target.can_refresh else "无唯一刷新按钮，请手动更新。"
            continue
        elapsed = detected - scan_start
        state = "目标日期未显示可用号源" if any(s.day in plan.days for s in slots) else "未识别到目标日期状态"
        if slot:
            state = "复核时号源变化，继续读取"
        report(f"第 {scans} 次读取 · {elapsed * 1000:.0f} ms · {state}\n{note}")
        interval = FAST_INTERVAL if detected - started < FAST_SECONDS else NORMAL_INTERVAL
        stop.wait(interval)
    return "已停止。"

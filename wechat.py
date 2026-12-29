import re
from dataclasses import dataclass
from datetime import date, time
from pathlib import PureWindowsPath
from threading import Event
from typing import Generic, TypeVar

from pywinauto import Desktop
from pywinauto.controls.uiawrapper import UIAWrapper
from pywinauto.uia_element_info import UIAElementInfo
import win32api
import win32con
import win32process

from slots import Doctor, Slot, date_from_label, select_slot


DOCTORS = "选择医生"
DATES = "选择就诊日期"
TIMES = "预约挂号申请"
AVAILABLE = "可预约"
FULL = "已约满"
CAMPUSES = {"枫林路总院区", "康健分所"}
WECHAT_EXECUTABLES = {"wechatappex.exe", "wechat.exe", "weixin.exe"}
TIME_RANGE = re.compile(r"([01]?\d|2[0-3])点([0-5]\d)分至([01]?\d|2[0-3])点([0-5]\d)分")
RELEASE = re.compile(r"从\s*([01]?\d|2[0-3])[:：]([0-5]\d)\s*开始预约")
LOGIN_HINTS = ("请重新登录", "登录已失效", "登录已过期", "请先登录", "会话已过期")


@dataclass(frozen=True)
class Page:
    window: int
    title: str
    section: UIAElementInfo
    selected_day: date | None = None
    campuses: tuple[str, ...] = ()
    document: UIAElementInfo | None = None


Entry = TypeVar("Entry", Doctor, Slot)


@dataclass(frozen=True)
class Row(Generic[Entry]):
    value: Entry
    action: UIAElementInfo | None


class PageError(Exception):
    """The current page cannot be identified or acted on unambiguously."""


def is_wechat_window(handle: int) -> bool:
    try:
        _, process_id = win32process.GetWindowThreadProcessId(handle)
        process = win32api.OpenProcess(
            win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ,
            False,
            process_id,
        )
        try:
            executable = win32process.GetModuleFileNameEx(process, 0)
        finally:
            process.Close()
    except win32api.error:
        return False
    return PureWindowsPath(executable).name.casefold() in WECHAT_EXECUTABLES


def appointment_page(window: int | None = None) -> Page | None:
    matches = []
    criteria = {"handle": window} if window is not None else {"class_name": "Chrome_WidgetWin_0"}
    for wrapper in Desktop(backend="uia").windows(**criteria):
        handle = wrapper.handle
        if window is not None and wrapper.element_info.class_name != "Chrome_WidgetWin_0":
            continue
        if (window is not None and handle != window) or not is_wechat_window(handle):
            continue
        for document in wrapper.element_info.descendants(control_type="Document"):
            if not document.visible:
                continue
            title = document.name
            if window is not None and any(hint in title for hint in LOGIN_HINTS):
                raise PageError("微信页面提示登录失效，请在微信重新登录后再开始。")
            if title not in (DATES, TIMES):
                markers = [
                    text.name
                    for status in document.descendants(control_type="StatusBar")
                    for text in status.descendants(control_type="Text")
                    if text.visible and text.name in (DOCTORS, DATES, TIMES)
                ]
                if len(markers) != 1:
                    continue
                title = markers[0]
            campuses = tuple(sorted({item.name for item in document.descendants(control_type="ListItem")
                                     if item.name in CAMPUSES}))
            if not campuses:
                continue
            if title in (DATES, TIMES):
                dialogs = [dialog for dialog in document.descendants(control_type="Window") if dialog.visible]
                if dialogs:
                    if any(hint in text.name for dialog in dialogs
                           for text in dialog.descendants(control_type="Text") if text.visible
                           for hint in LOGIN_HINTS):
                        raise PageError("挂号弹窗提示登录失效，请在微信重新登录后再开始。")
                    day = time_dialog_day(dialogs[0], date.today()) if len(dialogs) == 1 else None
                    dialog_title = TIMES if day else "挂号弹窗"
                    matches.append(Page(handle, dialog_title, dialogs[0], day, campuses, document))
                    continue
            sections = [
                group for group in document.descendants(control_type="Group", title=title)
                if group.visible
            ]
            if len(sections) == 1:
                matches.append(Page(handle, title, sections[0], campuses=campuses, document=document))
    if len(matches) > 1:
        raise PageError("检测到多个挂号页面，请保留一个目标页面。")
    return matches[0] if matches else None


def time_dialog_day(dialog: UIAElementInfo, today: date) -> date | None:
    buttons = [button.name for button in dialog.descendants(control_type="Button") if button.visible]
    if "关闭" not in buttons or not any(TIME_RANGE.fullmatch(label) for label in buttons):
        return None
    days = [
        day for text in dialog.descendants(control_type="Text")
        if text.visible and (day := date_from_label(text.name, today))
    ]
    return days[0] if len(set(days)) == 1 else None


def release_hints(section: UIAElementInfo, today: date) -> dict[date, set[time]]:
    """按日期归集可见的放号提示，包含尚无可预约按钮的日期行。"""
    hints = {}
    for item in section.descendants(control_type="ListItem"):
        if not item.visible:
            continue
        days = [value for group in item.children(control_type="Group")
                if group.visible and (value := date_from_label(group.name, today))]
        if len(days) != 1:
            continue
        for element in [item, *item.descendants()]:
            if element.visible:
                for h, m in RELEASE.findall(element.name):
                    hints.setdefault(days[0], set()).add(time(int(h), int(m)))
    return hints


def release_hint(section: UIAElementInfo, day: date, today: date) -> time | None:
    times = release_hints(section, today).get(day, set())
    if len(times) > 1:
        raise PageError("首选日期出现多个放号时间，请在微信核对。")
    return next(iter(times), None)


def refresh_button(page: Page) -> UIAElementInfo | None:
    """仅在已识别的挂号文档内查找明确的刷新按钮。"""
    if page.title != DATES or page.document is None:
        return None
    buttons = [button for button in page.document.descendants(control_type="Button")
               if button.visible and button.enabled and button.name in ("刷新", "刷新页面")]
    return buttons[0] if len(buttons) == 1 else None


def time_buttons(dialog: UIAElementInfo) -> list[tuple[time, str, UIAElementInfo]]:
    result = []
    for button in dialog.descendants(control_type="Button"):
        label = button.name
        match = TIME_RANGE.fullmatch(label)
        if match and button.visible and button.enabled:
            hour, minute, end_hour, end_minute = map(int, match.groups())
            start = time(hour, minute)
            if start < time(end_hour, end_minute):
                result.append((start, label, button))
    return result


def doctor_rows(section: UIAElementInfo) -> list[Row[Doctor]]:
    rows = []
    for item in section.descendants(control_type="ListItem"):
        if not item.visible:
            continue
        for button in item.children(control_type="Button"):
            name, separator, details = button.name.partition(" 预约挂号")
            if not name.strip() or not separator or (details and not details.startswith(" ")):
                continue
            links = [
                link for link in button.descendants(control_type="Hyperlink", title="预约挂号")
                if link.visible and link.enabled
            ]
            if len(links) == 1:
                rows.append(Row(Doctor(name.strip(), button.name), links[0]))
    return rows


def date_rows(section: UIAElementInfo, today: date) -> list[Row[Slot]]:
    rows = []
    for item in section.descendants(control_type="ListItem"):
        if not item.visible:
            continue
        children = [child for child in item.children() if child.visible]
        details = [child.name for child in children if child.control_type == "Group"]
        dated = [(day, label) for label in details if (day := date_from_label(label, today))]
        if len(dated) != 1:
            continue
        day, label = dated[0]
        available = [
            child for child in children
            if child.control_type == "Button" and child.name == AVAILABLE and child.enabled
        ]
        full = any(child.name == FULL for child in children)
        if len(available) == 1 and not full:
            rows.append(Row(Slot(day, label, True), available[0]))
        elif full and not available:
            rows.append(Row(Slot(day, label, False), None))
    return rows


def date_page_doctor(section: UIAElementInfo) -> str | None:
    prefix = "医生头像 "
    names = [
        button.name.removeprefix(prefix).strip()
        for button in section.descendants(control_type="Button")
        if button.visible and button.name.startswith(prefix)
    ]
    if len(names) == 1 and names[0]:
        return names[0]
    return None


def open_doctor(window: int, doctor: Doctor, stop: Event) -> bool:
    page = appointment_page(window)
    if not page or page.title != DOCTORS:
        raise PageError("请回到读取医生时使用的微信「选择医生」页。")
    matches = [row for row in doctor_rows(page.section) if row.value.name == doctor.name]
    if len(matches) != 1 or matches[0].value != doctor:
        raise PageError("医生或门诊已变化，或存在同名条目，请重新读取或在微信里选择。")
    return invoke(matches[0].action, "Hyperlink", "预约挂号", stop)


def open_date(
    window: int,
    section_id: tuple[int, ...],
    slot: Slot,
    preferences: tuple[date, ...],
    stop: Event,
    *,
    doctor: str | None,
    campuses: tuple[str, ...],
) -> bool:
    page = appointment_page(window)
    if not page or page.title != DATES or page.section.runtime_id != section_id:
        raise PageError("微信已离开「选择就诊日期」页，请核对后重新开始。")
    if page.campuses != campuses or date_page_doctor(page.section) != doctor:
        raise PageError("医生或院区信息已变化，请核对后重新开始。")
    rows = date_rows(page.section, date.today())
    current = select_slot([row.value for row in rows], preferences)
    if current != slot:
        return False
    row = next(row for row in rows if row.value == current)
    return invoke(row.action, "Button", AVAILABLE, stop)


def invoke(action: UIAElementInfo | None, kind: str, name: str, stop: Event) -> bool:
    if action is None or action.control_type != kind or action.name != name:
        raise PageError("预约控件已变化，请在微信里核对。")
    if not action.visible or not action.enabled:
        raise PageError("预约控件当前无法操作，请在微信里核对。")
    if stop.is_set():
        return False
    UIAWrapper(action).invoke()
    return True

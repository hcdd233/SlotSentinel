import argparse
import logging
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date
from threading import Event
from time import monotonic
from tkinter import StringVar, Tk, messagebox, ttk
from typing import Callable

from slots import AmbiguousSlot, Doctor, select_slot


logger = logging.getLogger(__name__)
POLL_SECONDS = 1
NAVIGATION_TIMEOUT = 8


def preferences_from_input(first: str, backup: str) -> tuple[date, ...]:
    if not first.strip():
        raise ValueError("请输入首选日期，例如 2026-12-28。")
    days = []
    for value in (first.strip(), backup.strip()):
        if not value:
            continue
        try:
            day = date.fromisoformat(value)
        except ValueError as error:
            raise ValueError("日期格式为 YYYY-MM-DD，例如 2026-12-28。") from error
        if value != day.isoformat() or day < date.today():
            raise ValueError("请输入今天或之后的日期，格式为 YYYY-MM-DD。")
        if day not in days:
            days.append(day)
    return tuple(days)


def probe() -> int:
    from wechat import DATES, DOCTORS, PageError, appointment_page, date_rows, doctor_rows

    try:
        page = appointment_page()
    except PageError as error:
        print(error, file=sys.stderr)
        return 1
    if page is None:
        print("请在电脑微信打开徐汇区口腔医院的「选择医生」或「选择就诊日期」页。")
        return 1

    print(page.title)
    if page.title == DOCTORS:
        names = [row.value.name for row in doctor_rows(page.section)]
        print("\n".join(names) if names else "当前没有识别到医生或门诊条目。")
    elif page.title == DATES:
        rows = date_rows(page.section, date.today())
        for row in rows:
            state = "可预约" if row.value.available else "已约满"
            print(f"{row.value.day.isoformat()}  {state}  {row.value.details}")
        if not rows:
            print("当前没有识别到日期条目。")
    return 0


def read_doctors() -> tuple[int, list[Doctor] | None]:
    from wechat import DATES, DOCTORS, PageError, appointment_page, doctor_rows

    page = appointment_page()
    if page is not None and page.title == DATES:
        return page.window, None
    if page is None or page.title != DOCTORS:
        raise PageError("请先在电脑微信打开目标科室的「选择医生」页。")
    doctors = [row.value for row in doctor_rows(page.section)]
    if not doctors:
        raise PageError("没有读到当前医生或门诊，请在微信里选择后重试。")
    return page.window, doctors


def wait_for_page(window: int, expected: str, stop: Event, day: date | None = None) -> bool:
    from wechat import appointment_page

    deadline = monotonic() + NAVIGATION_TIMEOUT
    while not stop.is_set() and monotonic() < deadline:
        page = appointment_page(window)
        if page and page.title == expected and (day is None or page.selected_day == day):
            return True
        stop.wait(0.25)
    return False


def open_doctor_page(window: int, doctor: Doctor, stop: Event) -> str:
    from wechat import DATES, appointment_page, date_page_doctor, open_doctor

    if not open_doctor(window, doctor, stop):
        return "已停止。"
    if wait_for_page(window, DATES, stop):
        page = appointment_page(window)
        if page and page.title == DATES and date_page_doctor(page.section) == doctor.name:
            return f"已打开「{doctor.name}」日期页。设置日期后可开始查号。"
        return "已打开日期页。请核对微信里的预约对象，再点「开始查号」。"
    return "请查看微信，确认是否打开了日期页。"


def watch_dates(window: int, preferences: tuple[date, ...], stop: Event) -> str:
    from wechat import DATES, TIMES, PageError, appointment_page, date_rows, open_date

    section_id = None
    while not stop.is_set():
        page = appointment_page(window)
        if page is None or page.title != DATES:
            raise PageError("当前未识别到该微信窗口中的「选择就诊日期」页。")
        current_id = page.section.runtime_id
        if not current_id or (section_id is not None and current_id != section_id):
            raise PageError("日期页已变化，请重新核对预约对象并开始查号。")
        section_id = current_id
        rows = date_rows(page.section, date.today())
        slot = select_slot([row.value for row in rows], preferences)
        if slot and open_date(window, section_id, slot, preferences, stop):
            if wait_for_page(window, TIMES, stop, slot.day):
                return f"已打开 {slot.day.isoformat()} 的预约入口，请在微信选择时间。"
            return "已触发预约入口，请查看微信页面。"
        stop.wait(POLL_SECONDS)
    return "已停止。"


class AssistantWindow:
    def __init__(self, root: Tk) -> None:
        self.root = root
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wechat-uia")
        self.stop = Event()
        self.future: Future | None = None
        self.window: int | None = None
        self.doctors: list[Doctor] = []
        self.doctor = StringVar()
        self.first = StringVar()
        self.backup = StringVar()
        self.status = StringVar(value="在电脑微信打开「选择医生」页，或直接打开日期页。")

        root.title("SlotSentinel 挂号助手")
        root.protocol("WM_DELETE_WINDOW", self.close)
        panel = ttk.Frame(root, padding=18)
        panel.grid(sticky="nsew")
        root.columnconfigure(0, weight=1)
        panel.columnconfigure(1, weight=1)

        ttk.Label(panel, text="医生或门诊").grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.choices = ttk.Combobox(panel, textvariable=self.doctor, state="readonly", width=25)
        self.choices.grid(row=0, column=1, sticky="ew", padx=(0, 8))
        self.read_button = ttk.Button(panel, text="读取医生", command=self.load_doctors)
        self.read_button.grid(row=0, column=2, sticky="ew")
        for row, label, variable in ((1, "首选日期", self.first), (2, "备选日期", self.backup)):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w", pady=(8, 0))
            ttk.Entry(panel, textvariable=variable).grid(row=row, column=1, sticky="ew", pady=(8, 0))
        ttk.Label(panel, text="YYYY-MM-DD").grid(row=1, column=2, sticky="w", pady=(8, 0))

        buttons = ttk.Frame(panel)
        buttons.grid(row=3, column=0, columnspan=3, sticky="w", pady=(14, 0))
        self.open_button = ttk.Button(buttons, text="打开医生日期页", command=self.navigate)
        self.open_button.pack(side="left", padx=(0, 8))
        self.start_button = ttk.Button(buttons, text="开始查号", command=self.start)
        self.start_button.pack(side="left", padx=(0, 8))
        self.stop_button = ttk.Button(buttons, text="停止", command=self.cancel, state="disabled")
        self.stop_button.pack(side="left")
        ttk.Label(panel, textvariable=self.status, wraplength=440).grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(12, 0)
        )

    def launch(self, task: Callable, done: Callable, status: str) -> None:
        self.stop.clear()
        self.status.set(status)
        self.set_busy(True)
        self.future = self.worker.submit(self.run_task, task)
        self.root.after(80, self.receive, done)

    @staticmethod
    def run_task(task: Callable):
        import pywinauto  # Initializes pywin32 and the UIA backend before pythoncom use.
        import pythoncom

        pythoncom.CoInitializeEx(sys.coinit_flags)
        try:
            return task()
        finally:
            pythoncom.CoUninitialize()

    def receive(self, done: Callable) -> None:
        if not self.future.done():
            self.root.after(80, self.receive, done)
            return
        from wechat import PageError

        try:
            result = self.future.result()
        except (PageError, AmbiguousSlot) as error:
            self.status.set(str(error))
        except Exception:
            logger.exception("Windows 界面操作失败")
            self.status.set("微信界面操作未完成，请核对页面后重试。")
        else:
            if self.stop.is_set():
                self.status.set("已停止。请核对微信当前页面。")
            else:
                done(result)
        finally:
            self.future = None
            self.set_busy(False)

    def set_busy(self, busy: bool) -> None:
        for button in (self.read_button, self.open_button, self.start_button):
            button.configure(state="disabled" if busy else "normal")
        self.choices.configure(state="disabled" if busy else "readonly")
        self.stop_button.configure(state="normal" if busy else "disabled")

    def load_doctors(self) -> None:
        self.window = None
        self.doctors = []
        self.doctor.set("")
        self.choices.configure(values=())
        self.launch(read_doctors, self.show_doctors, "正在读取微信里的医生或门诊…")

    def show_doctors(self, result: tuple[int, list[Doctor] | None]) -> None:
        self.window, doctors = result
        if doctors is None:
            self.status.set("当前已经在日期页，可以设置目标日期并开始查号。")
            return
        self.doctors = doctors
        self.choices.configure(values=[doctor.name for doctor in doctors])
        self.choices.current(0)
        self.status.set(f"已读取 {len(doctors)} 个条目。选中后可打开对应日期页。")

    def navigate(self) -> None:
        index = self.choices.current()
        window = self.window
        if index < 0 or window is None:
            self.status.set("请先读取并选择医生或门诊。")
            return
        doctor = self.doctors[index]
        self.launch(
            lambda: open_doctor_page(window, doctor, self.stop),
            self.status.set,
            "正在打开日期页…",
        )

    def start(self) -> None:
        try:
            preferences = preferences_from_input(self.first.get(), self.backup.get())
        except ValueError as error:
            self.status.set(str(error))
            return
        if not messagebox.askokcancel(
            "核对预约对象",
            "请确认电脑微信已打开正确医生或门诊的「选择就诊日期」页。",
            parent=self.root,
        ):
            return

        def task() -> str:
            from wechat import DATES, PageError, appointment_page

            page = appointment_page()
            if page is None or page.title != DATES:
                raise PageError("请先在电脑微信打开目标医生或门诊的「选择就诊日期」页。")
            return watch_dates(page.window, preferences, self.stop)

        self.launch(task, self.show_result, "正在读取当前日期页。重新进入日期页后请再次开始查号。")

    def show_result(self, result: str) -> None:
        self.status.set(result)
        self.root.bell()

    def cancel(self) -> None:
        self.stop.set()
        self.status.set("正在停止…")
        self.stop_button.configure(state="disabled")

    def close(self) -> None:
        self.stop.set()
        self.worker.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()


def main() -> int:
    parser = argparse.ArgumentParser(description="电脑微信挂号助手")
    parser.add_argument("--probe", action="store_true", help="只读取当前页面并输出识别结果")
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    if arguments.probe:
        return probe()
    root = Tk()
    AssistantWindow(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

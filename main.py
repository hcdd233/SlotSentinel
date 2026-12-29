import argparse
import logging
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date
from queue import Empty, SimpleQueue
from threading import Event
from time import monotonic
from tkinter import BooleanVar, StringVar, Tk, messagebox, ttk
from typing import Callable

from slots import AmbiguousSlot, Doctor


logger = logging.getLogger(__name__)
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
        from wechat import refresh_button, release_hints

        print("唯一可用刷新按钮：", "有" if refresh_button(page) else "未识别")
        rows = date_rows(page.section, date.today())
        hints = release_hints(page.section, date.today())
        for day, times in sorted(hints.items()):
            print(day, "放号提示", " / ".join(t.strftime("%H:%M") for t in sorted(times)))
        for row in rows:
            state = "可预约" if row.value.available else "已约满"
            print(row.value.day, state)
        if not rows and not hints:
            print("当前没有识别到日期条目。")
    else:
        from wechat import TIMES, time_buttons

        if page.title == TIMES:
            print("可识别的启用时段：", [label for _, label, _ in time_buttons(page.section)])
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
        self.scheduled = BooleanVar()
        self.refresh = BooleanVar()
        self.release = StringVar(value="20:00")
        self.preferred = StringVar()
        self.updates: SimpleQueue[str] = SimpleQueue()
        self.settings = []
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
            entry = ttk.Entry(panel, textvariable=variable)
            entry.grid(row=row, column=1, sticky="ew", pady=(8, 0))
            self.settings.append(entry)
        ttk.Label(panel, text="YYYY-MM-DD").grid(row=1, column=2, sticky="w", pady=(8, 0))

        timed = ttk.Checkbutton(panel, text="今日定时", variable=self.scheduled, command=self.sync_mode)
        timed.grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.release_entry = ttk.Entry(panel, textvariable=self.release)
        self.release_entry.grid(row=3, column=1, sticky="ew", pady=(8, 0))
        ttk.Label(panel, text="HH:MM  页面优先").grid(row=3, column=2, sticky="w", pady=(8, 0))
        self.refresh_box = ttk.Checkbutton(
            panel, text="到点无号时尝试刷新一次（仅限挂号页内明确的刷新按钮）", variable=self.refresh
        )
        self.refresh_box.grid(row=4, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Label(panel, text="时段开始").grid(row=5, column=0, sticky="w", pady=(8, 0))
        preferred = ttk.Entry(panel, textvariable=self.preferred)
        preferred.grid(row=5, column=1, sticky="ew", pady=(8, 0))
        ttk.Label(panel, text="HH:MM  可留空").grid(row=5, column=2, sticky="w", pady=(8, 0))
        ttk.Label(panel, text="填写时段后将尝试点选对应时段。请在微信核对并完成预约。").grid(
            row=6, column=0, columnspan=3, sticky="w", pady=(8, 0)
        )
        self.settings.extend([timed, self.release_entry, self.refresh_box, preferred])
        self.sync_mode()
        buttons = ttk.Frame(panel)
        buttons.grid(row=7, column=0, columnspan=3, sticky="w", pady=(14, 0))
        self.open_button = ttk.Button(buttons, text="打开医生日期页", command=self.navigate)
        self.open_button.pack(side="left", padx=(0, 8))
        self.start_button = ttk.Button(buttons, text="开始查号", command=self.start)
        self.start_button.pack(side="left", padx=(0, 8))
        self.stop_button = ttk.Button(buttons, text="停止", command=self.cancel, state="disabled")
        self.stop_button.pack(side="left")
        ttk.Label(panel, textvariable=self.status, wraplength=440).grid(
            row=8, column=0, columnspan=3, sticky="w", pady=(12, 0)
        )

    def sync_mode(self) -> None:
        state = "normal" if self.scheduled.get() else "disabled"
        self.release_entry.configure(state=state)
        self.refresh_box.configure(state=state)

    def launch(self, task: Callable, done: Callable, status: str) -> None:
        self.stop.clear()
        self.updates = SimpleQueue()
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
        while True:
            try:
                update = self.updates.get_nowait()
            except Empty:
                break
            if not self.stop.is_set():
                self.status.set(update)
        if not self.future.done():
            self.root.after(80, self.receive, done)
            return
        from wechat import PageError

        completed, self.future = self.future, None
        try:
            result = completed.result()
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
            if self.future is None:
                self.set_busy(False)

    def set_busy(self, busy: bool) -> None:
        for button in (self.read_button, self.open_button, self.start_button, *self.settings):
            button.configure(state="disabled" if busy else "normal")
        if not busy:
            self.sync_mode()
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
        from monitor import Plan, Target, parse_clock, prepare, watch_dates

        try:
            preferences = preferences_from_input(self.first.get(), self.backup.get())
            release = parse_clock(self.release.get()) if self.scheduled.get() else None
            preferred = parse_clock(self.preferred.get()) if self.preferred.get().strip() else None
        except ValueError as error:
            self.status.set(str(error))
            return
        plan = Plan(preferences, release, self.scheduled.get() and self.refresh.get(), preferred)

        def confirm(target: Target) -> None:
            when = f"今日 {target.start:%H:%M}（{target.source}）" if target.start else "立即"
            refresh = "不刷新"
            if plan.refresh:
                refresh = "无号时刷新一次" if target.can_refresh else "未找到唯一刷新按钮，可能需要手动刷新"
            handoff = f"尝试点选 {preferred:%H:%M} 的时段" if preferred else "手动选择时段"
            details = (f"{' / '.join(target.campuses)} · {target.doctor or '请在微信核对医生'}\n"
                       f"日期优先顺序：{' → '.join(map(str, plan.days))}\n"
                       f"{when}查号，{refresh}。\n{handoff}。请在微信核对就诊人和预约结果。")
            if self.doctors and self.choices.current() >= 0:
                selected = self.doctors[self.choices.current()].name
                if target.doctor and selected != target.doctor:
                    self.status.set("微信当前医生与下拉框不一致，请重新读取医生。")
                    return
            if not messagebox.askokcancel("确认微信中的预约对象和操作", details, parent=self.root):
                self.status.set("已取消。")
                return
            self.launch(lambda: watch_dates(target, plan, self.stop, self.updates.put),
                        self.show_result, "已确认，正在检查页面…")

        self.launch(lambda: prepare(plan), confirm, "正在核对院区、医生和页面放号提示…")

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

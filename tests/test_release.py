from dataclasses import replace
from datetime import date, datetime, time, timedelta
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from monitor import (
    Plan, Target, checked_page, countdown, handoff, parse_clock, prepare, refresh_once, watch_dates,
)
from slots import Slot
from test_appointments import Control
from wechat import (
    DATES, TIMES, Page, PageError, appointment_page, open_date, refresh_button, release_hint, time_buttons,
)


CAMPUS = ("枫林路总院区",)
DOCTOR = "测试门诊"
TODAY = date.today()
DAY = TODAY + timedelta(days=2)
LABEL = DAY.strftime("%Y年%m月%d日，普通门诊")
RANGE = "15点00分至15点30分"


def date_page(status="已约满", doctor=DOCTOR, section_id=(1,)):
    row = Control("ListItem", elements=[Control("Group", LABEL), Control("Button", status)])
    group = Control("Group", DATES, [Control("Button", "医生头像 " + doctor), row])
    group.runtime_id = section_id
    document = Control("Document", DATES, [
        Control("ListItem", CAMPUS[0]), group, Control("Button", "刷新"),
    ])
    return Page(1, DATES, group, campuses=CAMPUS, document=document)


def dialog(*buttons):
    window = Control("Window", elements=[Control("Text", LABEL), Control("Button", "关闭"), *buttons])
    return Page(1, TIMES, window, DAY, CAMPUS)


class ReleaseTests(TestCase):
    def setUp(self):
        self.target = Target(1, (1,), DOCTOR, CAMPUS, None, "立即", True)
        self.plan = Plan((DAY,), None, False, None)
        self.stop = Event()
        self.report = Mock()
        self.slot = Slot(DAY, LABEL, True)

    def test_clock_validation(self):
        self.assertEqual(parse_clock(" 09:30 "), time(9, 30))
        for value in ("", "9:30", "09:66", "24:00", "20:00:00"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_clock(value)

    def test_hint_is_bound_to_preferred_day(self):
        page = date_page("该号从 20：15 开始预约")
        self.assertEqual(release_hint(page.section, DAY, TODAY), time(20, 15))
        self.assertIsNone(release_hint(page.section, TODAY, TODAY))
        page.section.elements[1].elements.append(Control("Text", "从12:00开始预约"))
        with self.assertRaises(PageError):
            release_hint(page.section, DAY, TODAY)

    def test_hint_overrides_manual_clock_and_rejects_elapsed_time(self):
        plan = replace(self.plan, release=time(20))
        with patch("monitor.appointment_page", return_value=date_page("该号从19:30开始预约")), \
                patch("monitor.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.combine(TODAY, time(19))
            self.assertEqual(prepare(plan).start.time(), time(19, 30))
            clock.now.return_value = datetime.combine(TODAY, time(19, 31))
            with self.assertRaises(PageError):
                prepare(plan)

    def test_countdown_never_invokes_early(self):
        start = datetime.combine(TODAY, time(20))
        stop = Mock()
        stop.is_set.return_value = False
        with patch("monitor.datetime") as clock:
            clock.now.side_effect = [start - timedelta(seconds=1.5), start - timedelta(seconds=.5), start]
            countdown(replace(self.target, start=start), stop, self.report)
        self.assertEqual([args.args[0] for args in stop.wait.call_args_list], [1, .5])

    def test_cancel_before_release(self):
        self.stop.set()
        with patch("monitor.appointment_page") as locate:
            watch_dates(replace(self.target, start=datetime.now() + timedelta(minutes=1)),
                        self.plan, self.stop, self.report)
            locate.assert_not_called()

    def test_login_prompt_blocks_action(self):
        page = date_page()
        page.document.elements.append(Control("Window", elements=[Control("Text", "请重新登录")]))
        root = Control("Window", elements=[page.document])
        root.class_name = "Chrome_WidgetWin_0"
        with patch("wechat.Desktop") as desktop, patch("wechat.is_wechat_window", return_value=True):
            desktop.return_value.windows.return_value = [SimpleNamespace(handle=1, element_info=root)]
            with self.assertRaisesRegex(PageError, "登录"):
                appointment_page(1)
            desktop.return_value.windows.assert_called_once_with(handle=1)

    def test_refresh_requires_unique_enabled_button(self):
        page = date_page()
        self.assertEqual(refresh_button(page).name, "刷新")
        page.document.elements.append(Control("Button", "刷新页面"))
        self.assertIsNone(refresh_button(page))
        with patch("monitor.appointment_page", return_value=page), patch("wechat.UIAWrapper") as wrapper:
            refresh_once(self.target, self.plan, self.stop, self.report)
            wrapper.assert_not_called()

    def test_refresh_rejects_changed_doctor(self):
        with patch("monitor.appointment_page", side_effect=[date_page(), date_page(doctor="其他")]), \
                patch("wechat.UIAWrapper") as wrapper:
            with self.assertRaises(PageError):
                refresh_once(self.target, self.plan, self.stop, self.report)
            wrapper.return_value.invoke.assert_called_once()

    def test_refresh_timeout_no_retry(self):
        with patch("monitor.appointment_page", return_value=date_page()), \
                patch("monitor.monotonic", side_effect=[0, 10]), patch("wechat.UIAWrapper") as wrapper:
            with self.assertRaisesRegex(PageError, "未能确认"):
                refresh_once(self.target, self.plan, self.stop, self.report)
            wrapper.return_value.invoke.assert_called_once()

    def test_no_rebinding_during_regular_watch(self):
        with patch("monitor.appointment_page", return_value=date_page(section_id=(2,))):
            with self.assertRaises(PageError):
                checked_page(self.target)

    def test_recheck_before_date_click(self):
        with patch("wechat.appointment_page", return_value=date_page("可预约", doctor="另一门诊")), \
                patch("wechat.UIAWrapper") as wrapper:
            with self.assertRaises(PageError):
                open_date(1, (1,), self.slot, (DAY,), self.stop, doctor=DOCTOR, campuses=CAMPUS)
            wrapper.assert_not_called()

    def test_time_buttons_only_accept_valid_enabled_ranges(self):
        page = dialog(Control("Button", "15点00分至14点00分"), Control("Button", RANGE, enabled=False),
                      Control("Button", "25点00分至26点00分"), Control("Button", RANGE))
        self.assertEqual([start for start, _, _ in time_buttons(page.section)], [time(15)])

    def test_no_click_for_wrong_day_duplicate_time_or_manual_mode(self):
        page = dialog(Control("Button", RANGE))
        duplicate = dialog(Control("Button", RANGE), Control("Button", RANGE))
        for current, value in ((replace(page, selected_day=TODAY), time(15)), (page, None),
                               (duplicate, time(15)), (page, time(16)), (replace(page, campuses=()), time(15))):
            with patch("monitor.appointment_page", return_value=current), patch("wechat.UIAWrapper") as wrapper:
                handoff(self.target, self.slot, value, self.stop)
                wrapper.assert_not_called()

    def test_available_before_refresh_opens_date_only(self):
        page = date_page("可预约")
        target = replace(self.target, start=datetime.now())
        plan = replace(self.plan, release=time(20), refresh=True)
        with patch("monitor.appointment_page", side_effect=[page, dialog(Control("Button", RANGE))]), \
                patch("wechat.appointment_page", return_value=page), patch("wechat.UIAWrapper") as wrapper:
            result = watch_dates(target, plan, self.stop, self.report)
            self.assertIn("请在微信选号", result)
            wrapper.return_value.invoke.assert_called_once()
            self.assertEqual(wrapper.call_args.args[0].name, "可预约")

    def test_end_to_end_release_refresh_date_and_time(self):
        before = date_page()
        after = date_page("可预约", section_id=(2,))
        times = dialog(Control("Button", RANGE), Control("Button", "提交预约"))
        target = replace(self.target, start=datetime.now())
        plan = replace(self.plan, refresh=True, release=time(20), preferred=time(15))
        with patch("monitor.appointment_page", side_effect=[before, before, after, after, times]), \
                patch("wechat.appointment_page", return_value=after), patch("wechat.UIAWrapper") as wrapper:
            result = watch_dates(target, plan, self.stop, self.report)
            self.assertIn("尚未确认预约成功", result)
            self.assertIn("ms", result)
            self.assertEqual([call.args[0].name for call in wrapper.call_args_list], ["刷新", "可预约", RANGE])
            self.assertEqual(wrapper.return_value.invoke.call_count, 3)

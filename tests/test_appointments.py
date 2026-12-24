from dataclasses import dataclass, field
from datetime import date
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from slots import AmbiguousSlot, Slot, date_from_label, select_slot
from wechat import appointment_page, date_page_doctor, date_rows, doctor_rows, invoke, time_dialog_day


@dataclass
class Control:
    control_type: str
    name: str = ""
    elements: list["Control"] = field(default_factory=list)
    visible: bool = True
    enabled: bool = True

    def children(self, control_type=None, title=None):
        return [
            child for child in self.elements
            if (control_type is None or child.control_type == control_type)
            and (title is None or child.name == title)
        ]

    def descendants(self, **criteria):
        found = self.children(**criteria)
        for child in self.elements:
            found.extend(child.descendants(**criteria))
        return found


class AppointmentTests(TestCase):
    def setUp(self):
        self.today = date(2026, 12, 24)
        self.first = date(2026, 12, 28)
        self.backup = date(2026, 12, 29)

    def test_date_labels_include_year_rollover(self):
        self.assertEqual(date_from_label("1月2日，星期六", self.today), date(2027, 1, 2))
        self.assertEqual(date_from_label("2026年12月28日，普通门诊", self.today), self.first)
        self.assertIsNone(date_from_label("12月32日", self.today))

    def test_date_and_status_must_be_in_the_same_row(self):
        full = Control("Hyperlink", "已约满")
        available = Control("Button", "可预约")
        section = Control("Group", elements=[
            Control("ListItem", elements=[Control("Group", "12月28日，普通门诊"), full]),
            Control("ListItem", elements=[Control("Group", "12月29日，普通门诊"), available]),
            Control("ListItem", elements=[Control("Group", "12月30日，普通门诊"),
                                         Control("Hyperlink", "可预约")]),
        ])
        rows = date_rows(section, self.today)
        self.assertEqual([(row.value.day, row.value.available) for row in rows],
                         [(self.first, False), (self.backup, True)])
        self.assertIs(rows[1].action, available)

    def test_slot_order_and_ambiguity(self):
        first = Slot(self.first, "普通门诊", True)
        backup = Slot(self.backup, "普通门诊", True)
        self.assertEqual(select_slot([backup, first], (self.first, self.backup)), first)
        self.assertEqual(select_slot([backup], (self.first, self.backup)), backup)
        with self.assertRaises(AmbiguousSlot):
            select_slot([first, first, backup], (self.first, self.backup))

    def test_doctor_row_uses_link_from_observed_control(self):
        link = Control("Hyperlink", "预约挂号")
        section = Control("Group", elements=[Control("ListItem", elements=[
            Control("Button", "医生头像 当天"),
            Control("Button", "牙周科门诊 预约挂号 牙周治疗", [link]),
        ])])
        rows = doctor_rows(section)
        self.assertEqual([row.value.name for row in rows], ["牙周科门诊"])
        self.assertIs(rows[0].action, link)

    def test_page_requires_hospital_context(self):
        document = Control("Document", "普通门诊", [
            Control("StatusBar", elements=[Control("Text", "选择医生")]),
            Control("Group", "选择医生"),
        ])
        with patch("wechat.Desktop") as desktop, patch("wechat.is_wechat_window", return_value=True):
            desktop.return_value.windows.return_value = [SimpleNamespace(
                handle=1, element_info=Control("Window", elements=[document]),
            )]
            self.assertIsNone(appointment_page())
            document.elements.append(Control("ListItem", "枫林路总院区"))
            self.assertEqual(appointment_page().title, "选择医生")

    def test_time_dialog_uses_its_own_date(self):
        dialog = Control("Window", elements=[
            Control("Text", "12月28日 星期一"),
            Control("Button", "关闭"),
            Control("Button", "15点00分至15点30分"),
        ])
        self.assertEqual(time_dialog_day(dialog, self.today), self.first)
        dialog.elements.pop()
        self.assertIsNone(time_dialog_day(dialog, self.today))

    def test_date_page_identifies_the_displayed_doctor(self):
        date_page = Control("Group", elements=[Control("Button", "医生头像 牙周科门诊")])
        self.assertEqual(date_page_doctor(date_page), "牙周科门诊")
        date_page.elements.append(Control("Button", "医生头像 另一个门诊"))
        self.assertIsNone(date_page_doctor(date_page))

    def test_stopped_does_not_invoke_control(self):
        stop = Event()
        stop.set()
        with patch("wechat.UIAWrapper") as wrapper:
            self.assertFalse(invoke(Control("Button", "可预约"), "Button", "可预约", stop))
        wrapper.assert_not_called()

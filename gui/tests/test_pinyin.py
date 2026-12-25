import os
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QPushButton, QPlainTextEdit, QWidget

from MiniAgent.miniagent.pinyin_input import PinyinInput
from MiniAgent.miniagent.input_method import configure_input_method


class PinyinTests(TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.edit = QLineEdit()
        self.edit.show()
        self.edit.setFocus()
        self.app.processEvents()
        self.addCleanup(self.edit.close)

    def make_input(self):
        ime = PinyinInput(self.app)
        self.addCleanup(self.app.removeEventFilter, ime)
        self.addCleanup(self.app.focusChanged.disconnect, ime.focus_changed)
        return ime

    def test_system_ime_and_return_from_fallback(self):
        with patch.dict(os.environ, {"WSL_DISTRO_NAME": "test", "QT_IM_MODULE": "ibus"}, clear=True):
            configure_input_method()
            self.assertEqual(os.environ["QT_IM_MODULE"], "ibus")
            ime = self.make_input()
            self.assertFalse(ime.local)
            ime.toggle()
            self.assertTrue(ime.chinese)
            ime.toggle()
            self.assertFalse(ime.local)
            QTest.keyClick(self.edit, Qt.Key_Shift)
            self.assertFalse(ime.chinese)

    def test_wsl_candidate_panel_number_and_click(self):
        with patch.dict(os.environ, {"WSL_DISTRO_NAME": "test"}, clear=True):
            configure_input_method()
            self.assertEqual(os.environ["QT_IM_MODULE"], "compose")
            ime = self.make_input()
        window = QWidget()
        window.resize(720, 480)
        edit = QPlainTextEdit(window)
        edit.setPlaceholderText('请输入')
        window.show()
        self.addCleanup(window.close)
        edit.setFocus()
        self.app.processEvents()
        QTest.keyClick(edit, Qt.Key_Shift)
        for mouse in (False, True):
            QTest.keyClicks(edit, "dizhi")
            self.assertEqual(ime.pending, "dizhi")
            self.assertEqual(edit.placeholderText(), "")
            self.assertTrue(ime.panel.isVisible())
            self.assertTrue(window.rect().contains(ime.panel.geometry()))
            buttons = ime.panel.findChildren(QPushButton)
            choices = [button.toolTip() for button in buttons]
            self.assertIn("地质", choices)
            index = choices.index("地址")
            if mouse:
                QTest.mouseClick(buttons[index], Qt.LeftButton)
            else:
                QTest.keyClicks(edit, str(index + 1))
            self.assertEqual(edit.toPlainText(), "地址")
            self.assertIsNone(ime.panel)
            self.assertEqual(edit.placeholderText(), "请输入")
            edit.clear()

    def test_choose_prefix_learn_and_ignore_password(self):
        ime = self.make_input()
        ime.toggle()
        QTest.keyClicks(self.edit, "nihao")
        self.assertEqual(ime.options[0], "你好")
        QTest.keyClicks(self.edit, str(1 + ime.options.index("你")))
        self.assertEqual(self.edit.text(), "你")
        self.assertEqual(ime.pending, "hao")
        second = ime.options[1]
        QTest.keyClicks(self.edit, "2hao")
        self.assertEqual(ime.options[0], second)
        QTest.keyClick(self.edit, Qt.Key_Escape)
        self.edit.clear()
        self.edit.setEchoMode(QLineEdit.Password)
        QTest.keyClicks(self.edit, "nihao")
        self.assertEqual(self.edit.text(), "nihao")
        self.assertFalse(ime.pending)

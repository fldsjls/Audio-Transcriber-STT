import tkinter as tk
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ui.transcript_view import SearchController


class MainSearchTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        self.text = tk.Text(self.root)
        self.changes = []
        self.search = SearchController(SimpleNamespace(_textbox=self.text),
                                       on_change=lambda: self.changes.append(True))

    def _replace_text(self, value):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", value)
        self.text.configure(state="disabled")

    def test_replacing_text_invalidates_cached_results_before_idle(self):
        self._replace_text("alpha beta alpha")
        self.assertEqual(self.search.search("alpha"), 2)
        self.root.update()
        self.assertFalse(self.search.needs_refresh("alpha"))

        self._replace_text("a replacement transcript")
        self.assertTrue(self.search.needs_refresh("alpha"))
        self.assertEqual(self.search.search("alpha", preserve=True), 0)
        self.assertFalse(self.text.tag_ranges("search_cur"))
        self.assertEqual(self.search.current(), 0)

    def test_content_change_callback_waits_for_edits_and_ignores_tag_changes(self):
        self._replace_text("施工记录")
        self.root.update()
        self.assertEqual(self.changes, [True])
        self.assertTrue(self.search.needs_refresh("施工"))
        self.assertEqual(self.search.search("施工"), 1)
        self.search.next()
        self.root.update()
        self.assertEqual(self.changes, [True])
        self.assertFalse(self.search.needs_refresh("施工"))
        self.assertTrue(self.search.needs_refresh("记录"))

    def test_preserve_tracks_the_same_hit_when_earlier_text_moves_it(self):
        self._replace_text("Alpha\nbeta\nALPHA")
        self.assertEqual(self.search.search(" alpha "), 2)
        self.assertEqual(self.search.query, "alpha")
        self.search.next()

        self.text.configure(state="normal")
        self.text.insert("1.0", "new line\n")
        self.text.configure(state="disabled")
        with patch.object(self.text, "see", wraps=self.text.see) as see:
            self.assertEqual(self.search.search("alpha", preserve=True, reveal=False), 2)
            see.assert_not_called()
        self.assertEqual(self.search.current(), 2)
        self.assertEqual(tuple(map(str, self.text.tag_ranges("search_cur"))), ("4.0", "4.5"))

    def test_initial_previous_selects_last_then_navigation_wraps(self):
        self._replace_text("甲施工\n乙施工")
        self.assertEqual(self.search.search("施工", backwards=True), 2)
        self.assertEqual(self.search.current(), 2)
        self.search.next()
        self.assertEqual(self.search.current(), 1)
        self.search.prev()
        self.assertEqual(self.search.current(), 2)

    def test_clearing_query_removes_all_highlight_tags(self):
        self._replace_text("施工施工")
        self.assertEqual(self.search.search("施工"), 2)
        self.assertEqual(self.search.search("  "), 0)
        self.assertFalse(self.text.tag_ranges("search"))
        self.assertFalse(self.text.tag_ranges("search_cur"))
        self.assertFalse(self.search.needs_refresh(""))


class MainWindowSearchTests(unittest.TestCase):
    def setUp(self):
        from app import TranscriberApp

        with patch("ui.course_models.AIModelChooser.refresh"), patch.object(TranscriberApp, "_autopaste_url"):
            try:
                app = TranscriberApp()
            except tk.TclError as error:
                if "display" not in str(error).lower():
                    raise
                self.skipTest(f"Tk display unavailable: {error}")
        def close_window():
            for callback in app.tk.splitlist(app.tk.call("after", "info")):
                app.tk.call("after", "cancel", callback)
            app.destroy()

        self.app = app
        self.addCleanup(close_window)

    def _expect_count(self, value):
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            self.app.update()
            if self.app.search_count.cget("text") == value:
                break
            time.sleep(0.01)
        self.assertEqual(self.app.search_count.cget("text"), value)

    def test_clicking_placeholder_and_pasting_chinese_enables_navigation(self):
        app = self.app
        app._set_text(app.txt_transcript, "施工记录\n施工步骤")
        app.update()
        app.focus_force()
        app.update()
        placeholder = app.search_entry._overlay
        self.assertTrue(placeholder.winfo_ismapped())
        placeholder.event_generate("<ButtonPress-1>", x=6, y=8)
        placeholder.event_generate("<ButtonRelease-1>", x=6, y=8)
        app.update()
        entry = app.focus_get()
        self.assertIs(entry, app.search_entry._entry)

        app.tk.eval("rename ::tk::GetSelection ::tk::SavedGetSelection")
        app.tk.createcommand("::tk::GetSelection", lambda *_: "施工")
        try:
            entry.event_generate("<<Paste>>")
            self._expect_count("1/2")
        finally:
            app.tk.deletecommand("::tk::GetSelection")
            app.tk.eval("rename ::tk::SavedGetSelection ::tk::GetSelection")

        entry.event_generate("<Return>")
        self._expect_count("2/2")
        app.search_next_btn.invoke()
        self._expect_count("1/2")
        entry.event_generate("<Shift-Return>")
        self._expect_count("2/2")

    def test_scope_switch_tab_and_replacement_keep_visible_matches_updated(self):
        from app import SEARCH_ALL_TABS, SEARCH_CURRENT_TAB, TAB_CHAT, TAB_LOG, TAB_SUMMARY, TAB_TRANSCRIPT

        app = self.app
        keyword = "施工"
        app._set_text(app.txt_transcript, f"{keyword}记录\n{keyword}步骤")
        app._set_text(app.txt_summary, "摘要无符合内容")
        app._set_text(app.txt_chat, f"关于{keyword}的回答")
        app._set_text(app.txt_log, f"日志：{keyword}任务完成")
        self.assertEqual(app.search_scope.get(), SEARCH_CURRENT_TAB)
        app.search_entry.set(keyword)
        self._expect_count("1/2")
        self.assertFalse(app.txt_chat._textbox.tag_ranges("search"))

        with patch.object(app.txt_chat._textbox, "see", wraps=app.txt_chat._textbox.see) as see_chat:
            app.search_scope_menu._dropdown_callback(SEARCH_ALL_TABS)
            self._expect_count("1/2 · 共 4 处")
            self.assertTrue(app.txt_chat._textbox.tag_ranges("search"))
            self.assertTrue(app.txt_log._textbox.tag_ranges("search"))
            app._set_text(app.txt_chat, f"新{keyword}回答，含有更多{keyword}信息")
            self._expect_count("1/2 · 共 5 处")
            see_chat.assert_not_called()

        app.tabs._segmented_button_callback(TAB_SUMMARY)
        self._expect_count("0/0 · 共 5 处")
        self.assertEqual(app.search_next_btn.cget("state"), "disabled")
        app._select_result_tab(TAB_CHAT)
        self._expect_count("1/2 · 共 5 处")
        app._select_result_tab(TAB_LOG)
        self._expect_count("1/1 · 共 5 处")
        app._select_result_tab(TAB_TRANSCRIPT)
        self._expect_count("1/2 · 共 5 处")

        app.search_scope_menu._dropdown_callback(SEARCH_CURRENT_TAB)
        self._expect_count("1/2")
        self.assertFalse(app.txt_chat._textbox.tag_ranges("search_cur"))
        app._set_text(app.txt_transcript, "替换后的正文")
        app._search_next()
        self.assertEqual(app.search_count.cget("text"), "0/0")
        self.assertFalse(app.txt_transcript._textbox.tag_ranges("search_cur"))
        app.search_scope_menu._dropdown_callback(SEARCH_ALL_TABS)
        self._expect_count("0/0 · 共 3 处")
        app.search_entry.set("")
        self._expect_count("")
        for controller in app._search.values():
            self.assertFalse(controller.tw.tag_ranges("search"))


if __name__ == "__main__":
    unittest.main()

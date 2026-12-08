import tkinter as tk
import unittest

import customtkinter as ctk

from ui.widgets import SourceEntry


class SourceEntryTests(unittest.TestCase):
    def test_clicking_compact_readonly_value_allows_native_copy(self):
        try:
            root = ctk.CTk()
        except tk.TclError as error:
            if "display" not in str(error).lower():
                raise
            self.skipTest(f"Tk display unavailable: {error}")
        self.addCleanup(root.destroy)
        entry = SourceEntry(root, width=155, state="readonly", copy_full=True)
        path = "C:/下载/" + "课程资料/" * 8 + "二建复习视频.mp4"
        entry.set(path)
        entry.pack()
        root.update()
        root.focus_force()
        root.update()
        self.assertTrue(entry._overlay.winfo_ismapped())
        self.assertIn("…", entry._overlay.cget("text"))
        self.assertEqual(entry._overlay.cget("cursor"), "xterm")

        entry._overlay.event_generate("<Button-1>", x=4, y=4)
        root.update()
        self.assertIs(root.focus_get(), entry._entry)
        self.assertFalse(entry._overlay.winfo_ismapped())

        clipboard_calls = []

        def capture_clipboard(*args):
            clipboard_calls.append(args)

        root.tk.eval("rename clipboard saved_clipboard")
        root.tk.createcommand("clipboard", capture_clipboard)
        try:
            entry._entry.event_generate("<Control-KeyPress-a>")
            entry._entry.event_generate("<<Copy>>")
            self.assertEqual(clipboard_calls[-1][-1], path)
            entry._entry.event_generate("<KeyPress>", keysym="x")
            self.assertEqual(entry.get(), path)
            entry._copy_menu.invoke(0)
            self.assertEqual(clipboard_calls[-1][-1], path)
        finally:
            root.tk.deletecommand("clipboard")
            root.tk.eval("rename saved_clipboard clipboard")

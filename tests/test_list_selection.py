import unittest

from ui.selection import select_rows, selection_modifiers


class ListSelectionTests(unittest.TestCase):
    def test_click_replaces_selection_and_control_toggles_without_losing_anchor(self):
        order = ["a", "b", "c", "d"]
        selected, anchor = select_rows(order, {"a", "d"}, "a", "c")
        self.assertEqual((selected, anchor), ({"c"}, "c"))
        selected, anchor = select_rows(order, selected, anchor, "a", control=True)
        self.assertEqual((selected, anchor), ({"a", "c"}, "a"))
        self.assertEqual(select_rows(order, selected, anchor, "a", control=True), ({"c"}, "a"))

    def test_shift_uses_visible_display_order_and_keeps_anchor(self):
        order = ["d", "b", "b", "a"]
        self.assertEqual(select_rows(order, {"a", "hidden"}, "a", "d", shift=True),
                         ({"d", "b", "a"}, "a"))
        self.assertEqual(select_rows(order, {"d", "hidden"}, "b", "a", control=True, shift=True),
                         ({"d", "b", "a"}, "b"))
        self.assertEqual(select_rows(order, {"a"}, "hidden", "a", control=True, shift=True), ({"a"}, "a"))
        self.assertEqual(select_rows(order, {"hidden"}, "hidden", "a", shift=True), ({"a"}, "a"))

    def test_only_keyboard_modifier_bits_affect_selection(self):
        self.assertEqual(selection_modifiers(0x0100), (False, False))
        self.assertEqual(selection_modifiers(0x0001), (False, True))
        self.assertEqual(selection_modifiers(0x0105), (True, True))


if __name__ == "__main__":
    unittest.main()

"""Ordered selection shared by the file queue and frame list."""


def selection_modifiers(state):
    """Return the Control and Shift flags reported by Tk."""
    return bool(state & 0x0004), bool(state & 0x0001)


def select_rows(order, selected, anchor, key, *, control=False, shift=False):
    """Apply a desktop-list selection gesture and return its set and anchor."""
    order = list(dict.fromkeys(order))
    selected = set(selected).intersection(order)
    if anchor not in order:
        anchor = None
    if key not in order:
        return selected, anchor
    if shift:
        anchor = key if anchor is None else anchor
        first, last = sorted((order.index(anchor), order.index(key)))
        selected_range = set(order[first:last + 1])
        return selected | selected_range if control else selected_range, anchor
    if control:
        return selected ^ {key}, key
    return {key}, key

"""Mouse / keyboard injection. Takes KeyboardEvent.code from the browser (layout-independent)."""
from pynput.keyboard import Controller as KController, Key, KeyCode
from pynput.mouse import Button, Controller as MController

SPECIAL = {
    "Enter": Key.enter, "NumpadEnter": Key.enter, "Backspace": Key.backspace,
    "Tab": Key.tab, "Escape": Key.esc, "Space": Key.space,
    "ArrowUp": Key.up, "ArrowDown": Key.down, "ArrowLeft": Key.left, "ArrowRight": Key.right,
    "Delete": Key.delete, "Insert": Key.insert, "Home": Key.home, "End": Key.end,
    "PageUp": Key.page_up, "PageDown": Key.page_down,
    "ShiftLeft": Key.shift_l, "ShiftRight": Key.shift_r,
    "ControlLeft": Key.ctrl_l, "ControlRight": Key.ctrl_r,
    "AltLeft": Key.alt_l, "AltRight": Key.alt_r,
    "MetaLeft": Key.cmd, "MetaRight": Key.cmd_r, "OSLeft": Key.cmd, "OSRight": Key.cmd_r,
    "CapsLock": Key.caps_lock, "NumLock": Key.num_lock, "ContextMenu": Key.menu,
    "PrintScreen": Key.print_screen, "Pause": Key.pause, "ScrollLock": Key.scroll_lock,
}
for _i in range(1, 13):
    SPECIAL[f"F{_i}"] = getattr(Key, f"f{_i}")

VK = {
    "NumpadMultiply": 0x6A, "NumpadAdd": 0x6B, "NumpadSubtract": 0x6D,
    "NumpadDecimal": 0x6E, "NumpadDivide": 0x6F,
    "Semicolon": 0xBA, "Equal": 0xBB, "Comma": 0xBC, "Minus": 0xBD, "Period": 0xBE,
    "Slash": 0xBF, "Backquote": 0xC0, "BracketLeft": 0xDB, "Backslash": 0xDC,
    "BracketRight": 0xDD, "Quote": 0xDE, "IntlBackslash": 0xE2,
}
for _c in range(26):
    VK["Key" + chr(65 + _c)] = 0x41 + _c
for _d in range(10):
    VK[f"Digit{_d}"] = 0x30 + _d
    VK[f"Numpad{_d}"] = 0x60 + _d

BUTTONS = {0: Button.left, 1: Button.middle, 2: Button.right}

# In "single window" mode: block keys used to escape out of the window
BLOCK_ALWAYS = {"MetaLeft", "MetaRight", "OSLeft", "OSRight"}


def _resolve(code):
    if code in SPECIAL:
        return SPECIAL[code]
    if code in VK:
        return KeyCode.from_vk(VK[code])
    return None


class InputController:
    def __init__(self):
        self.mouse = MController()
        self.kb = KController()
        self.held_keys = set()
        self.held_buttons = set()

    # ---- mouse ----
    def move(self, x, y):
        self.mouse.position = (int(x), int(y))

    def button(self, b, down):
        btn = BUTTONS.get(int(b), Button.left)
        if down:
            self.mouse.press(btn)
            self.held_buttons.add(btn)
        elif btn in self.held_buttons:
            self.mouse.release(btn)
            self.held_buttons.discard(btn)

    def scroll(self, dx, dy):
        self.mouse.scroll(int(dx), int(dy))

    # ---- keyboard ----
    def _blocked(self, code):
        if code in BLOCK_ALWAYS:
            return True
        alt = "AltLeft" in self.held_keys or "AltRight" in self.held_keys
        ctrl = "ControlLeft" in self.held_keys or "ControlRight" in self.held_keys
        if alt and code in ("Tab", "Escape"):
            return True
        if ctrl and code == "Escape":
            return True
        return False

    def key(self, code, down, restricted=False):
        k = _resolve(code)
        if k is None:
            return
        if down:
            if restricted and self._blocked(code):
                return
            self.kb.press(k)
            self.held_keys.add(code)
        elif code in self.held_keys:
            self.kb.release(k)
            self.held_keys.discard(code)

    def combo(self, codes, restricted=False):
        for c in codes:
            self.key(c, True, restricted)
        for c in reversed(codes):
            self.key(c, False, restricted)

    def type_text(self, text):
        self.kb.type(text)  # sends Unicode -> can type accented text

    def release_all(self):
        for code in list(self.held_keys):
            try:
                self.kb.release(_resolve(code))
            except Exception:
                pass
        self.held_keys.clear()
        for btn in list(self.held_buttons):
            try:
                self.mouse.release(btn)
            except Exception:
                pass
        self.held_buttons.clear()

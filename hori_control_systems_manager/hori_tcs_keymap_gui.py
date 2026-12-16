#!/usr/bin/env python3
import glob
from locale import gettext as _
import os
import re
import select
import struct
import threading
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk

CONF_DIR = os.path.expanduser("~/.config/Hori")
CONF_FILE = os.path.join(CONF_DIR, "hori-tcs-keymap.conf")
PROFILE_KEYMAP_DIR = os.path.join(CONF_DIR, "profiles")
HEADER_FILE = "/usr/include/linux/input-event-codes.h"

MAX_BUTTONS = {
    "wheel": 54,
    "shifter": 43,
}

# Linux input_event format (64-bit: timeval 16B + type 2B + code 2B + value 4B = 24 bytes)
EVENT_FORMAT = "llHHi"
EVENT_SIZE = struct.calcsize(EVENT_FORMAT)
EV_KEY = 0x01

FALLBACK_KEYCODES = {
    "Escape": 1, "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9, "9": 10, "0": 11,
    "minus": 12, "equal": 13, "BackSpace": 14, "Tab": 15,
    "q": 16, "w": 17, "e": 18, "r": 19, "t": 20, "y": 21, "u": 22, "i": 23, "o": 24, "p": 25,
    "Return": 28, "a": 30, "s": 31, "d": 32, "f": 33, "g": 34, "h": 35, "j": 36, "k": 37, "l": 38,
    "z": 44, "x": 45, "c": 46, "v": 47, "b": 48, "n": 49, "m": 50,
    "comma": 51, "period": 52, "slash": 53, "space": 57, "Caps_Lock": 58,
    "F1": 59, "F2": 60, "F3": 61, "F4": 62, "F5": 63, "F6": 64, "F7": 65, "F8": 66, "F9": 67, "F10": 68,
    "F11": 87, "F12": 88, "Home": 102, "Up": 103, "Prior": 104, "Left": 105, "Right": 106,
    "End": 107, "Down": 108, "Next": 109, "Insert": 110, "Delete": 111, "Pause": 119
}

GDK_TO_LINUX_NAME = {
    "Escape": "ESC", "BackSpace": "BACKSPACE", "Tab": "TAB", "ISO_Left_Tab": "TAB",
    "Return": "ENTER", "KP_Enter": "KPENTER",
    "space": "SPACE", "Caps_Lock": "CAPSLOCK", "Num_Lock": "NUMLOCK", "Scroll_Lock": "SCROLLLOCK",
    "minus": "MINUS", "equal": "EQUAL", "bracketleft": "LEFTBRACE", "bracketright": "RIGHTBRACE",
    "semicolon": "SEMICOLON", "apostrophe": "APOSTROPHE", "grave": "GRAVE", "backslash": "BACKSLASH",
    "comma": "COMMA", "period": "DOT", "slash": "SLASH",
    "Up": "UP", "Down": "DOWN", "Left": "LEFT", "Right": "RIGHT",
    "Home": "HOME", "End": "END", "Page_Up": "PAGEUP", "Page_Down": "PAGEDOWN",
    "Prior": "PAGEUP", "Next": "PAGEDOWN",
    "Insert": "INSERT", "Delete": "DELETE", "Pause": "PAUSE", "Print": "SYSRQ",
    "KP_Add": "KPPLUS", "KP_Subtract": "KPMINUS", "KP_Multiply": "KPASTERISK", "KP_Divide": "KPSLASH",
    "adiaeresis": "APOSTROPHE", "odiaeresis": "SEMICOLON", "udiaeresis": "LEFTBRACE", "ssharp": "MINUS"
}

MOD_KEYVALS = {
    Gdk.KEY_Control_L, Gdk.KEY_Control_R,
    Gdk.KEY_Shift_L, Gdk.KEY_Shift_R,
    Gdk.KEY_Alt_L, Gdk.KEY_Alt_R,
    Gdk.KEY_Super_L, Gdk.KEY_Super_R,
    Gdk.KEY_Meta_L, Gdk.KEY_Meta_R,
    Gdk.KEY_ISO_Level3_Shift
}


def load_linux_keycodes():
    name_to_code = {}
    code_to_name = {0: _("Unassigned")}

    if os.path.exists(HEADER_FILE):
        pattern = re.compile(r"^#define\s+KEY_([A-Z0-9_]+)\s+(0x[0-9a-fA-F]+|\d+)")
        with open(HEADER_FILE, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                m = pattern.match(line.strip())
                if m:
                    name = m.group(1)
                    val = int(m.group(2), 0)
                    if 0 < val < 256:
                        name_to_code[name] = val
                        if val not in code_to_name:
                            code_to_name[val] = f"KEY_{name}"

    if not name_to_code:
        for k, v in FALLBACK_KEYCODES.items():
            name_to_code[k.upper()] = v
            code_to_name[v] = f"KEY_{k.upper()}"

    return name_to_code, code_to_name


def format_combo(keycode, mods, code_to_name):
    if keycode == 0:
        return _("— (Unassigned)")
    parts = []
    if mods & 1:
        parts.append(_("Ctrl"))
    if mods & 2:
        parts.append(_("Shift"))
    if mods & 4:
        parts.append(_("Alt"))
    if mods & 8:
        parts.append(_("Super"))
    key_label = code_to_name.get(keycode, _("Code %d") % keycode)
    parts.append(key_label)
    return " + ".join(parts)


def map_evdev_code_to_button(code):
    """Converts Linux BTN_* codes to button numbers 1..54."""
    if 0x120 <= code <= 0x13f:
        return (code - 0x120) + 1
    if 0x2c0 <= code <= 0x2e7:
        return (code - 0x2c0) + 17
    return None


def _sanitize_profile_name(profile_name):
    if not profile_name:
        return None
    base = os.path.splitext(os.path.basename(profile_name))[0].strip()
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    return safe or None


class HoriKeymapTab(Gtk.Box):
    """GTK3 tab for HORI Truck Control System keymapping."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.set_border_width(12)

        self.name_to_code, self.code_to_name = load_linux_keycodes()
        self.mappings = {
            target: {i: (0, 0) for i in range(1, max_btn + 1)}
            for target, max_btn in MAX_BUTTONS.items()
        }
        self.active_profile = None
        self._on_changed_cb = None

        self.stop_event = threading.Event()
        self.capture_open = False

        self.load_from_sysfs_or_conf()
        self._build_ui()
        self.refresh_tables()
        self.start_evdev_listener()

        self.connect("destroy", self._on_destroy)

    def _build_ui(self):
        # Header: status + active profile + last hardware input
        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.status_lbl = Gtk.Label(xalign=0)
        top_bar.pack_start(self.status_lbl, True, True, 0)

        self.live_lbl = Gtk.Label(xalign=1)
        self.live_lbl.set_markup(f'<span foreground="#2ec27e"><b>{_("Last input: —")}</b></span>')
        top_bar.pack_end(self.live_lbl, False, False, 0)
        self.pack_start(top_bar, False, False, 0)

        # Profile indicator & auto-follow
        sub_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.auto_follow_chk = Gtk.CheckButton(
            label=_("Live detection: automatically select pressed button on Wheel/Shifter")
        )
        self.auto_follow_chk.set_active(True)
        sub_bar.pack_start(self.auto_follow_chk, True, True, 0)

        self.profile_lbl = Gtk.Label(xalign=1)
        self.profile_lbl.set_markup(f"<i>{_('Profile: Default')}</i>")
        sub_bar.pack_end(self.profile_lbl, False, False, 0)
        self.pack_start(sub_bar, False, False, 0)

        # Sub-notebook for Wheel / Shifter
        self.sub_notebook = Gtk.Notebook()
        self.pack_start(self.sub_notebook, True, True, 0)

        self.stores = {}
        self.trees = {}

        tabs = [
            ("wheel", _("Wheel (0F0D:017A – %d Buttons)") % MAX_BUTTONS["wheel"]),
            ("shifter", _("Shifter (0F0D:0186 – %d Buttons)") % MAX_BUTTONS["shifter"]),
        ]

        for target, title in tabs:
            store = Gtk.ListStore(int, str, str, str)
            tree = Gtk.TreeView(model=store)
            tree.set_headers_visible(True)
            tree.set_enable_search(False)

            col_btn = Gtk.TreeViewColumn(_("Button"), Gtk.CellRendererText(), text=1)
            col_btn.set_min_width(95)
            col_btn.set_alignment(0.5)

            col_map = Gtk.TreeViewColumn(_("Assigned Key / Combination"), Gtk.CellRendererText(), text=2)
            col_map.set_expand(True)

            col_raw = Gtk.TreeViewColumn(_("Keycode / Mods"), Gtk.CellRendererText(), text=3)
            col_raw.set_min_width(140)
            col_raw.set_alignment(0.5)

            tree.append_column(col_btn)
            tree.append_column(col_map)
            tree.append_column(col_raw)

            tree.connect("row-activated", self._on_row_activated, target)

            scrolled = Gtk.ScrolledWindow()
            scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            scrolled.set_shadow_type(Gtk.ShadowType.IN)
            scrolled.add(tree)

            self.stores[target] = store
            self.trees[target] = tree
            self.sub_notebook.append_page(scrolled, Gtk.Label(label=title))

        # Bottom button bar
        btn_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        assign_btn = Gtk.Button(label=_("Assign key (Double-click)"))
        assign_btn.connect("clicked", self._on_assign_clicked)
        btn_bar.pack_start(assign_btn, False, False, 0)

        clear_btn = Gtk.Button(label=_("Clear assignment"))
        clear_btn.connect("clicked", self._on_clear_clicked)
        btn_bar.pack_start(clear_btn, False, False, 0)

        apply_btn = Gtk.Button(label=_("Save & Apply"))
        apply_btn.get_style_context().add_class("suggested-action")
        apply_btn.connect("clicked", lambda _: self.save_and_apply())
        btn_bar.pack_end(apply_btn, False, False, 0)

        rescan_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.BUTTON)
        rescan_btn.set_tooltip_text(_("Rescan devices"))
        rescan_btn.connect("clicked", lambda _: self.update_device_status())
        btn_bar.pack_end(rescan_btn, False, False, 0)

        self.pack_start(btn_bar, False, False, 0)
        self.update_device_status()

    def get_sysfs_paths(self):
        paths = {}
        for p in glob.glob("/sys/bus/hid/devices/*:0F0D:017A.*/keymap"):
            paths["wheel"] = p
        for p in glob.glob("/sys/bus/hid/devices/*:0F0D:0186.*/keymap"):
            paths["shifter"] = p
        return paths

    def update_device_status(self):
        paths = self.get_sysfs_paths()
        conn_str = _("Connected")
        disc_str = _("Not found")
        w = f'<span foreground="#2ec27e">{conn_str}</span>' if "wheel" in paths else f'<span foreground="#e01b24">{disc_str}</span>'
        s = f'<span foreground="#2ec27e">{conn_str}</span>' if "shifter" in paths else f'<span foreground="#e01b24">{disc_str}</span>'
        self.status_lbl.set_markup(
            _("<b>Status:</b>  Wheel: %(wheel)s   |   Shifter: %(shifter)s")
            % {"wheel": w, "shifter": s}
        )

    def find_evdev_devices(self):
        devices = {}
        for sys_ev in glob.glob("/sys/class/input/event*"):
            try:
                dev_dir = os.path.join(sys_ev, "device")
                with open(os.path.join(dev_dir, "name"), "r", encoding="utf-8") as f:
                    name = f.read().strip()
                with open(os.path.join(dev_dir, "id/vendor"), "r", encoding="utf-8") as f:
                    vendor = f.read().strip().lower()
                with open(os.path.join(dev_dir, "id/product"), "r", encoding="utf-8") as f:
                    product = f.read().strip().lower()

                if vendor != "0f0d" or "Keyboard" in name or "Mouse" in name:
                    continue

                ev_node = os.path.join("/dev/input", os.path.basename(sys_ev))
                if not os.path.exists(ev_node):
                    continue

                if product == "017a":
                    devices["wheel"] = ev_node
                elif product == "0186":
                    devices["shifter"] = ev_node
            except OSError:
                continue
        return devices

    def start_evdev_listener(self):
        t = threading.Thread(target=self._evdev_worker, daemon=True)
        t.start()

    def _evdev_worker(self):
        fds = {}

        while not self.stop_event.is_set():
            if len(fds) < 2:
                found = self.find_evdev_devices()
                active_targets = set(fds.values())
                for target, path in found.items():
                    if target not in active_targets:
                        try:
                            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                            fds[fd] = target
                        except OSError:
                            pass

            if not fds:
                self.stop_event.wait(0.5)
                continue

            try:
                readable, _, _ = select.select(list(fds.keys()), [], [], 0.25)
            except OSError:
                readable = []

            for fd in readable:
                target = fds.get(fd)
                max_btn = MAX_BUTTONS.get(target, 54)
                try:
                    data = os.read(fd, EVENT_SIZE * 16)
                    if not data:
                        raise OSError("EOF")
                    for offset in range(0, len(data) - EVENT_SIZE + 1, EVENT_SIZE):
                        _, _, ev_type, ev_code, ev_val = struct.unpack_from(EVENT_FORMAT, data, offset)
                        if ev_type == EV_KEY and ev_val == 1:
                            btn = map_evdev_code_to_button(ev_code)
                            if btn and 1 <= btn <= max_btn:
                                GLib.idle_add(self.on_hardware_button_pressed, target, btn)
                except BlockingIOError:
                    pass
                except OSError:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    fds.pop(fd, None)

        for fd in list(fds.keys()):
            try:
                os.close(fd)
            except OSError:
                pass

    def on_hardware_button_pressed(self, target, btn):
        dev_label = _("Wheel") if target == "wheel" else _("Shifter")
        text = _("Last input: %(dev)s → Button %(btn)d") % {"dev": dev_label, "btn": btn}
        self.live_lbl.set_markup(f'<span foreground="#2ec27e"><b>{text}</b></span>')

        if self.capture_open or not self.auto_follow_chk.get_active():
            return False

        tab_idx = 0 if target == "wheel" else 1
        if self.sub_notebook.get_current_page() != tab_idx:
            self.sub_notebook.set_current_page(tab_idx)

        tree = self.trees[target]
        path = Gtk.TreePath.new_from_indices([btn - 1])
        tree.get_selection().select_path(path)
        tree.scroll_to_cell(path, None, True, 0.5, 0.0)
        return False

    def _read_conf_file(self, filepath):
        if not os.path.exists(filepath):
            return False
        for target, max_btn in MAX_BUTTONS.items():
            self.mappings[target] = {i: (0, 0) for i in range(1, max_btn + 1)}

        with open(filepath, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split()
                if len(parts) >= 3 and parts[0] in self.mappings:
                    target = parts[0]
                    max_btn = MAX_BUTTONS[target]
                    btn = int(parts[1])
                    kc = int(parts[2])
                    mods = int(parts[3]) if len(parts) >= 4 else 0
                    if 1 <= btn <= max_btn:
                        self.mappings[target][btn] = (kc, mods)
        return True

    def _write_conf_file(self, filepath):
        os.makedirs(os.path.dirname(filepath), exist_ok=True)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write("# HORI Truck Control System Keymap\n")
            f.write("# Format: <wheel|shifter> <button_nr> <linux_keycode> [mods]\n")
            for target in ("wheel", "shifter"):
                max_btn = MAX_BUTTONS[target]
                for btn in range(1, max_btn + 1):
                    kc, mods = self.mappings[target][btn]
                    if kc > 0:
                        f.write(f"{target} {btn} {kc} {mods}\n")

    def _apply_to_sysfs(self):
        paths = self.get_sysfs_paths()
        errors = []
        for target, sys_path in paths.items():
            max_btn = MAX_BUTTONS[target]
            try:
                with open(sys_path, "w", encoding="utf-8") as f:
                    for btn in range(1, max_btn + 1):
                        kc, mods = self.mappings[target][btn]
                        f.write(f"{btn} {kc} {mods}\n")
                        f.flush()
            except OSError as e:
                errors.append(f"{target}: {e}")
        return errors

    def load_from_sysfs_or_conf(self):
        self._read_conf_file(CONF_FILE)

        for target, path in self.get_sysfs_paths().items():
            max_btn = MAX_BUTTONS[target]
            try:
                with open(path, "r", encoding="utf-8") as f:
                    for line in f:
                        m = re.match(r"^\s*(\d+):\s*(\d+)\s*\(mods:\s*0x([0-9a-fA-F]+)\)", line)
                        if m:
                            btn = int(m.group(1))
                            kc = int(m.group(2))
                            mods = int(m.group(3), 16)
                            if 1 <= btn <= max_btn:
                                self.mappings[target][btn] = (kc, mods)
            except OSError:
                pass

    def load_profile_keymap(self, profile_name):
        """Called when switching the Oversteer profile."""
        safe = _sanitize_profile_name(profile_name)
        self.active_profile = safe
        if not safe:
            self.profile_lbl.set_markup(f"<i>{_('Profile: Default')}</i>")
            return

        self.profile_lbl.set_markup(
            _("<b>Profile:</b> %s") % GLib.markup_escape_text(safe)
        )
        prof_file = os.path.join(PROFILE_KEYMAP_DIR, f"{safe}.conf")
        if not self._read_conf_file(prof_file):
            for target, max_btn in MAX_BUTTONS.items():
                self.mappings[target] = {i: (0, 0) for i in range(1, max_btn + 1)}
        try:
            self._write_conf_file(CONF_FILE)
        except OSError:
            pass
        self._apply_to_sysfs()
        self.refresh_tables()

    def save_profile_keymap(self, profile_name):
        """Called when saving/creating an Oversteer profile."""
        safe = _sanitize_profile_name(profile_name)
        self.active_profile = safe
        if not safe:
            return
        self.profile_lbl.set_markup(
            _("<b>Profile:</b> %s") % GLib.markup_escape_text(safe)
        )
        prof_file = os.path.join(PROFILE_KEYMAP_DIR, f"{safe}.conf")
        try:
            self._write_conf_file(prof_file)
            self._write_conf_file(CONF_FILE)
        except OSError:
            pass
        self._apply_to_sysfs()

    def rename_profile_keymap(self, old_name, new_name):
        old_safe = _sanitize_profile_name(old_name)
        new_safe = _sanitize_profile_name(new_name)
        if not old_safe or not new_safe:
            return
        old_file = os.path.join(PROFILE_KEYMAP_DIR, f"{old_safe}.conf")
        new_file = os.path.join(PROFILE_KEYMAP_DIR, f"{new_safe}.conf")
        if os.path.exists(old_file):
            try:
                os.replace(old_file, new_file)
            except OSError:
                pass
        if self.active_profile == old_safe:
            self.active_profile = new_safe
            self.profile_lbl.set_markup(
                _("<b>Profile:</b> %s") % GLib.markup_escape_text(new_safe)
            )

    def delete_profile_keymap(self, profile_name):
        safe = _sanitize_profile_name(profile_name)
        if not safe:
            return
        prof_file = os.path.join(PROFILE_KEYMAP_DIR, f"{safe}.conf")
        if os.path.exists(prof_file):
            try:
                os.remove(prof_file)
            except OSError:
                pass
        if self.active_profile == safe:
            self.active_profile = None
            self.profile_lbl.set_markup(f"<i>{_('Profile: Default')}</i>")

    def refresh_tables(self):
        for target, store in self.stores.items():
            tree = self.trees[target]
            model, tree_iter = tree.get_selection().get_selected()
            sel_btn = model[tree_iter][0] if tree_iter else None

            store.clear()
            max_btn = MAX_BUTTONS[target]
            for btn in range(1, max_btn + 1):
                kc, mods = self.mappings[target][btn]
                label = format_combo(kc, mods, self.code_to_name)
                raw = f"{kc} (0x{mods:x})" if kc else "-"
                store.append([btn, _("Button %d") % btn, label, raw])

            if sel_btn:
                path = Gtk.TreePath.new_from_indices([sel_btn - 1])
                tree.get_selection().select_path(path)
                tree.scroll_to_cell(path, None, False, 0.0, 0.0)

    def _current_target_and_btn(self):
        idx = self.sub_notebook.get_current_page()
        target = "wheel" if idx == 0 else "shifter"
        tree = self.trees[target]
        model, tree_iter = tree.get_selection().get_selected()
        if not tree_iter:
            self._show_message(Gtk.MessageType.INFO, _("Notice"), _("Please select a button from the list first."))
            return None, None
        return target, model[tree_iter][0]

    def _on_row_activated(self, tree, path, column, target):
        model = tree.get_model()
        btn = model[path][0]
        self.capture_key_dialog(target, btn)

    def _on_assign_clicked(self, _button):
        target, btn = self._current_target_and_btn()
        if target and btn:
            self.capture_key_dialog(target, btn)

    def _on_clear_clicked(self, _button):
        target, btn = self._current_target_and_btn()
        if target and btn:
            self.mappings[target][btn] = (0, 0)
            self.refresh_tables()
            if callable(self._on_changed_cb):
                self._on_changed_cb()

    def resolve_gdk_key(self, event):
        if event.keyval in MOD_KEYVALS:
            return None

        mods = 0
        if event.state & Gdk.ModifierType.CONTROL_MASK:
            mods |= 1
        if event.state & Gdk.ModifierType.SHIFT_MASK:
            mods |= 2
        if event.state & Gdk.ModifierType.MOD1_MASK:
            mods |= 4
        if event.state & Gdk.ModifierType.SUPER_MASK:
            mods |= 8

        kc = None
        if event.hardware_keycode:
            candidate = event.hardware_keycode - 8
            if 0 < candidate < 256:
                kc = candidate

        if not kc:
            ks = Gdk.keyval_name(event.keyval) or ""
            linux_name = GDK_TO_LINUX_NAME.get(ks)
            if not linux_name:
                if ks.startswith("KP_") and len(ks) == 4 and ks[3].isdigit():
                    linux_name = f"KP{ks[3]}"
                else:
                    linux_name = ks.upper()
            kc = self.name_to_code.get(linux_name)

        return (kc, mods) if kc else None

    def capture_key_dialog(self, target, btn):
        self.capture_open = True
        parent = self.get_toplevel() if isinstance(self.get_toplevel(), Gtk.Window) else None

        dlg = Gtk.Dialog(
            title=_("Assign key – %(target)s Button %(btn)d") % {"target": target.upper(), "btn": btn},
            transient_for=parent,
            flags=Gtk.DialogFlags.MODAL | Gtk.DialogFlags.DESTROY_WITH_PARENT,
        )
        dlg.add_button(_("Cancel"), Gtk.ResponseType.CANCEL)
        dlg.set_default_size(400, 160)

        content = dlg.get_content_area()
        content.set_border_width(16)
        lbl = Gtk.Label(
            label=_("Press the desired key or combination now\n(e.g. Ctrl + S) for %(target)s Button %(btn)d...")
            % {"target": target.upper(), "btn": btn}
        )
        lbl.set_justify(Gtk.Justification.CENTER)
        content.pack_start(lbl, True, True, 12)

        def on_key_press(_widget, event):
            res = self.resolve_gdk_key(event)
            if res is None:
                return True
            kc, mods = res
            self.mappings[target][btn] = (kc, mods)
            self.refresh_tables()
            if callable(self._on_changed_cb):
                self._on_changed_cb()
            dlg.response(Gtk.ResponseType.OK)
            return True

        dlg.connect("key-press-event", on_key_press)
        dlg.show_all()
        dlg.run()
        dlg.destroy()
        self.capture_open = False

    def save_and_apply(self):
        try:
            self._write_conf_file(CONF_FILE)
            if self.active_profile:
                prof_file = os.path.join(PROFILE_KEYMAP_DIR, f"{self.active_profile}.conf")
                self._write_conf_file(prof_file)
        except OSError as e:
            self._show_message(Gtk.MessageType.ERROR, _("Error saving"), str(e))
            return

        errors = self._apply_to_sysfs()
        self.update_device_status()
        if errors:
            self._show_message(
                Gtk.MessageType.WARNING,
                _("Saved (with warning)"),
                _("Configuration was saved to %(file)s.\n\nError writing to sysfs (check udev permissions):\n%(err)s")
                % {"file": CONF_FILE, "err": "\n".join(errors)},
            )
        else:
            msg = _("Keymap saved and immediately activated in the driver!")
            if self.active_profile:
                msg += "\n" + _("(Profile '%s' was updated as well.)") % self.active_profile
            self._show_message(Gtk.MessageType.INFO, _("Success"), msg)

    def _show_message(self, msg_type, title, text):
        parent = self.get_toplevel() if isinstance(self.get_toplevel(), Gtk.Window) else None
        dlg = Gtk.MessageDialog(
            transient_for=parent,
            flags=Gtk.DialogFlags.MODAL,
            message_type=msg_type,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dlg.format_secondary_text(text)
        dlg.run()
        dlg.destroy()

    def _on_destroy(self, _widget):
        self.stop_event.set()

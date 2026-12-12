#!/usr/bin/env python3
from locale import gettext as _
import os
import threading
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk
try:
    from .hori_tcs_updater import DEVICE_PROFILES, HoriFlashEngine, UpdateState
except ImportError:
    from hori_tcs_updater import DEVICE_PROFILES, HoriFlashEngine, UpdateState


DEFAULT_FW_DIR = "/srv/Mirror/Programme/HORI Device Manager/FWUpdatePkg"


class HoriFirmwareTab(Gtk.Box):
    """Reusable GTK3 widget (tab/stack page) for Hori Control Systems Manager."""

    def __init__(self, fw_dir: str = DEFAULT_FW_DIR):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.set_border_width(12)
        self.fw_dir = fw_dir
        self.device_widgets = {}

        # Header bar inside tab (title + scan button)
        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header_lbl = Gtk.Label(xalign=0)
        header_lbl.set_markup(f"<b>{_('HORI Truck Control System – Firmware')}</b>")
        top_bar.pack_start(header_lbl, True, True, 0)

        self.refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.BUTTON)
        self.refresh_btn.set_tooltip_text(_("Rescan devices"))
        self.refresh_btn.connect("clicked", lambda _: self.refresh_devices())
        top_bar.pack_end(self.refresh_btn, False, False, 0)
        self.pack_start(top_bar, False, False, 0)

        # Device list (Oversteer ListBox style)
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        frame = Gtk.Frame()
        frame.add(self.listbox)
        self.pack_start(frame, False, False, 0)

        for profile in DEVICE_PROFILES.values():
            self.listbox.add(self._build_device_row(profile))

        # Options row (Dry-Run & Force)
        opt_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        self.dry_run_switch = Gtk.CheckButton(label=_("Dry-Run (simulation without flash write access)"))
        self.dry_run_switch.set_active(True)
        self.force_switch = Gtk.CheckButton(label=_("Force update (--force)"))
        opt_box.pack_start(self.dry_run_switch, False, False, 0)
        opt_box.pack_start(self.force_switch, False, False, 0)
        self.pack_start(opt_box, False, False, 0)

        # Progress bar & status
        prog_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.status_label = Gtk.Label(label=_("Ready."), xalign=0)
        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_show_text(True)
        prog_box.pack_start(self.status_label, False, False, 0)
        prog_box.pack_start(self.progress_bar, False, False, 0)
        self.pack_start(prog_box, False, False, 0)

        # Scrollable log view
        log_frame = Gtk.Frame(label=_("Log"))
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_monospace(True)
        self.log_buffer = self.log_view.get_buffer()
        scrolled.add(self.log_view)
        log_frame.add(scrolled)
        self.pack_start(log_frame, True, True, 0)

        self.refresh_devices()

    def _build_device_row(self, profile):
        row = Gtk.ListBoxRow()
        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        hbox.set_border_width(10)

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        title = Gtk.Label(xalign=0)
        title.set_markup(f"<b>{_(profile.name)}</b> <small>(PID 0x{profile.pid_runtime:04x})</small>")
        info_lbl = Gtk.Label(label=_("Status: Checking..."), xalign=0)
        vbox.pack_start(title, False, False, 0)
        vbox.pack_start(info_lbl, False, False, 0)
        hbox.pack_start(vbox, True, True, 0)

        file_btn = Gtk.FileChooserButton(
            title=_("Firmware package for %s") % _(profile.name),
            action=Gtk.FileChooserAction.OPEN,
        )
        flt = Gtk.FileFilter()
        flt.set_name(_("HORI Firmware (*.hjz)"))
        flt.add_pattern("*.hjz")
        file_btn.add_filter(flt)

        default_pkg = os.path.join(self.fw_dir, profile.pkg_filename)
        if os.path.isfile(default_pkg):
            file_btn.set_filename(default_pkg)
        hbox.pack_start(file_btn, False, False, 0)

        flash_btn = Gtk.Button(label=_("Start update"))
        flash_btn.get_style_context().add_class("suggested-action")
        flash_btn.connect("clicked", self._on_flash_clicked, profile.device_id)
        hbox.pack_start(flash_btn, False, False, 0)

        row.add(hbox)
        self.device_widgets[profile.device_id] = {
            "info": info_lbl,
            "file_btn": file_btn,
            "flash_btn": flash_btn,
        }
        return row

    def append_log(self, text: str):
        end_iter = self.log_buffer.get_end_iter()
        self.log_buffer.insert(end_iter, text + "\n")
        mark = self.log_buffer.create_mark(None, self.log_buffer.get_end_iter(), False)
        self.log_view.scroll_to_mark(mark, 0.0, True, 0.0, 1.0)

    def refresh_devices(self):
        engine = HoriFlashEngine()
        for dev_id, profile in DEVICE_PROFILES.items():
            widgets = self.device_widgets[dev_id]
            try:
                hw_id, fw_ver = engine.query_live_version(profile)
                widgets["info"].set_markup(
                    _("Connected | HW-ID: <b>%(hw)s</b> | Live Firmware: <b>%(fw)s</b> (0x%(fw_hex)04x)")
                    % {"hw": hw_id, "fw": fw_ver, "fw_hex": fw_ver}
                )
                widgets["flash_btn"].set_sensitive(True)
            except Exception as exc:
                widgets["info"].set_text(_("Unavailable (%s)") % exc)
                widgets["flash_btn"].set_sensitive(False)

    def _on_flash_clicked(self, _button, dev_id: str):
        profile = DEVICE_PROFILES[dev_id]
        widgets = self.device_widgets[dev_id]
        pkg_path = widgets["file_btn"].get_filename()
        if not pkg_path:
            self.append_log(_("Error: No .hjz file selected."))
            return

        dry_run = self.dry_run_switch.get_active()
        force = self.force_switch.get_active()
        self._set_controls_sensitive(False)
        self.progress_bar.set_fraction(0.0)
        self.append_log(
            _("--- Starting operation for %(name)s (dry_run=%(dry)s, force=%(force)s) ---")
            % {"name": _(profile.name), "dry": dry_run, "force": force}
        )

        def progress_callback(state: UpdateState, percent: int, msg: str):
            GLib.idle_add(self._update_ui_progress, state, percent, msg)

        def worker():
            engine = HoriFlashEngine(progress_cb=progress_callback)
            try:
                engine.run_update(profile, pkg_path, force=force, dry_run=dry_run)
            except Exception:
                pass
            finally:
                GLib.idle_add(self._on_worker_finished)

        threading.Thread(target=worker, daemon=True).start()

    def _update_ui_progress(self, state: UpdateState, percent: int, msg: str):
        self.progress_bar.set_fraction(percent / 100.0)
        self.progress_bar.set_text(f"{percent}% – {state.name}")
        self.status_label.set_text(msg)
        self.append_log(f"[{state.name}] {percent}%: {msg}")
        return False

    def _on_worker_finished(self):
        self._set_controls_sensitive(True)
        self.refresh_devices()
        return False

    def _set_controls_sensitive(self, sensitive: bool):
        self.refresh_btn.set_sensitive(sensitive)
        for widgets in self.device_widgets.values():
            widgets["flash_btn"].set_sensitive(sensitive)
            widgets["file_btn"].set_sensitive(sensitive)


class HoriUpdaterWindow(Gtk.ApplicationWindow):
    """Standalone host window for independent operation."""

    def __init__(self, app):
        super().__init__(application=app, title=_("HORI Truck Control System – Firmware Updater"))
        self.set_default_size(640, 520)

        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        header.set_title(_("HORI TCS Firmware Updater"))
        header.set_subtitle(_("Userspace Diagnostics & Flash Engine"))
        self.set_titlebar(header)

        self.tab_widget = HoriFirmwareTab()
        self.add(self.tab_widget)


class HoriUpdaterApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="org.oversteer.HoriTcsUpdater")

    def do_activate(self):
        win = HoriUpdaterWindow(self)
        win.show_all()


if __name__ == "__main__":
    app = HoriUpdaterApp()
    app.run(None)

"""AnyScan CSV: the GNOME app. Lists every recording, shows details, hints, a chart and the raw
data, and shares or exports them."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

from . import REPO_URL, __version__  # noqa: E402
from . import chart  # noqa: E402
from . import phone as ph  # noqa: E402
from .exports import FORMATS, default_name, export, summary_text, write_zip  # noqa: E402
from .hints import hints  # noqa: E402
from .library import CARCHECK_DIR, Library, load_settings, save_settings  # noqa: E402
from .query import by_phase, compare  # noqa: E402
from .recording import Recording, fmt_duration, fmt_num, fmt_size  # noqa: E402

APP_ID = "io.github.lell0.AnyScanCSV"
SERVICE = "anyscan-csv-sync.service"
HERE = Path(__file__).resolve().parent
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "anyscan-csv"
HINT_ICONS = {"good": ("emblem-ok-symbolic", "success", "OK"), "watch": ("dialog-warning-symbolic", "warning", "Watch"),
              "bad": ("dialog-error-symbolic", "error", "Check"), "info": ("dialog-information-symbolic", "dim-label", "Note")}
CSS = b"""
.chip { padding: 2px 10px; min-height: 26px; border-radius: 13px; }
.chart-card { padding: 0; }
.phone-bar { padding: 6px 12px; }
.day-header { padding: 12px 12px 4px 12px; font-size: 0.85em; font-weight: 700; opacity: 0.7; }
.big-title { font-size: 1.5em; font-weight: 800; }
"""


def _day_label(d: date) -> str:
    today = date.today()
    if d == today:
        return "Today"
    if d == today - timedelta(days=1):
        return "Yesterday"
    return d.strftime("%A %-d %B %Y")


def _service_active() -> bool:
    try:
        return subprocess.run(["systemctl", "--user", "is-active", "--quiet", SERVICE], timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _service_enabled() -> bool:
    try:
        return subprocess.run(["systemctl", "--user", "is-enabled", "--quiet", SERVICE], timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class RecRow(Adw.ActionRow):
    def __init__(self, path: Path, rec: Recording, info: dict):
        super().__init__()
        self.path, self.rec, self.info = path, rec, info
        car = info.get("car", "")
        self.set_title(GLib.markup_escape_text(car or rec.name))
        when = rec.start.strftime("%H:%M") if rec.start else "?"
        sub = f"{when} · {fmt_duration(rec.active_s)} · {len(rec.items)} item{'s' if len(rec.items) != 1 else ''}"
        if car:
            sub = f"{rec.name}\n{sub}"
        if info.get("notes"):
            sub += f" · {info['notes']}"
        self.set_subtitle(GLib.markup_escape_text(sub))
        self.set_subtitle_lines(2)
        self.set_title_lines(1)
        src = info.get("source")
        icon = {"phone": "phone-symbolic", "car-check": "folder-symbolic"}.get(src, "document-open-symbolic")
        img = Gtk.Image.new_from_icon_name(icon)
        img.add_css_class("dim-label")
        img.set_tooltip_text({"phone": f"Copied from {info.get('phone', 'the phone')}", "car-check": f"From Car-Check run {info.get('carcheck_run', '')}"}.get(src, "Imported"))
        self.add_suffix(img)
        self.day = rec.start.date() if rec.start else date.today()
        self.search_text = " ".join([rec.name, car, info.get("notes", ""), " ".join(i.name for i in rec.items)]).lower()


class Window(Adw.ApplicationWindow):
    def __init__(self, app: "App"):
        super().__init__(application=app, title="AnyScan CSV")
        self.app = app
        self.lib = app.lib
        self.set_default_size(1200, 780)
        self.current: RecRow | None = None
        self.chart_items: dict[str, set[int]] = {}
        self.hover_x = None
        self.last_sync = None
        self.syncing = False
        self._refresh_pending = False
        self._refreshing = False

        self.toasts = Adw.ToastOverlay()
        self.split = Adw.NavigationSplitView()
        self.split.set_min_sidebar_width(300)
        self.split.set_max_sidebar_width(400)
        self.toasts.set_child(self.split)
        self.set_content(self.toasts)

        self._build_sidebar()
        self._build_content()
        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 760sp"))
        bp.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(bp)
        self._actions()
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", self._on_drop)
        self.toasts.add_controller(drop)
        self.refresh()

        self.monitor = Gio.File.new_for_path(str(self.lib.root)).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
        self.monitor.connect("changed", lambda *_: self._queue_refresh())
        Adw.StyleManager.get_default().connect("notify::dark", lambda *_: self.chart_area.queue_draw())
        GLib.timeout_add_seconds(1, self._first_sync)

    # -- layout ------------------------------------------------------------------------------
    def _build_sidebar(self):
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        self.sync_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Copy new recordings from the phone now (Ctrl+R)")
        self.sync_btn.set_action_name("win.sync")
        self.sync_spin = Adw.Spinner() if hasattr(Adw, "Spinner") else Gtk.Spinner(spinning=True)
        self.sync_spin.set_visible(False)
        hb.pack_start(self.sync_btn)
        hb.pack_start(self.sync_spin)
        menu = Gio.Menu()
        s1 = Gio.Menu()
        s1.append("Copy new from phone now", "win.sync")
        s1.append("Import CSV files…", "win.import")
        if CARCHECK_DIR.is_dir():
            s1.append("Import from Car-Check runs", "win.import-carcheck")
        menu.append_section(None, s1)
        s2 = Gio.Menu()
        s2.append("Anyscan reports…", "win.reports")
        s2.append("Open library folder", "win.open-library")
        s2.append("Open removed recordings folder", "win.open-removed")
        menu.append_section(None, s2)
        s3 = Gio.Menu()
        s3.append("Preferences", "win.prefs")
        s3.append("Keyboard shortcuts", "win.shortcuts")
        s3.append("About AnyScan CSV", "win.about")
        menu.append_section(None, s3)
        hb.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu", primary=True))
        tv.add_top_bar(hb)

        self.search = Gtk.SearchEntry(placeholder_text="Search name, car, item, note")
        self.search.connect("search-changed", lambda *_: self.listbox.invalidate_filter())
        sb = Gtk.Box(margin_start=8, margin_end=8, margin_bottom=6)
        self.search.set_hexpand(True)
        sb.append(self.search)
        tv.add_top_bar(sb)

        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.MULTIPLE)
        self.listbox.add_css_class("navigation-sidebar")
        self.listbox.set_filter_func(self._filter)
        self.listbox.set_header_func(self._header)
        self.listbox.connect("selected-rows-changed", self._on_selection)
        self.listbox.connect("row-activated", lambda lb, row: self._show(row))
        scroller = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroller.set_child(self.listbox)

        self.empty = Adw.StatusPage(icon_name="document-open-symbolic", title="No recordings yet")
        self.empty.set_description(
            "Connect the phone by USB with USB debugging on. Every recording you save in Anyscan "
            "(Live Data › tick items › Custom › Data recording › Save › OK) is copied here by itself.")
        eb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.CENTER)
        b1 = Gtk.Button(label="Import from Car-Check runs", action_name="win.import-carcheck")
        b1.add_css_class("pill")
        b2 = Gtk.Button(label="Import CSV files…", action_name="win.import")
        b2.add_css_class("pill")
        b2.add_css_class("suggested-action")
        if CARCHECK_DIR.is_dir():
            b1.add_css_class("suggested-action")
            b2.remove_css_class("suggested-action")
            eb.append(b1)
        eb.append(b2)
        self.empty.set_child(eb)
        self.empty.add_css_class("compact")

        self.side_stack = Gtk.Stack()
        self.side_stack.add_named(scroller, "list")
        self.side_stack.add_named(self.empty, "empty")
        tv.set_content(self.side_stack)

        bar = Gtk.Box(spacing=8)
        bar.add_css_class("phone-bar")
        self.phone_icon = Gtk.Image.new_from_icon_name("phone-symbolic")
        self.phone_label = Gtk.Label(label="Looking for the phone…", xalign=0, hexpand=True, ellipsize=3, wrap=False)
        self.phone_label.add_css_class("caption")
        bar.append(self.phone_icon)
        bar.append(self.phone_label)
        tv.add_bottom_bar(bar)
        self.split.set_sidebar(Adw.NavigationPage.new(tv, "Recordings"))

    def _build_content(self):
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        self.vstack = Adw.ViewStack()
        sw = Adw.ViewSwitcher(stack=self.vstack, policy=Adw.ViewSwitcherPolicy.WIDE)
        hb.set_title_widget(sw)

        share = Gio.Menu()
        a = Gio.Menu()
        a.append("Copy file (paste into chat, mail or Files)", "win.copy-files")
        a.append("Copy summary as text", "win.copy-summary")
        a.append("Drag a recording from the list to drop it anywhere", "win.noop")
        share.append_section(None, a)
        p = Gio.Menu()
        to_phone = Gio.Menu()
        share_phone = Gio.Menu()
        for fmt in ("pdf", "original", "clean", "xlsx"):
            to_phone.append(FORMATS[fmt][0], f"win.to-phone::{fmt}")
            share_phone.append(FORMATS[fmt][0], f"win.share-phone::{fmt}")
        p.append_submenu("Share from the phone…", share_phone)
        p.append_submenu("Put a copy in the phone's Download folder", to_phone)
        share.append_section("Phone", p)
        o = Gio.Menu()
        o.append("Email…", "win.email")
        o.append("Open in spreadsheet", "win.open-sheet")
        o.append("Show in Files", "win.show-file")
        share.append_section(None, o)
        self.share_btn = Gtk.MenuButton(icon_name="send-to-symbolic", menu_model=share, tooltip_text="Share")
        save = Gio.Menu()
        f = Gio.Menu()
        for fmt in ("pdf", "clean", "xlsx", "original", "summary", "png"):
            f.append(FORMATS[fmt][0] + "…", f"win.save::{fmt}")
        f.append("ZIP with all of these…", "win.save::zip")
        save.append_section("Save as", f)
        r = Gio.Menu()
        r.append("Remove from library", "win.remove")
        save.append_section(None, r)
        self.save_btn = Gtk.MenuButton(icon_name="document-save-symbolic", menu_model=save, tooltip_text="Save / export")
        hb.pack_end(self.share_btn)
        hb.pack_end(self.save_btn)
        tv.add_top_bar(hb)
        bottom = Adw.ViewSwitcherBar(stack=self.vstack)
        tv.add_bottom_bar(bottom)

        # Overview
        self.overview_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=24, margin_bottom=24, margin_start=12, margin_end=12)
        clamp = Adw.Clamp(maximum_size=860, child=self.overview_box)
        ov = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=clamp)
        self.vstack.add_titled_with_icon(ov, "overview", "Overview", "view-list-bullet-symbolic")

        # Chart
        cbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        top = Gtk.Box(spacing=6)
        if hasattr(Adw, "WrapBox"):  # libadwaita 1.7+
            self.chips = Adw.WrapBox(hexpand=True, child_spacing=6, line_spacing=6)
        else:
            self.chips = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, hexpand=True, homogeneous=False,
                                     max_children_per_line=30, row_spacing=6, column_spacing=6)
        top.append(self.chips)
        allb = Gtk.Button(label="All", valign=Gtk.Align.START, tooltip_text="Show every item")
        allb.connect("clicked", lambda *_: self._chart_select(None))
        pngb = Gtk.Button(icon_name="image-x-generic-symbolic", valign=Gtk.Align.START, tooltip_text="Save the chart as a picture")
        pngb.set_action_name("win.save")
        pngb.set_action_target_value(GLib.Variant.new_string("png"))
        top.append(allb)
        top.append(pngb)
        cbox.append(top)
        self.chart_area = Gtk.DrawingArea(hexpand=True)
        self.chart_area.set_draw_func(self._draw_chart)
        mc = Gtk.EventControllerMotion()
        mc.connect("motion", self._chart_motion)
        mc.connect("leave", self._chart_leave)
        self.chart_area.add_controller(mc)
        frame = Gtk.Frame(child=self.chart_area)
        frame.add_css_class("card")
        frame.set_overflow(Gtk.Overflow.HIDDEN)
        csw = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER, child=frame)
        cbox.append(csw)
        hint = Gtk.Label(label="Move the pointer over the chart to read every item at that moment. Dashed lines mark pauses (cut out of the time axis).", xalign=0, wrap=True)
        hint.add_css_class("caption")
        hint.add_css_class("dim-label")
        cbox.append(hint)
        self.vstack.add_titled_with_icon(cbox, "chart", "Chart", "anyscan-chart-symbolic")

        # Data
        self.data_sw = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        self.vstack.add_titled_with_icon(self.data_sw, "data", "Data", "x-office-spreadsheet-symbolic")

        self.content_stack = Gtk.Stack()
        self.content_stack.add_named(self.vstack, "rec")
        none = Adw.StatusPage(icon_name="x-office-spreadsheet-symbolic", title="Pick a recording",
                              description="Ctrl or Shift + click picks several to share or save together.")
        self.content_stack.add_named(none, "none")
        tv.set_content(self.content_stack)
        self.content_page = Adw.NavigationPage.new(tv, "Recording")
        self.split.set_content(self.content_page)

    # -- actions -----------------------------------------------------------------------------
    def _actions(self):
        def add(name, cb, param=None, accels=None):
            a = Gio.SimpleAction.new(name, GLib.VariantType.new("s") if param else None)
            a.connect("activate", cb)
            self.add_action(a)
            if accels:
                self.app.set_accels_for_action(f"win.{name}" + (f"::{param}" if isinstance(param, str) and param != "s" else ""), accels)
            return a

        add("sync", lambda *_: self.sync(manual=True), accels=["<Ctrl>r", "F5"])
        add("import", self.on_import, accels=["<Ctrl>o"])
        add("import-carcheck", self.on_import_carcheck)
        add("open-library", lambda *_: self._launch(self.lib.root))
        add("reports", self.on_reports)
        add("open-removed", lambda *_: self._launch(self.lib.removed_dir))
        add("prefs", self.on_prefs, accels=["<Ctrl>comma"])
        add("about", self.on_about)
        add("shortcuts", self.on_shortcuts, accels=["<Ctrl>question"])
        add("noop", lambda *_: self.toast("Drag a row from the list onto Files, a browser chat or a mail window"))
        self.rec_actions = [
            add("copy-files", self.on_copy_files, accels=["<Ctrl><Shift>c"]),
            add("copy-summary", self.on_copy_summary),
            add("to-phone", self.on_to_phone, "s"),
            add("share-phone", self.on_share_phone, "s"),
            add("email", self.on_email, accels=["<Ctrl>e"]),
            add("open-sheet", self.on_open_sheet),
            add("show-file", self.on_show_file),
            add("save", self.on_save, "s"),
            add("remove", self.on_remove, accels=["Delete"]),
        ]
        self.app.set_accels_for_action("win.save::clean", ["<Ctrl>s"])
        self.app.set_accels_for_action("win.save::zip", ["<Ctrl><Shift>s"])
        key = Gtk.ShortcutController()
        key.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string("<Ctrl>f"), Gtk.CallbackAction.new(lambda *_: self.search.grab_focus() or True)))
        self.add_controller(key)
        self._update_actions()

    def _update_actions(self):
        on = bool(self.selected())
        for a in self.rec_actions:
            a.set_enabled(on)

    # -- list ----------------------------------------------------------------------------------
    def _queue_refresh(self):
        if not self._refresh_pending:
            self._refresh_pending = True
            GLib.timeout_add(400, self._do_refresh)

    def _do_refresh(self):
        self._refresh_pending = False
        self.refresh()
        return False

    def refresh(self, select: str | None = None):
        self._refreshing = True
        try:
            self._rebuild(select)
        finally:
            self._refreshing = False
        self._update_actions()

    def _rebuild(self, select: str | None):
        keep = select or (self.current.path.name if self.current else None)
        chosen = {r.path.name for r in self.selected()}
        rows = self.lib.recordings()
        self.listbox.remove_all()
        target = None
        for p, rec, info in rows:
            row = RecRow(p, rec, info)
            row.set_activatable(True)
            self._drag(row)
            self.listbox.append(row)
            if p.name == keep:
                target = row
        self.side_stack.set_visible_child_name("list" if rows else "empty")
        if target:
            self.listbox.select_row(target)
            for i in range(len(rows)):
                r = self.listbox.get_row_at_index(i)
                if r is not target and r.path.name in chosen and not select:
                    self.listbox.select_row(r)
            self._show(target, keep_tab=True)
        else:
            self.current = None
            self.content_stack.set_visible_child_name("none")

    def _filter(self, row: RecRow) -> bool:
        q = self.search.get_text().strip().lower()
        return all(w in row.search_text for w in q.split()) if q else True

    def _header(self, row: RecRow, before: RecRow | None):
        if before is None or before.day != row.day:
            lab = Gtk.Label(label=_day_label(row.day), xalign=0)
            lab.add_css_class("day-header")
            row.set_header(lab)
        else:
            row.set_header(None)

    def selected(self) -> list[RecRow]:
        return list(self.listbox.get_selected_rows())

    def _on_selection(self, lb):
        if self._refreshing:
            return
        rows = self.selected()
        self._update_actions()
        if len(rows) == 1 and rows[0] is not self.current:
            self._show(rows[0])
        elif len(rows) > 1:
            self.content_page.set_title(f"{len(rows)} recordings picked")

    def _drag(self, row: RecRow):
        ds = Gtk.DragSource(actions=Gdk.DragAction.COPY)

        def prepare(src, x, y):
            rows = self.selected() if row in self.selected() else [row]
            return self._files_provider([r.path for r in rows])
        ds.connect("prepare", prepare)
        ds.connect("drag-begin", lambda src, drag: src.set_icon(Gtk.IconTheme.get_for_display(self.get_display()).lookup_icon(
            "x-office-spreadsheet", None, 48, 1, Gtk.TextDirection.NONE, 0), 0, 0))
        row.add_controller(ds)

    def _files_provider(self, paths: list[Path]) -> Gdk.ContentProvider:
        files = [Gio.File.new_for_path(str(p)) for p in paths]
        fl = Gdk.FileList.new_from_array(files)
        uris = "\r\n".join(f.get_uri() for f in files) + "\r\n"
        gnome = "copy\n" + "\n".join(f.get_uri() for f in files)
        return Gdk.ContentProvider.new_union([
            Gdk.ContentProvider.new_for_value(GObject.Value(Gdk.FileList, fl)),
            Gdk.ContentProvider.new_for_bytes("x-special/gnome-copied-files", GLib.Bytes.new(gnome.encode())),
            Gdk.ContentProvider.new_for_bytes("text/uri-list", GLib.Bytes.new(uris.encode())),
        ])

    # -- showing one recording ---------------------------------------------------------------
    def _show(self, row: RecRow | None, keep_tab: bool = False):
        if row is None:
            return
        self.current = row
        rec, info = row.rec, row.info
        self.content_page.set_title(info.get("car") or rec.name)
        self.content_stack.set_visible_child_name("rec")
        self._fill_overview(row)
        self._fill_chips(row)
        self._fill_data(rec)
        self.chart_area.set_content_height(chart.needed_height(len(self._chart_sel(row))))
        self.chart_area.queue_draw()
        if self.split.get_collapsed():
            self.split.set_show_content(True)

    def _fill_overview(self, row: RecRow):
        box = self.overview_box
        while (c := box.get_first_child()) is not None:
            box.remove(c)
        rec, info = row.rec, row.info
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        t = Gtk.Label(label=info.get("car") or rec.name, xalign=0, wrap=True, selectable=True)
        t.add_css_class("big-title")
        head.append(t)
        sub = rec.start.strftime("%A %-d %B %Y, %H:%M:%S") if rec.start else ""
        if info.get("car"):
            sub = f"{rec.name} · {sub}"
        s = Gtk.Label(label=sub, xalign=0, wrap=True, selectable=True)
        s.add_css_class("dim-label")
        head.append(s)
        box.append(head)

        g = Adw.PreferencesGroup(title="Recording")
        span = f"{rec.start:%H:%M:%S} – {rec.end:%H:%M:%S}" if rec.start and rec.end else "-"
        length = fmt_duration(rec.active_s)
        if rec.pauses:
            length += f" of data ({fmt_duration(rec.span_s)} in all, {len(rec.pauses)} pause{'s' if len(rec.pauses) > 1 else ''})"
        rows = [("Time", span), ("Length", length),
                ("Samples", f"{rec.samples} · {rec.rate_hz:.1f} per second" + (f" · one every {rec.usual_interval_s:.2f} s" if rec.usual_interval_s else "")),
                ("Items", str(len(rec.items))), ("File", f"{row.path.name} · {fmt_size(row.path.stat().st_size) if row.path.exists() else 'missing'}")]
        src = info.get("source")
        if src == "phone":
            rows.append(("Came from", f"{info.get('phone', 'phone')} · copied {info.get('pulled_at', '').replace('T', ' ')}"))
        elif src == "car-check":
            rows.append(("Came from", f"Car-Check run {info.get('carcheck_run', '')}" + (f" · VIN {info['vin']}" if info.get("vin") else "")))
        elif src:
            rows.append(("Came from", info.get("original_path", "imported")))
        if info.get("vin"):
            how = {"vin-scan": " (from the Anyscan VIN scan in the same session)", "same-session": ""}.get(info.get("car_source", ""), "")
            rows.append(("VIN", info["vin"] + how))
        for k, v in rows:
            r = Adw.ActionRow(title=k, subtitle=GLib.markup_escape_text(v))
            r.add_css_class("property")
            r.set_subtitle_selectable(True)
            if k == "File":
                b = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Show in Files", action_name="win.show-file")
                b.add_css_class("flat")
                r.add_suffix(b)
            g.add(r)
        box.append(g)

        g = Adw.PreferencesGroup(title="Car and notes", description="Saved with the recording; used in exports and search.")
        car = Adw.EntryRow(title="Car", text=info.get("car", ""), show_apply_button=True)
        car.connect("apply", lambda e: self._set_info(row, car=e.get_text().strip() or None))
        cars = self.lib.known_cars()
        if cars:
            m = Gio.Menu()
            for c in cars:
                item = Gio.MenuItem.new(c, None)
                item.set_action_and_target_value("win.set-car", GLib.Variant.new_string(c))
                m.append_item(item)
            mb = Gtk.MenuButton(icon_name="pan-down-symbolic", menu_model=m, valign=Gtk.Align.CENTER, tooltip_text="Known cars")
            mb.add_css_class("flat")
            car.add_suffix(mb)
            if not self.lookup_action("set-car"):
                a = Gio.SimpleAction.new("set-car", GLib.VariantType.new("s"))
                a.connect("activate", lambda a, v: self.current and self._set_info(self.current, car=v.get_string()))
                self.add_action(a)
        notes = Adw.EntryRow(title="Notes", text=info.get("notes", ""), show_apply_button=True)
        notes.connect("apply", lambda e: self._set_info(row, notes=e.get_text().strip() or None))
        g.add(car)
        g.add(notes)
        box.append(g)

        hs = hints(rec)
        if hs:
            g = Adw.PreferencesGroup(title="Hints", description="Simple rules of thumb (fuel trims, O2 switching, charging voltage…). A reading aid, not a diagnosis.")
            for h in hs:
                icon, css, word = HINT_ICONS[h.level]
                r = Adw.ActionRow(title=GLib.markup_escape_text(f"{word}: {h.title}"), subtitle=GLib.markup_escape_text(h.detail))
                r.set_subtitle_lines(0)
                img = Gtk.Image.new_from_icon_name(icon)
                img.add_css_class(css)
                r.add_prefix(img)
                if h.items:
                    r.set_activatable(True)
                    r.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
                    r.connect("activated", lambda _r, items=h.items: self._chart_select(set(items), go=True))
                g.add(r)
            box.append(g)

        g = Adw.PreferencesGroup(title="Items", description="Click an item to see it on the chart.")
        for it in rec.items:
            st = it.stats()
            if st["n"]:
                d = min(max(st["decimals"], 0), 3)
                text = f"min {fmt_num(st['min'], d)} · avg {fmt_num(st['avg'], max(d, 1))} · max {fmt_num(st['max'], d)}" + (f" {it.unit}" if it.unit else "")
                if st["constant"]:
                    text = f"always {fmt_num(st['min'], d)}" + (f" {it.unit}" if it.unit else "")
                if st["n"] < rec.samples:
                    text += f" · {rec.samples - st['n']} missing"
            else:
                text = "text values: " + (", ".join(f"{t} ×{n}" for t, n in st["texts"]) or "none")
            r = Adw.ActionRow(title=GLib.markup_escape_text(it.name), subtitle=GLib.markup_escape_text(text), activatable=True)
            spark = Gtk.DrawingArea(content_width=120, content_height=30, valign=Gtk.Align.CENTER)
            spark.set_draw_func(lambda a, cr, w, h, idx=it.index: chart.sparkline(cr, w, h, rec, idx, Adw.StyleManager.get_default().get_dark()))
            r.add_suffix(spark)
            r.connect("activated", lambda _r, idx=it.index: self._chart_select({idx}, go=True))
            g.add(r)
        box.append(g)

        bp = by_phase(rec)
        if bp:
            kinds = [k for k in ("idle", "raised", "off") if k in bp]
            names = {"idle": "idle", "raised": "above idle", "off": "engine off"}
            g = Adw.PreferencesGroup(title="By engine phase",
                                     description="Averages while idling vs above idle (phases found from RPM). Fuel trims and O2 sensors often behave differently at idle.")
            for j, it in enumerate(rec.items):
                parts = []
                for k in kinds:
                    x = bp[k]["items"][j]
                    if x["n"]:
                        parts.append(f"{names[k]} {fmt_num(x['avg'], 2)}")
                    elif x.get("text_values"):
                        parts.append(f"{names[k]}: " + ", ".join(f"{t} ×{c}" for t, c in x["text_values"].items()))
                r = Adw.ActionRow(title=GLib.markup_escape_text(it.name), subtitle=GLib.markup_escape_text("   ·   ".join(parts) + (f"  ({it.unit})" if it.unit else "")))
                r.set_subtitle_lines(0)
                g.add(r)
            box.append(g)

        prev = self._previous_of(row)
        if prev:
            d = compare(self.lib, prev.path, row.path)
            g = Adw.PreferencesGroup(title="Compared with the previous recording of this car",
                                     description=f"{prev.rec.name}" + (f", {prev.rec.start:%d %b %Y %H:%M}" if prev.rec.start else "") + ": average then → now")
            shown = 0
            for r_ in d["items"]:
                if "avg_change" not in r_:
                    continue
                unit = f" {r_['unit']}" if r_["unit"] else ""
                pct = f" ({r_['avg_change_pct']:+.0f}%)" if "avg_change_pct" in r_ else ""
                r = Adw.ActionRow(title=GLib.markup_escape_text(r_["name"]),
                                  subtitle=GLib.markup_escape_text(f"{fmt_num(r_['a']['avg'], 2)} → {fmt_num(r_['b']['avg'], 2)}{unit}   change {r_['avg_change']:+.2f}{pct}"))
                g.add(r)
                shown += 1
            b = Gtk.Button(label="Open", valign=Gtk.Align.CENTER)
            b.add_css_class("flat")
            b.connect("clicked", lambda *_: self.refresh(select=prev.path.name))
            g.set_header_suffix(b)
            if shown:
                box.append(g)

        if rec.warnings:
            g = Adw.PreferencesGroup(title="About this file")
            for w in rec.warnings:
                r = Adw.ActionRow(title=GLib.markup_escape_text(w))
                r.set_title_lines(0)
                g.add(r)
            box.append(g)

    def _previous_of(self, row: RecRow):
        """The latest earlier recording of the same car (by car name), if any."""
        car = row.info.get("car")
        if not car or not row.rec.start:
            return None
        best = None
        i = 0
        while (r := self.listbox.get_row_at_index(i)) is not None:
            i += 1
            if r is row or r.info.get("car") != car or not r.rec.start or r.rec.start >= row.rec.start:
                continue
            if best is None or r.rec.start > best.rec.start:
                best = r
        return best

    def _set_info(self, row: RecRow, **fields):
        if "car" in fields:
            fields["car_source"] = "user" if fields["car"] else None
        self.lib.set_info(row.path.name, **fields)
        if fields.get("car"):
            self.lib.remember_car(row.path.name, fields["car"])
        self.refresh(select=row.path.name)
        self.toast("Saved")

    # -- chart -------------------------------------------------------------------------------
    def _chart_sel(self, row: RecRow) -> list[int]:
        sel = self.chart_items.get(row.path.name)
        return sorted(sel) if sel is not None else list(range(len(row.rec.items)))

    def _fill_chips(self, row: RecRow):
        while (c := self.chips.get_first_child()) is not None:
            self.chips.remove(c)
        sel = set(self._chart_sel(row))
        for it in row.rec.items:
            b = Gtk.ToggleButton(label=it.name if len(it.name) < 42 else it.name[:40] + "…", active=it.index in sel, tooltip_text=it.label)
            b.add_css_class("chip")
            b.set_halign(Gtk.Align.START)
            b.connect("toggled", self._chip_toggled, it.index)
            self.chips.append(b)

    def _chip_toggled(self, btn, idx):
        if not self.current:
            return
        sel = set(self._chart_sel(self.current))
        (sel.add if btn.get_active() else sel.discard)(idx)
        self.chart_items[self.current.path.name] = sel
        self.chart_area.set_content_height(chart.needed_height(max(1, len(sel))))
        self.chart_area.queue_draw()

    def _chart_select(self, items: set[int] | None, go: bool = False):
        if not self.current:
            return
        if items is None:
            self.chart_items.pop(self.current.path.name, None)
        else:
            self.chart_items[self.current.path.name] = set(items)
        self._fill_chips(self.current)
        self.chart_area.set_content_height(chart.needed_height(max(1, len(self._chart_sel(self.current)))))
        self.chart_area.queue_draw()
        if go:
            self.vstack.set_visible_child_name("chart")

    def _draw_chart(self, area, cr, w, h):
        if not self.current:
            return
        self.chart_layout = chart.draw(cr, w, h, self.current.rec, self._chart_sel(self.current),
                                       dark=Adw.StyleManager.get_default().get_dark(), hover_x=self.hover_x)

    def _chart_motion(self, ctl, x, y):
        self.hover_x = x
        self.chart_area.queue_draw()

    def _chart_leave(self, *_):
        self.hover_x = None
        self.chart_area.queue_draw()

    # -- data table ----------------------------------------------------------------------------
    def _fill_data(self, rec: Recording):
        model = Gtk.StringList.new([str(i) for i in range(rec.samples)])
        cv = Gtk.ColumnView(model=Gtk.NoSelection(model=model), show_row_separators=False, show_column_separators=True, reorderable=False)
        cv.add_css_class("data-table")
        el = rec.elapsed

        def col(title, getter, expand=False, xalign=1.0):
            fac = Gtk.SignalListItemFactory()

            def setup(f, li):
                lab = Gtk.Label(xalign=xalign)
                lab.add_css_class("numeric")
                li.set_child(lab)

            def bind(f, li):
                li.get_child().set_text(getter(int(li.get_item().get_string())))
            fac.connect("setup", setup)
            fac.connect("bind", bind)
            c = Gtk.ColumnViewColumn(title=title, factory=fac, resizable=True, expand=expand)
            cv.append_column(c)

        col("Time", lambda i: datetime.fromtimestamp(rec.times_ms[i] / 1000).strftime("%H:%M:%S.") + f"{rec.times_ms[i] % 1000:03d}", xalign=0)
        col("+s", lambda i: f"{el[i]:.2f}")
        for it in rec.items:
            col(it.label, lambda i, it=it: it.raw[i] or "–")
        self.data_sw.set_child(cv)

    # -- sync ----------------------------------------------------------------------------------
    def _first_sync(self):
        self.sync()
        GLib.timeout_add_seconds(max(3, int(load_settings().get("poll_s", 10))), self._tick)
        return False

    def _tick(self):
        if load_settings().get("auto_sync", True):
            self.sync()
        else:
            self._phone_status_only()
        return True

    def _phone_status_only(self):
        def work():
            devs = ph.devices()
            GLib.idle_add(self._set_phone_label, devs, None, "Automatic copy is off (Preferences)")
        threading.Thread(target=work, daemon=True).start()

    def sync(self, manual: bool = False):
        if self.syncing:
            return
        self.syncing = True
        self.sync_spin.set_visible(True)
        self.sync_btn.set_sensitive(False)
        settings = load_settings()

        def work():
            try:
                res = self.lib.sync(settings)
            except Exception as e:  # show it rather than lose the timer
                res = e
            GLib.idle_add(self._synced, res, manual)
        threading.Thread(target=work, daemon=True).start()

    def _synced(self, res, manual):
        self.syncing = False
        self.sync_spin.set_visible(False)
        self.sync_btn.set_sensitive(True)
        if isinstance(res, Exception):
            self.phone_label.set_text(f"Sync failed: {res}")
            return False
        self.last_sync = res
        self._set_phone_label(res.devices, res, None)
        if res.new:
            self.refresh(select=res.new[-1].name if len(res.new) == 1 else None)
            first = res.new[0]
            msg = f"New recording: {first.stem}" if len(res.new) == 1 else f"{len(res.new)} new recordings"
            if res.pushed:
                msg += " · copy in phone Download/AnyScan"
            t = Adw.Toast.new(msg)
            t.set_timeout(8)
            if len(res.new) == 1:
                t.set_button_label("Show")
                t.connect("button-clicked", lambda *_: self.refresh(select=first.name))
            self.toasts.add_toast(t)
        if res.new_reports:
            self.toast(f"{len(res.new_reports)} Anyscan report(s) copied: Menu › Anyscan reports")
        if res.labelled and not res.new:
            self.refresh()
        for e in res.errors:
            self.toast(e)
        if manual and not res.new and not res.errors:
            self.toast(self.phone_label.get_text())
        return False

    def _set_phone_label(self, devs, res, extra):
        ready = [d for d in devs if d.ready]
        if not ph.adb_path():
            text = "adb is not installed"
        elif not devs:
            text = "No phone: plug it in by USB with USB debugging on"
        elif not ready:
            text = f"{devs[0].label}: unlock the phone and allow USB debugging"
        elif res is not None and not res.on_phone:
            text = f"{ready[0].label}: Anyscan isn't installed on it"
        elif res is not None:
            n = sum(res.on_phone.values())
            names = ", ".join(d.label for d in ready if d.serial in res.on_phone)
            text = (f"{names} · no recordings saved in Anyscan yet" if n == 0 else
                    f"{names} · {n} recording{'s' if n != 1 else ''} on the phone, all copied")
        else:
            text = f"{ready[0].label} connected"
        if extra:
            text += f" · {extra}"
        self.phone_label.set_text(text)
        self.phone_label.set_tooltip_text(text)
        self.phone_icon.set_opacity(1.0 if ready else 0.45)
        return False

    def _ready_serial(self) -> str | None:
        devs = [d for d in ph.devices() if d.ready]
        if not devs:
            return None
        if self.last_sync and self.last_sync.on_phone:
            for d in devs:
                if d.serial in self.last_sync.on_phone:
                    return d.serial
        return devs[0].serial

    # -- action handlers -------------------------------------------------------------------------
    def toast(self, text: str, timeout: int = 4):
        t = Adw.Toast.new(GLib.markup_escape_text(text))
        t.set_timeout(timeout)
        self.toasts.add_toast(t)

    def _launch(self, path: Path):
        Gtk.FileLauncher.new(Gio.File.new_for_path(str(path))).launch(self, None, None)

    def _run_bg(self, work, done):
        """Run work() in a thread, then done(result or exception) on the main loop."""
        def wrap():
            try:
                r = work()
            except Exception as e:
                r = e
            GLib.idle_add(lambda: done(r) and False)
        threading.Thread(target=wrap, daemon=True).start()

    def on_copy_files(self, *_):
        rows = self.selected()
        self.get_clipboard().set_content(self._files_provider([r.path for r in rows]))
        self.toast(f"Copied {len(rows)} file{'s' if len(rows) > 1 else ''}: paste with Ctrl+V into Files, a chat or a mail")

    def on_copy_summary(self, *_):
        text = "\n\n".join(summary_text(r.rec, r.info.get("car", ""), r.info.get("notes", "")) for r in self.selected())
        self.get_clipboard().set_content(Gdk.ContentProvider.new_for_value(GObject.Value(str, text)))
        self.toast("Summary copied as text")

    def _export_tmp(self, rows, fmt) -> list[Path]:
        d = Path(tempfile.mkdtemp(prefix="share-", dir=self._cache_dir()))
        out = []
        for r in rows:
            out.append(export(r.rec, fmt, d / default_name(r.rec, fmt), r.info.get("car", ""), r.info.get("notes", "")))
        return out

    def _cache_dir(self) -> Path:
        CACHE.mkdir(parents=True, exist_ok=True)
        # keep the cache small: drop share folders older than a day
        for p in CACHE.glob("share-*"):
            try:
                if time.time() - p.stat().st_mtime > 86400:
                    shutil.rmtree(p)
            except OSError:
                pass
        return CACHE

    def on_to_phone(self, action, param):
        fmt = param.get_string()
        rows = self.selected()

        def work():
            serial = self._ready_serial()
            if not serial:
                raise ph.PhoneError("no phone connected")
            return [self.lib.copy_to_phone(serial, r.path, fmt) for r in rows]

        def done(res):
            if isinstance(res, Exception):
                self.toast(f"Not copied: {res}")
            else:
                self.toast(f"On the phone: Download/AnyScan/{res[0].rsplit('/', 1)[-1]}" + (f" (+{len(res) - 1} more)" if len(res) > 1 else ""), 6)
            return True
        self._run_bg(work, done)

    def on_share_phone(self, action, param):
        fmt = param.get_string()
        rows = self.selected()
        if len(rows) > 1:
            fmt = "zip"

        def work():
            serial = self._ready_serial()
            if not serial:
                raise ph.PhoneError("no phone connected")
            if fmt == "zip":
                d = Path(tempfile.mkdtemp(prefix="share-", dir=self._cache_dir()))
                p = write_zip([(r.rec, r.info.get("car", ""), r.info.get("notes", "")) for r in rows], d / f"AnyScan recordings {time.strftime('%Y-%m-%d %H-%M')}.zip")
                remote = ph.push_to_downloads(serial, str(p))
            elif fmt == "original":
                remote = ph.push_to_downloads(serial, str(rows[0].path))
            else:
                remote = ph.push_to_downloads(serial, str(self._export_tmp(rows[:1], fmt)[0]))
            ph.open_share_sheet(serial, remote)
            return ph.wake_hint(serial)

        def done(res):
            if isinstance(res, Exception):
                self.toast(f"Couldn't open the phone's share sheet: {res}", 6)
            elif res:
                self.toast("Share sheet is open on the phone: pick the app there", 6)
            else:
                self.toast("Share sheet opened on the phone: unlock it to pick the app", 6)
            return True
        self.toast("Sending to the phone…", 2)
        self._run_bg(work, done)

    def on_email(self, *_):
        rows = self.selected()
        if not shutil.which("xdg-email"):
            self.toast("xdg-email not found")
            return
        files = [r.path for r in rows]
        xl = self._export_tmp(rows, "pdf") + self._export_tmp(rows, "xlsx")
        subject = "AnyScan recording" + ("s" if len(rows) > 1 else "") + ": " + ", ".join((r.info.get("car") or "") + " " + r.rec.name for r in rows).strip()
        body = "\n\n".join(summary_text(r.rec, r.info.get("car", ""), r.info.get("notes", "")) for r in rows)
        args = ["xdg-email", "--utf8", "--subject", subject[:180], "--body", body]
        for f in files + xl:
            args += ["--attach", str(f)]
        subprocess.Popen(args, start_new_session=True)
        self.toast("Opening a new mail with the PDF report, CSV and Excel attached")

    def on_open_sheet(self, *_):
        rows = self.selected()
        for p in self._export_tmp(rows, "xlsx"):
            self._launch(p)

    def on_show_file(self, *_):
        rows = self.selected()
        if rows:
            Gtk.FileLauncher.new(Gio.File.new_for_path(str(rows[0].path))).open_containing_folder(self, None, None)

    def on_save(self, action, param):
        fmt = param.get_string()
        rows = self.selected()
        if not rows:
            return
        dialog = Gtk.FileDialog(modal=True)
        downloads = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
        if downloads:
            dialog.set_initial_folder(Gio.File.new_for_path(downloads))
        if fmt == "zip":
            name = rows[0].rec.name + ".zip" if len(rows) == 1 else f"AnyScan recordings {time.strftime('%Y-%m-%d %H-%M')}.zip"
            dialog.set_title("Save ZIP")
            dialog.set_initial_name(name)
            dialog.save(self, None, self._save_done, ("zip", rows))
        elif len(rows) == 1:
            dialog.set_title("Save " + FORMATS[fmt][0])
            dialog.set_initial_name(default_name(rows[0].rec, fmt))
            dialog.save(self, None, self._save_done, (fmt, rows))
        else:
            dialog.set_title(f"Folder for {len(rows)} files ({FORMATS[fmt][0]})")
            dialog.select_folder(self, None, self._save_folder_done, (fmt, rows))

    def _save_done(self, dialog, result, data):
        fmt, rows = data
        try:
            f = dialog.save_finish(result)
        except GLib.Error:
            return
        out = Path(f.get_path())

        def work():
            if fmt == "zip":
                return write_zip([(r.rec, r.info.get("car", ""), r.info.get("notes", "")) for r in rows], out)
            r = rows[0]
            items = self._chart_sel(r) if fmt == "png" else None
            return export(r.rec, fmt, out, r.info.get("car", ""), r.info.get("notes", ""), chart_items=items)
        self._run_bg(work, lambda res: self._saved([res]) or True)

    def _save_folder_done(self, dialog, result, data):
        fmt, rows = data
        try:
            f = dialog.select_folder_finish(result)
        except GLib.Error:
            return
        folder = Path(f.get_path())

        def work():
            return [export(r.rec, fmt, folder / default_name(r.rec, fmt), r.info.get("car", ""), r.info.get("notes", ""),
                           chart_items=self._chart_sel(r) if fmt == "png" else None) for r in rows]
        self._run_bg(work, lambda res: self._saved(res) or True)

    def _saved(self, res):
        if isinstance(res, Exception) or (res and isinstance(res[0], Exception)):
            self.toast(f"Not saved: {res if isinstance(res, Exception) else res[0]}")
            return
        t = Adw.Toast.new(f"Saved {res[0].name}" + (f" (+{len(res) - 1} more)" if len(res) > 1 else ""))
        t.set_button_label("Show")
        t.connect("button-clicked", lambda *_: Gtk.FileLauncher.new(Gio.File.new_for_path(str(res[0]))).open_containing_folder(self, None, None))
        self.toasts.add_toast(t)

    def on_remove(self, *_):
        rows = self.selected()
        if not rows:
            return
        names = [r.path.name for r in rows]
        for n in names:
            self.lib.remove(n)
        self.current = None
        self.refresh()
        t = Adw.Toast.new(f"Removed {names[0]}" + (f" and {len(names) - 1} more" if len(names) > 1 else "") + " (the phone copy is untouched)")
        t.set_button_label("Undo")
        t.set_timeout(10)
        t.connect("button-clicked", lambda *_: ([self.lib.restore(n) for n in names], self.refresh(select=names[0])))
        self.toasts.add_toast(t)

    def on_import(self, *_):
        dialog = Gtk.FileDialog(title="Import Anyscan CSV recordings", modal=True)
        flt = Gtk.FileFilter()
        flt.set_name("CSV recordings")
        flt.add_suffix("csv")
        store = Gio.ListStore.new(Gtk.FileFilter)
        store.append(flt)
        dialog.set_filters(store)

        def done(d, result):
            try:
                files = d.open_multiple_finish(result)
            except GLib.Error:
                return
            new = []
            for i in range(files.get_n_items()):
                p = self.lib.import_file(Path(files.get_item(i).get_path()))
                if p:
                    new.append(p)
            self.refresh(select=new[-1].name if new else None)
            self.toast(f"Imported {len(new)} recording{'s' if len(new) != 1 else ''}" + ("" if new else " (already in the library)"))
        dialog.open_multiple(self, None, done)

    def _on_drop(self, target, value, x, y):
        files = [Path(f.get_path()) for f in value.get_files() if f.get_path()]
        own = {str(p) for p in self.lib.files()}
        new = [p for p in (self.lib.import_file(f) for f in files if f.suffix.lower() == ".csv" and str(f) not in own) if p]
        if new:
            self.refresh(select=new[-1].name)
        self.toast(f"Imported {len(new)} recording{'s' if len(new) != 1 else ''}" if new else "Nothing new to import (CSV recordings only)")
        return True

    def on_import_carcheck(self, *_):
        new = self.lib.import_carcheck()
        self.refresh(select=new[0].name if new else None)
        self.toast(f"Imported {len(new)} recording{'s' if len(new) != 1 else ''} from Car-Check" if new else "Nothing new in the Car-Check runs")

    def on_prefs(self, *_):
        s = load_settings()
        dlg = Adw.PreferencesDialog(title="Preferences")
        page = Adw.PreferencesPage()
        dlg.add(page)

        def save(key, value):
            st = load_settings()
            st[key] = value
            save_settings(st)

        g = Adw.PreferencesGroup(title="Phone", description=f"Recordings are read from the Anyscan app folder ({ph.REC_DIR}, and the same folder of other XTOOL apps) over adb (USB debugging). Nothing on the phone is changed or deleted.")
        r = Adw.SwitchRow(title="Copy new recordings automatically", subtitle="Checks every few seconds while a phone is plugged in", active=s["auto_sync"])
        r.connect("notify::active", lambda w, _p: save("auto_sync", w.get_active()))
        g.add(r)
        r = Adw.SwitchRow(title="Also put them in the phone's Download/AnyScan folder", subtitle="So they can be shared straight from the phone (Files, WhatsApp, mail…)", active=s["copy_to_phone"])
        r.connect("notify::active", lambda w, _p: save("copy_to_phone", w.get_active()))
        g.add(r)
        fmts = ["original", "clean", "xlsx"]
        r = Adw.ComboRow(title="Format of that copy", model=Gtk.StringList.new([FORMATS[f][0] for f in fmts]))
        r.set_selected(fmts.index(s.get("phone_format", "original")) if s.get("phone_format") in fmts else 0)
        r.connect("notify::selected", lambda w, _p: save("phone_format", fmts[w.get_selected()]))
        g.add(r)
        r = Adw.SpinRow.new_with_range(3, 120, 1)
        r.set_title("Check every (seconds)")
        r.set_value(s.get("poll_s", 10))
        r.connect("notify::value", lambda w, _p: save("poll_s", int(w.get_value())))
        g.add(r)
        page.add(g)

        g = Adw.PreferencesGroup(title="When the app is closed")
        r = Adw.SwitchRow(title="Keep copying in the background", subtitle="A small user service; shows a notification for each new recording", active=_service_enabled())

        def svc(w, _p):
            cmd = ["systemctl", "--user", "enable" if w.get_active() else "disable", "--now", SERVICE]
            try:
                ok = subprocess.run(cmd, capture_output=True, timeout=15).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                ok = False
            if not ok:
                self.toast("The background service isn't installed: run install.sh")
        r.connect("notify::active", svc)
        g.add(r)
        r = Adw.SwitchRow(title="Notifications", active=s.get("notify", True))
        r.connect("notify::active", lambda w, _p: save("notify", w.get_active()))
        g.add(r)
        page.add(g)

        g = Adw.PreferencesGroup(title="New recordings")
        r = Adw.EntryRow(title="Car for new recordings (empty = none)", text=s.get("default_car", ""), show_apply_button=True)
        r.connect("apply", lambda w: save("default_car", w.get_text().strip()))
        g.add(r)
        page.add(g)

        g = Adw.PreferencesGroup(title="Library")
        r = Adw.ActionRow(title="Folder", subtitle=GLib.markup_escape_text(str(self.lib.root)))
        r.set_subtitle_selectable(True)
        b = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, action_name="win.open-library")
        b.add_css_class("flat")
        r.add_suffix(b)
        g.add(r)
        page.add(g)
        dlg.present(self)

    def on_reports(self, *_):
        rows = self.lib.reports()
        dlg = Adw.Dialog(title="Anyscan reports", content_width=620, content_height=560)
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        if not rows:
            sp = Adw.StatusPage(icon_name="x-office-document-symbolic", title="No reports yet",
                                description="Reports you save in Anyscan (as PDF) are copied here with the recordings.")
            tv.set_content(sp)
        else:
            g = Adw.PreferencesGroup(margin_top=12, margin_bottom=18, margin_start=18, margin_end=18,
                                     description="PDF reports the Anyscan app saved, copied from the phone.")
            for p, info in rows:
                when = (info.get("time") or "")[:16].replace("T", " ")
                r = Adw.ActionRow(title=GLib.markup_escape_text(info.get("car") or p.stem),
                                  subtitle=GLib.markup_escape_text(" · ".join(x for x in (when, info.get("vin", ""), fmt_size(p.stat().st_size)) if x)))
                for icon, tip, cb in (("document-open-symbolic", "Open", lambda _b, p=p: self._launch(p)),
                                      ("edit-copy-symbolic", "Copy file", lambda _b, p=p: (self.get_clipboard().set_content(self._files_provider([p])), self.toast("Report copied: paste it anywhere"))),
                                      ("folder-open-symbolic", "Show in Files", lambda _b, p=p: Gtk.FileLauncher.new(Gio.File.new_for_path(str(p))).open_containing_folder(self, None, None))):
                    b = Gtk.Button(icon_name=icon, valign=Gtk.Align.CENTER, tooltip_text=tip)
                    b.add_css_class("flat")
                    b.connect("clicked", cb)
                    r.add_suffix(b)
                g.add(r)
            sw = Gtk.ScrolledWindow(vexpand=True, child=g)
            tv.set_content(sw)
        dlg.set_child(tv)
        dlg.present(self)

    def on_about(self, *_):
        a = Adw.AboutDialog(application_name="AnyScan CSV", application_icon=APP_ID, version=__version__,
                            developer_name="LELL0", website=REPO_URL, issue_url=REPO_URL + "/issues",
                            comments="List, chart, export and share the live-data recordings the XTOOL Anyscan+ app saves.\n"
                                     "Not affiliated with XTOOL.",
                            license_type=Gtk.License.MIT_X11)
        a.present(self)

    def on_shortcuts(self, *_):
        rows = [("Copy new from phone", "Ctrl+R"), ("Search", "Ctrl+F"), ("Copy file(s)", "Ctrl+Shift+C"),
                ("Save readable CSV", "Ctrl+S"), ("Save ZIP", "Ctrl+Shift+S"), ("Email", "Ctrl+E"),
                ("Import CSV files", "Ctrl+O"), ("Remove from library", "Delete"), ("Preferences", "Ctrl+,"),
                ("Pick several", "Ctrl / Shift + click")]
        dlg = Adw.Dialog(title="Keyboard shortcuts", content_width=420)
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        g = Adw.PreferencesGroup(margin_top=12, margin_bottom=18, margin_start=18, margin_end=18)
        for t, k in rows:
            r = Adw.ActionRow(title=t)
            lab = Gtk.Label(label=k)
            lab.add_css_class("dim-label")
            r.add_suffix(lab)
            g.add(r)
        tv.set_content(g)
        dlg.set_child(tv)
        dlg.present(self)


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.lib = Library()
        self.win: Window | None = None
        GLib.set_application_name("AnyScan CSV")

    def do_startup(self):
        Adw.Application.do_startup(self)
        prov = Gtk.CssProvider()
        prov.load_from_data(CSS, len(CSS))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        icons = HERE.parent / "data" / "icons"
        if icons.is_dir():
            Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(icons))
        quit_ = Gio.SimpleAction.new("quit", None)
        quit_.connect("activate", lambda *_: self.quit())
        self.add_action(quit_)
        self.set_accels_for_action("app.quit", ["<Ctrl>q"])
        self.set_accels_for_action("window.close", ["<Ctrl>w"])

    def do_command_line(self, cl):
        args = cl.get_arguments()[1:]
        show = None
        if "--show" in args:
            i = args.index("--show")
            show = args[i + 1] if i + 1 < len(args) else None
        if not self.win:
            self.win = Window(self)
        self.win.present()
        if show:
            self.win.refresh(select=show)
        snap = os.environ.get("ANYSCAN_SNAPSHOT")
        if snap:
            GLib.timeout_add(2500, self._snapshot, snap)
        return 0

    def _snapshot(self, path):
        """Developer aid: save what the window looks like, then quit (ANYSCAN_SNAPSHOT=out.png)."""
        w = self.win
        tab = os.environ.get("ANYSCAN_TAB")
        if tab:
            w.vstack.set_visible_child_name(tab)
            if os.environ.get("ANYSCAN_HOVER"):
                w.hover_x = float(os.environ["ANYSCAN_HOVER"])
            GLib.timeout_add(600, self._snapshot2, path)
            return False
        return self._snapshot2(path)

    def _snapshot2(self, path):
        w = self.win
        paintable = Gtk.WidgetPaintable.new(w)
        snap = Gtk.Snapshot()
        paintable.snapshot(snap, w.get_width(), w.get_height())
        node = snap.to_node()
        if node:
            tex = w.get_native().get_renderer().render_texture(node, None)
            tex.save_to_png(path)
        self.quit()
        return False


def run(argv: list[str]) -> int:
    app = App()
    return app.run(["anyscan-csv", *argv])

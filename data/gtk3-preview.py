#!/usr/bin/python3
"""Ventana GTK 3 de muestra: se abre con el tema indicado para ver cómo se ve de verdad."""
import sys

theme = sys.argv[1] if len(sys.argv) > 1 else ""
title = sys.argv[2] if len(sys.argv) > 2 else "GTK 3"
name, _, variant = theme.partition(":")

import gi  # noqa: E402
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

settings = Gtk.Settings.get_default()
if name:
    settings.set_property("gtk-theme-name", name)
if variant.strip().lower() in ("dark", "light"):
    settings.set_property("gtk-application-prefer-dark-theme", variant.strip().lower() == "dark")

win = Gtk.Window()
win.set_default_size(420, 340)
hb = Gtk.HeaderBar(show_close_button=True, title=title, subtitle=theme)
win.set_titlebar(hb)
hb.pack_start(Gtk.Button.new_from_icon_name("open-menu-symbolic", Gtk.IconSize.BUTTON))

box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=14)
win.add(box)
entry = Gtk.SearchEntry()
box.pack_start(entry, False, False, 0)

store = Gtk.ListStore(str)
for t in ("Documents", "Downloads", "Pictures", "Music"):
    store.append([t])
tree = Gtk.TreeView(model=store, headers_visible=False)
tree.append_column(Gtk.TreeViewColumn("", Gtk.CellRendererText(), text=0))
tree.get_selection().select_path(Gtk.TreePath.new_from_string("1"))
frame = Gtk.ScrolledWindow(shadow_type=Gtk.ShadowType.IN, min_content_height=110)
frame.add(tree)
box.pack_start(frame, True, True, 0)

row = Gtk.Box(spacing=12)
row.pack_start(Gtk.CheckButton(label="Enabled", active=True), False, False, 0)
row.pack_start(Gtk.RadioButton(label="Option"), False, False, 0)
row.pack_end(Gtk.Switch(active=True, valign=Gtk.Align.CENTER), False, False, 0)
box.pack_start(row, False, False, 0)
box.pack_start(Gtk.ProgressBar(fraction=0.6), False, False, 0)
box.pack_start(Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1), False, False, 0)

btns = Gtk.Box(spacing=8, halign=Gtk.Align.END)
btns.pack_start(Gtk.Button(label="Cancel"), False, False, 0)
ok = Gtk.Button(label="Apply")
ok.get_style_context().add_class("suggested-action")
btns.pack_start(ok, False, False, 0)
box.pack_start(btns, False, False, 0)

win.connect("destroy", Gtk.main_quit)
win.show_all()
Gtk.main()

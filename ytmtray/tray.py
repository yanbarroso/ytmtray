"""Ícone na bandeja (StatusNotifierItem via trayer)."""

from __future__ import annotations

from trayer import TrayIcon


def start(
    *, on_toggle, on_quit, backend, icon_name="media-playback-start-symbolic"
) -> TrayIcon:
    tray = TrayIcon(app_id="dev.yan.ytmtray", title="YouTube Music", icon_name=icon_name)
    tray.set_left_click(on_toggle)
    tray.add_menu_item("Mostrar / ocultar", on_toggle)
    tray.add_menu_item("Tocar / pausar", backend.toggle)
    tray.add_menu_item("Próxima", backend.next)
    tray.add_menu_item("Anterior", backend.previous)
    tray.add_menu_separator()
    tray.add_menu_item("Sair", on_quit)
    tray.setup()
    return tray

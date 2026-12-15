"""Ajudantes compartilhados dos testes."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gi.repository import GLib


def _run_once(call):
    """Roda `call(done)` até done ou 2 s; devolve o valor passado a done."""
    loop = GLib.MainLoop()
    result = []

    def done(value):
        result.append(value)
        loop.quit()

    call(done)
    GLib.timeout_add_seconds(2, loop.quit)
    loop.run()
    return result[0] if result else None

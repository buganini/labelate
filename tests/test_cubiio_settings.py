import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest

from labelate import printing
from labelate import platform as desktop
from labelate.app import Labelate


def nodes(root):
    yield root
    for child in root.children:
        yield from nodes(child)


def test_cubiio_settings_show_power_speed_and_masked_password(monkeypatch):
    pytest.importorskip('pycubiio')
    from PySide6 import QtCore, QtWidgets
    from PUI.dom import recur_delete
    monkeypatch.setattr(desktop, 'PRINTING', True)
    app = Labelate()
    if QtWidgets.QApplication.instance():
        app.ui = QtWidgets.QApplication.instance()
    try:
        app.sync()
        flush = lambda: [app.ui.processEvents() for _ in range(3)]
        monkeypatch.setattr(app, 'scan_printers', lambda: None)
        app.set_brand('Cubiio')
        found = printing.Printer('Cubiio', 'ble://AA', 'bleak', 'cubiio_0535', 'cubiio')
        app.printers, app.printer_choice = [found], found.display
        app.configure_printer(False)
        flush()
        by_id = {n._id: n for n in nodes(app) if getattr(n, '_id', None)}
        for key in ('printer-power', 'printer-speed', 'printer-password'):
            assert key in by_id
        assert by_id['printer-password'].ui.echoMode() == QtWidgets.QLineEdit.EchoMode.Password
        assert by_id['printer-power'].ui.text() == '75' and by_id['printer-speed'].ui.text() == '100'
        assert 'stock' not in app.settings_draft or 'printer-stock' not in by_id
        app.set_print_setting('password', '123456')
        app.set_print_setting('power', '60')
        app.apply_print_settings()
        config = app.printer_configs[app.config_key()]
        assert (config['password'], config['power'], config['speed']) == ('123456', '60', '100')
    finally:
        qtapp = QtWidgets.QApplication.instance()
        recur_delete(app, app, True)
        if qtapp:
            qtapp.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)

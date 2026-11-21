"""Exercise real converters offline and mock only device I/O."""
import copy
from types import SimpleNamespace

import pytest
from labelate import printing as p
from labelate.model import new_template, new_object, dumps, loads


def fixture(brand='TSC'):
    printer = p.Printer(brand, 'device-id', {'TSC': 'pyusb', 'Brother': 'pyusb', 'Niim': 'bleak', 'Cubiio': 'bleak'}[brand], 'Test')
    config = p.settings(brand)
    config['model'] = {'TSC': 'TTP-342', 'Brother': 'QL-800', 'Niim': 'M2_H', 'Cubiio': 'cubiio'}[brand]
    if brand == 'Cubiio':
        config['password'] = '123456'
    template = new_template()
    template['canvas'].update(width_mm=62 if brand == 'Brother' else 40, height_mm=30)
    return printer, config, template


@pytest.mark.parametrize('brand', ['Brother', 'Niim', 'TSC', 'Cubiio'])
def test_real_conversion_without_device(brand):
    pytest.importorskip(p.PACKAGES[brand])
    printer, config, template = fixture(brand)
    assert config['model'] in p.models(brand)
    original = copy.deepcopy(template)
    job = p.prepare(printer, config, dumps(template), {})
    assert template == original
    if brand == 'TSC':
        assert b'BITMAP 0,0,60,360,' in job  # 40 x 30 mm at exactly 12 dots/mm
    elif brand == 'Niim':
        assert (job.pages[0].width, job.pages[0].height) == (472, 354)
    elif brand == 'Cubiio':
        assert (job.pages[0].width, job.pages[0].height) == (400, 300)  # 10 px/mm
        assert (job.power, job.speed) == (75, 100)
    else:
        assert isinstance(job, bytes) and len(job) > 100


def test_data_roundtrip_and_validation():
    template = new_template()
    template['data_rows'] = [{'name': 'Coffee'}, {'name': 'Tea'}]
    assert loads(dumps(template))['data_rows'] == template['data_rows']
    template['data_rows'][0]['name'] = 123
    with pytest.raises(ValueError, match='Data rows'):
        dumps(template)


@pytest.mark.parametrize('value', ['0', '-1', '1.5', 'nan', '', '２'])
def test_invalid_copies(value):
    with pytest.raises(ValueError, match='positive integer'):
        p.positive_integer(value)


def test_batch_preflights_all_rows_and_stops_on_error(monkeypatch):
    printer, config, template = fixture()
    calls = []
    def prepare(*args):
        row = args[-1]
        calls.append(('prepare', row['name']))
        if row['name'] == 'bad':
            raise ValueError('bad row')
        return row['name']
    monkeypatch.setattr(p, 'prepare', prepare)
    def send(printer, config, job, progress=None):
        calls.append(('send', job))
        if job == 'second':
            raise OSError('disconnected')
        return {'outcome': 'sent'}
    monkeypatch.setattr(p, 'send', send)
    with pytest.raises(ValueError, match='bad row'):
        p.print_labels(printer, config, dumps(template), [{'name':'first'}, {'name':'bad'}], 1)
    assert not any(c[0] == 'send' for c in calls)
    calls.clear()
    with pytest.raises(RuntimeError, match='Stopped after 2/4'):
        p.print_labels(printer, config, dumps(template), [{'name':'first'}, {'name':'second'}], 2)
    assert calls[:2] == [('prepare','first'), ('prepare','second')]
    assert [c for c in calls if c[0] == 'send'] == [('send','first'), ('send','first'), ('send','second')]


def test_cups_preserves_queue_and_reports_submission(monkeypatch):
    printer, config, template = fixture()
    printer = p.Printer('TSC', 'cups://test', 'cups', 'Test')
    sent = []
    helper = SimpleNamespace(send=lambda *a, **kw: sent.append(kw) or {'outcome':'queued'})
    monkeypatch.setattr(p, 'module', lambda *args: helper)
    monkeypatch.setattr(p, 'prepare', lambda *args: b'job')
    result = p.print_labels(printer, config, dumps(template), [{}], 2)
    assert len(sent) == 2
    assert all(row['recreate_queue'] is False for row in sent)
    assert 'physical printing not confirmed' in result


def test_discovery_preserves_backend_and_warnings(monkeypatch):
    helper = SimpleNamespace(discover=lambda: [
        {'identifier':'device', 'description':'Adapter', 'backend':'serial'},
        {'identifier':'device', 'description':'Adapter', 'backend':'serial'},
        {'kind':'warning', 'message':'USB unavailable'},
    ])
    monkeypatch.setattr(p, 'module', lambda *args: helper)
    devices, warnings = p.discover('TSC')
    assert len(devices) == 1 and devices[0].backend == 'serial'
    assert warnings == ['USB unavailable']


def test_brother_rejects_marks_in_margin():
    pytest.importorskip('brother_ql')
    printer, config, template = fixture('Brother')
    obj = new_object('rect')
    obj.update(x_mm=0, y_mm=0, width_mm=62, height_mm=30)
    template['objects'] = [obj]
    with pytest.raises(ValueError, match='unprintable margins'):
        p.prepare(printer, config, dumps(template), {})


def test_module_error_distinguishes_missing_from_broken(monkeypatch):
    import importlib
    from labelate import printing

    def missing(name):
        raise ModuleNotFoundError(f"No module named '{name.split('.')[0]}'", name=name.split('.')[0])
    monkeypatch.setattr(importlib, 'import_module', missing)
    with pytest.raises(RuntimeError, match=r"pip install -e '\.\[niim\]'"):
        printing.module('Niim', 'models')

    def broken(name):
        raise ImportError('attempted relative import with no known parent package')
    monkeypatch.setattr(importlib, 'import_module', broken)
    with pytest.raises(RuntimeError, match='restart Labelate') as info:
        printing.module('Niim', 'models')
    assert 'pip install' not in str(info.value)

    def dependency(name):
        raise ModuleNotFoundError("No module named 'bleak'", name='bleak')
    monkeypatch.setattr(importlib, 'import_module', dependency)
    with pytest.raises(RuntimeError, match="pyniim is installed but failed to import: No module named 'bleak'"):
        printing.module('Niim', 'models')


def test_discovered_niim_model_prefills_and_skips_settings():
    pytest.importorskip('pyniim')
    found = p.Printer('Niim', 'AA:BB', 'bleak', 'M2_H-1234', 'M2_H')
    config = p.settings('Niim', found)
    assert config['model'] == 'M2_H'
    assert not p.needs_settings('Niim', config)
    # Unknown or missing models still ask, and Brother/TSC always ask the first time.
    assert p.settings('Niim', p.Printer('Niim', 'AA:BB', 'bleak', 'X', 'NOPE'))['model'] == ''
    assert p.needs_settings('Niim', p.settings('Niim'))
    assert p.needs_settings('TSC', {'model': 'TTP-342'})
    assert p.needs_settings('Brother', {'model': 'QL-800'})


def test_app_prints_niim_without_modal(monkeypatch):
    pytest.importorskip('pyniim')
    from labelate.app import Labelate
    from labelate import platform as desktop
    app = Labelate()
    app.notify = lambda: None
    app.brand = 'Niim'
    found = p.Printer('Niim', 'AA:BB', 'bleak', 'M2_H-1234', 'M2_H')
    app.printers, app.printer_choice = [found], found.display
    started = []
    monkeypatch.setattr(desktop, 'PRINTING', True)
    monkeypatch.setattr(app, 'run_task', lambda message, work, complete: started.append(message))
    app.request_print()
    assert not app.settings_open
    assert started == ['Preparing print…']
    assert app.printer_configs[app.config_key()]['model'] == 'M2_H'
    # The model can still be changed afterwards, starting from the remembered value.
    app.configure_printer(False)
    assert app.settings_open and app.settings_draft['model'] == 'M2_H'


def test_app_still_asks_when_model_unknown(monkeypatch):
    pytest.importorskip('pyniim')
    from labelate.app import Labelate
    from labelate import platform as desktop
    app = Labelate()
    app.notify = lambda: None
    app.brand = 'Niim'
    found = p.Printer('Niim', 'AA:BB', 'bleak', 'Mystery')
    app.printers, app.printer_choice = [found], found.display
    monkeypatch.setattr(desktop, 'PRINTING', True)
    monkeypatch.setattr(app, 'run_task', lambda *a: pytest.fail('printed without a model'))
    app.request_print()
    assert app.settings_open and app.pending_print and app.settings_draft['model'] == ''


@pytest.mark.parametrize('brand', ['Brother', 'Niim', 'TSC', 'Cubiio'])
@pytest.mark.parametrize('dither', [False, True])
def test_dither_setting_is_passed_to_every_driver(monkeypatch, brand, dither):
    pytest.importorskip(p.PACKAGES[brand])
    printer, config, template = fixture(brand)
    config['dither'] = dither
    calls = []
    real_module = p.module
    def module(b, suffix):
        mod = real_module(b, suffix)
        if suffix != 'conversion':
            return mod
        return SimpleNamespace(convert=lambda *a, **kw: calls.append(kw) or mod.convert(*a, **kw))
    monkeypatch.setattr(p, 'module', module)
    p.prepare(printer, config, dumps(template), {})
    assert calls[0]['dither'] is dither


def test_settings_default_to_dither():
    assert p.settings('TSC')['dither'] is True


def test_prepare_usb_loads_the_bundled_libusb(monkeypatch, tmp_path):
    # Windows has no system libusb, so pyusb raised "No backend available" for Brother/TSC.
    import sys
    import types
    from labelate import printing
    library = tmp_path / 'libusb-1.0.dll'
    library.write_bytes(b'')
    calls = []
    libusb1 = types.SimpleNamespace(get_backend=lambda find_library=None: calls.append(find_library('usb-1.0')))
    usb = types.ModuleType('usb')
    backend = types.ModuleType('usb.backend')
    backend.libusb1 = libusb1
    usb.backend = backend
    monkeypatch.setitem(sys.modules, 'usb', usb)
    monkeypatch.setitem(sys.modules, 'usb.backend', backend)
    monkeypatch.setitem(sys.modules, 'usb.backend.libusb1', libusb1)
    monkeypatch.setitem(sys.modules, 'libusb_package', types.SimpleNamespace(get_library_path=lambda: None))
    # Frozen builds: libusb-package's hook puts the library at the bundle root.
    monkeypatch.setattr(sys, '_MEIPASS', str(tmp_path), raising=False)
    assert printing.bundled_libusb() == str(library)
    printing.prepare_usb()
    assert calls == [str(library)]
    # Only USB drivers trigger it.
    monkeypatch.setattr(printing, 'prepare_usb', lambda: calls.append('again'))
    monkeypatch.setattr(printing.importlib, 'import_module', lambda name: types.SimpleNamespace())
    printing.module('Niim', 'models')
    printing.module('TSC', 'models')
    assert calls == [str(library), 'again']


def test_cubiio_power_speed_and_password(monkeypatch):
    pytest.importorskip('pycubiio')
    printer, config, template = fixture('Cubiio')
    config.update(power='60', speed='40', dither=False)
    job = p.prepare(printer, config, dumps(template), {})
    assert (job.power, job.speed) == (60, 40)
    sent = []
    helper = SimpleNamespace(send=lambda *a, **kw: sent.append(kw) or {'outcome': 'printed'})
    monkeypatch.setattr(p, 'module', lambda brand, suffix: helper)
    messages = []
    p.send(printer, config, job, messages.append)
    assert sent[0]['password'] == '123456' and sent[0]['printer_identifier'] == 'device-id'
    # Upload callbacks arrive per BLE chunk; report each whole percent once.
    for done in (0, 1, 2, 50, 100):
        sent[0]['progress']('upload', done, 100 * 100)
    assert messages == ['Upload 0%', 'Upload 1%']


@pytest.mark.parametrize('key, value, message', [
    ('power', '101', 'Power must be between 0 and 100'),
    ('speed', 'fast', 'Speed must be between 0 and 100'),
    ('password', '', 'unlock code'),
])
def test_cubiio_rejects_bad_settings(key, value, message):
    pytest.importorskip('pycubiio')
    printer, config, template = fixture('Cubiio')
    config[key] = value
    with pytest.raises(ValueError, match=message):
        p.prepare(printer, config, dumps(template), {})


def test_cubiio_rejects_labels_beyond_work_area():
    pytest.importorskip('pycubiio')
    printer, config, template = fixture('Cubiio')
    template['canvas']['width_mm'] = 120
    with pytest.raises(ValueError, match='at most 100 x 100 mm'):
        p.prepare(printer, config, dumps(template), {})


def test_cubiio_always_asks_for_settings():
    assert p.needs_settings('Cubiio', {'model': 'cubiio'})


def test_app_sets_cubiio_resolution(monkeypatch):
    from labelate.app import Labelate
    from labelate import platform as desktop
    monkeypatch.setattr(desktop, 'PRINTING', True)
    app = Labelate()
    app.notify = lambda: None
    monkeypatch.setattr(app, 'scan_printers', lambda: None)
    app.template['canvas']['dpi'] = 300
    app.set_brand('Cubiio')
    assert app.brand == 'Cubiio' and app.template['canvas']['dpi'] == p.CUBIIO_DPI == 254


def test_cubiio_progress_reaches_the_message_bar(monkeypatch):
    pytest.importorskip('pycubiio')
    printer, config, template = fixture('Cubiio')
    def send(*args, **kwargs):
        kwargs['progress']('upload', 37, 100)
        kwargs['progress']('engrave', 80, 100)
        return {'outcome': 'printed'}
    real_module = p.module
    monkeypatch.setattr(p, 'module', lambda brand, suffix: SimpleNamespace(send=send)
                        if suffix == 'backends.helpers' else real_module(brand, suffix))
    messages = []
    assert p.print_labels(printer, config, dumps(template), [{}], 1, messages.append) == 'Printed 1 label(s).'
    assert messages[-2:] == ['Printing 1/1… Upload 37%', 'Printing 1/1… Engrave 80%']

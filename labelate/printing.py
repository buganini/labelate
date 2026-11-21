"""Optional native printer adapters. No GUI imports, files, or automatic retries."""
from dataclasses import dataclass
import importlib
import math
from pathlib import Path
import sys

from .model import loads, dumps
from .renderer import render

PACKAGES = {'Brother': 'brother_ql', 'Niim': 'pyniim', 'TSC': 'pytsc', 'Cubiio': 'pycubiio'}
BRANDS = tuple(PACKAGES)
CUBIIO_DPI = 254  # 10 px/mm, pycubiio's only model


def driver_versions():
    """Installed driver versions as (package, version), omitting missing drivers."""
    from importlib.metadata import PackageNotFoundError, version
    found = []
    for package in PACKAGES.values():
        try:
            found.append((package, version(package)))
        except PackageNotFoundError:
            pass
    return found


def check_drivers():
    """Import every driver module Labelate uses; return (ok, report lines). For packaged builds."""
    ok, lines = True, []
    versions = dict(driver_versions())
    for brand, package in PACKAGES.items():
        try:
            for suffix in ('backends.helpers', 'models', 'raster', 'conversion'):
                module(brand, suffix)
            models(brand)
        except Exception as exc:
            ok = False
            lines.append(f'{brand}: FAILED {exc}')
        else:
            lines.append(f'{brand}: ok ({package} {versions.get(package, "version unknown")})')
    try:
        prepare_usb()
        import usb.backend.libusb1
        backend = usb.backend.libusb1.get_backend()
    except ImportError:
        backend = None
    if backend is None:
        ok = False
        lines.append('USB: FAILED no libusb backend (Brother/TSC USB would report "No backend available")')
    else:
        lines.append(f'USB: ok ({backend.lib._name})')
    return ok, lines


USB_BRANDS = ('Brother', 'TSC')
LIBUSB_NAMES = ('libusb-1.0.dll', 'libusb-1.0.dylib', 'libusb-1.0.so')


def bundled_libusb():
    """Path of the libusb shipped by libusb-package or bundled into a PyInstaller build."""
    try:
        import libusb_package
        path = libusb_package.get_library_path()
    except ImportError:
        path = None
    if path:
        return str(path)
    # libusb-package's PyInstaller hook places the library at the bundle root.
    base = getattr(sys, '_MEIPASS', None)
    return next((str(Path(base) / name) for name in LIBUSB_NAMES if base and (Path(base) / name).is_file()), None)


def prepare_usb():
    """Load libusb for pyusb before brother_ql/pytsc call usb.core.find().

    Without a system libusb (always the case on Windows) pyusb raises
    "No backend available". pyusb caches the first loaded libusb1 backend, so later
    usb.core.find() calls without a backend argument reuse this one.
    """
    path = bundled_libusb()
    if not path:
        return
    try:
        import usb.backend.libusb1
    except ImportError:
        return
    usb.backend.libusb1.get_backend(find_library=lambda candidate: path)


def module(brand, suffix):
    package = PACKAGES[brand]
    if brand in USB_BRANDS:
        prepare_usb()
    try:
        return importlib.import_module(package + '.' + suffix)
    except ModuleNotFoundError as exc:
        if exc.name != package:
            raise RuntimeError(f'{package} is installed but failed to import: {exc}') from exc
        raise RuntimeError(f"Install from the Labelate checkout: python -m pip install -e '.[{brand.lower()}]'") from exc
    except ImportError as exc:
        # Installed but broken, e.g. upgraded while Labelate was running: restarting usually helps.
        raise RuntimeError(f'{package} failed to import ({exc}); restart Labelate after installing or upgrading it') from exc


@dataclass(frozen=True)
class Printer:
    brand: str
    identifier: str
    backend: str
    name: str
    model: str = ''  # model identifier reported by discovery, when the driver knows it

    @property
    def display(self):
        return f'{self.name} · {self.identifier} [{self.backend}]'


def discover(brand):
    helpers = module(brand, 'backends.helpers')
    records = helpers.discover('pyusb') if brand == 'Brother' else helpers.discover()
    devices, warnings, seen = [], [], set()
    for record in records:
        if record.get('kind') == 'warning':
            warnings.append(record['message'])
            continue
        identifier = record['identifier']
        backend = record.get('backend', 'pyusb' if brand == 'Brother' else 'bleak')
        if (backend, identifier) in seen:
            continue
        seen.add((backend, identifier))
        name = record.get('name') or record.get('description') or record.get('model') or brand
        devices.append(Printer(brand, identifier, backend, str(name), str(record.get('model') or '')))
    return devices, warnings


def models(brand):
    manager = module(brand, 'models').ModelsManager()
    if brand == 'Brother':
        return list(manager.iter_identifiers())
    if brand == 'Niim':
        return [name for name in manager.iter_identifiers()
                if manager.get_model_by_identifier(name).support != 'catalog-only']
    if brand == 'Cubiio':
        return list(manager.iter_identifiers())
    return [model.identifier for model in manager.get_models()]


def stocks():
    return list(module('Brother', 'labels').LabelsManager().iter_identifiers())


def settings(brand, printer=None):
    """Default settings, with the model prefilled when discovery reported a known one."""
    model = printer.model if printer is not None and printer.model in models(brand) else ''
    return {'model': model, 'stock': '62', 'media': 'gap', 'gap': '2', 'baudrate': '9600', 'dither': True,
            'power': '75', 'speed': '100', 'password': ''}


def needs_settings(brand, config):
    """Whether the user must confirm settings before the first print.

    Niim only needs a model; Brother stock and TSC media cannot be detected from the device,
    and the Cubiio needs its unlock code.
    """
    return brand != 'Niim' or not config.get('model')


def positive_integer(value, name='Copies'):
    text = str(value)
    if not text.isascii() or not text.isdigit() or int(text) < 1:
        raise ValueError(f'{name} must be a positive integer')
    return int(text)


def percent(value, name):
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = math.nan
    if not math.isfinite(number) or not 0 <= number <= 100:
        raise ValueError(f'{name} must be between 0 and 100 %')
    return number


def cubiio_password(config):
    password = str(config.get('password', ''))
    if not password:
        raise ValueError('Enter the Cubiio unlock code in Printer settings')
    return password


def cubiio_progress(progress):
    """Report pycubiio upload/engrave progress as whole percents; uploads call back per BLE chunk."""
    last = None
    def report(stage, done, total):
        nonlocal last
        step = (stage, done * 100 // total if total else 0)
        if step != last:
            last = step
            progress(f'{stage.capitalize()} {step[1]}%')
    return report


def prepare(printer, config, template_bytes, values):
    """Render at device resolution, then build one label job without device I/O."""
    brand = printer.brand
    template = loads(template_bytes)
    canvas = template['canvas']
    model = module(brand, 'models').ModelsManager().get_model_by_identifier(config['model'])
    canvas['dpi'] = (300 if brand == 'Brother' else model.dpi if brand in ('Niim', 'Cubiio')
                     else model.dots_per_mm * 25.4)
    image = render(dumps(template), values)
    label = f"{canvas['width_mm']:g}x{canvas['height_mm']:g}"
    conversion = module(brand, 'conversion').convert
    raster_module = module(brand, 'raster')
    if brand == 'Brother':
        label = config['stock']
        spec = module(brand, 'labels').LabelsManager().get_label_by_identifier(label)
        # Render the physical label at 300 DPI; crop only white unprintable margins.
        # Never scale barcodes or silently discard marks outside the printable area.
        nominal = spec.tape_size
        if not math.isclose(canvas['width_mm'], nominal[0], abs_tol=.1):
            raise ValueError(f'Brother stock {label} requires label width {nominal[0]} mm')
        if nominal[1] and not math.isclose(canvas['height_mm'], nominal[1], abs_tol=.1):
            raise ValueError(f'Brother stock {label} requires label height {nominal[1]} mm')
        target = (spec.dots_printable[0], spec.dots_printable[1] or image.height)
        if image.width < target[0] or image.height < target[1]:
            raise ValueError('Label is smaller than the Brother printable area')
        x, y = (image.width-target[0])//2, (image.height-target[1])//2
        box = (x, y, x+target[0], y+target[1])
        mask = image.convert('L').point(lambda p: 255-p)
        mask.paste(0, box)
        if mask.getbbox():
            raise ValueError('Objects extend into Brother unprintable margins; move them inward')
        image = image.crop(box)
        # brother_ql only dithers single-colour stock; red/black stock is always thresholded.
        return conversion(raster_module.BrotherQLRaster(config['model']), [image], label, rotate=0, red=bool(spec.color),
                          dither=bool(config.get('dither', True)))
    if brand == 'Niim':
        return conversion(raster_module.NiimbotRaster(config['model']), [image], label, rotate=0,
                          dither=bool(config.get('dither', True)))
    if brand == 'Cubiio':
        cubiio_password(config)
        if max(canvas['width_mm'], canvas['height_mm']) > model.max_mm + 1e-9:
            raise ValueError(f'Cubiio engraves at most {model.max_mm:g} x {model.max_mm:g} mm')
        # Without dithering the Cubiio engraves the greyscale image as is.
        return conversion(raster_module.CubiioRaster(config['model']), [image], label, rotate=0,
                          dither=bool(config.get('dither', True)),
                          power=percent(config.get('power', 75), 'Power'),
                          speed=percent(config.get('speed', 100), 'Speed'))
    gap = float(config['gap'])
    if not math.isfinite(gap) or gap < 0:
        raise ValueError('Gap must be a non-negative number in mm')
    return conversion(raster_module.TSPLRaster(config['model']), [image], label,
                      rotate=0, gap=gap, media=config['media'], dither=bool(config.get('dither', True)))


def send(printer, config, job, progress=None):
    options = {}
    if printer.brand == 'Cubiio':
        options['password'] = cubiio_password(config)
        if progress:
            options['progress'] = cubiio_progress(progress)
    if printer.brand == 'TSC':
        if printer.backend == 'cups':
            options['recreate_queue'] = False
        elif printer.backend == 'serial':
            options['baudrate'] = positive_integer(config['baudrate'], 'Baud rate')
    return module(printer.brand, 'backends.helpers').send(
        job, printer_identifier=printer.identifier, backend_identifier=printer.backend,
        blocking=True, **options)


def print_labels(printer, config, template_bytes, rows, copies, progress=lambda message: None):
    copies = positive_integer(copies)
    if not rows:
        raise ValueError('No data rows to print')
    # Preflight every row before sending the first label; retain only one raster at a time.
    for index, row in enumerate(rows):
        progress(f'Checking label {index+1}/{len(rows)}…')
        prepare(printer, config, template_bytes, row)
    completed, outcomes = 0, set()
    total = len(rows) * copies
    for row in rows:
        job = prepare(printer, config, template_bytes, row)
        for _ in range(copies):
            label_message = f'Printing {completed+1}/{total}…'
            progress(label_message)
            try:
                result = send(printer, config, job, lambda detail: progress(f'{label_message} {detail}'))
                outcome = result.get('outcome', 'unknown')
                if outcome not in ('printed', 'queued', 'sent'):
                    raise RuntimeError(f'Printer outcome: {outcome}')
            except Exception as exc:
                raise RuntimeError(f'Stopped after {completed}/{total} submissions; current label may have printed. {exc}') from exc
            completed += 1
            outcomes.add(outcome)
    if outcomes == {'printed'}:
        return f'Printed {completed} label(s).'
    return f'Submitted {completed} label(s) ({", ".join(sorted(outcomes))}); physical printing not confirmed.'

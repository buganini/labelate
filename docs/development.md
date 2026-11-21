# Development

Technical details for contributors and developers working on Labelate.

## Python rendering API

The renderer is usable outside the browser and does not depend on a GUI:

```python
from pathlib import Path
from labelate import render

lbl_bytes = Path('examples/product.lbl').read_bytes()
image = render(lbl_bytes, {'name': 'Coffee', 'sku': 'ABC123'})
image.save('label.png', dpi=image.info['dpi'])
```

`render(lbl_bytes, variables)` returns `PIL.Image.Image`: mode `L` (8-bit greyscale)
or `RGB` for color. Greyscale preserves intermediate tones without thresholding.
Older templates using `mono` are loaded as `greyscale`. Values override
saved defaults and are converted to strings. Missing variables, invalid assets,
and unrenderable codes raise `ValueError`. Image bytes are decoded directly.
Relative font paths in this API resolve against the working directory; the editor
resolves them against the template directory. The standalone renderer accepts
explicit font paths and the bundled references described below.

## Template format

Version 2 uses MessagePack with binary values and the `.lbl` extension. Old JSON
and ZIP templates are not supported. Geometry is stored in millimetres regardless
of `canvas.unit`; font size is in points. Object types are `text`, `image`, `qr`,
`code128`, and `rect`. Images store original bytes in `data` and the filename basename in `image_name`. Font paths remain in `font`. Text options are
`font_style` and `font_weight`; rectangle options are `stroke_mm` and `radius_mm`.
Every object has an integer `z` (±1,000,000); objects are drawn and hit-tested in
ascending `z`, with ties kept in list order. Templates without `z` load as `z = 0`,
so their existing stacking is unchanged.
Use `labelate.model.loads(lbl_bytes)` and `dumps(template)` to decode and encode.
See [examples/product.lbl](../examples/product.lbl) for a complete template.

## Reactive object model

The editor stores objects in a PUI State list, with a State dictionary per object.
Content, font, style, and weight controls use native State bindings. Numeric input
State converts the selected display unit to canonical millimetres and synchronizes
back after dragging or model edits. State change callbacks validate edits, restore
invalid values, reconcile variables, and refresh the preview. PUI owns the
in-progress text buffer and commits content on blur; input marks the document dirty.
Persistence, rendering, and printing receive ordinary dictionaries through a
snapshot; UI State and callbacks are never serialized into the `.lbl` file.

## Local browser build

Python 3.12 and Node.js 22 are recommended. The builder converts the single
`import PUI.PySide6 as UI` in `labelate.app` to `import PUI.pyodide as UI` inside
the generated archive and replaces `labelate.platform` with `web/platform.py`.
The checked-in desktop source is never changed by the build.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
npm ci
mkdir -p .build
git clone https://github.com/buganini/PUI.git .build/PUI
git -C .build/PUI checkout 7723c057276e80e511d43ce8d567a14c311f46bf
python scripts/build_pyodide.py
npm run build
python3 -m http.server 8868 --directory dist/pyodide
```

Open [http://localhost:8868](http://localhost:8868). Do not open `index.html` with
`file://`. Deploy `dist/pyodide/` to any HTTPS static host, including a URL subpath.

The Python builder pins the QPUIQ 1.11 source commit and packages only shared/Pyodide
modules, Labelate, qrcode 8.2, python-barcode 0.16.1, and msgpack 1.1.2
(using its pure Python implementation in the browser). The JavaScript builder
adapts the pinned PUI cookbook bootstrap to start Labelate, loading Pyodide
314.0.7 and its Pillow package. Source changes are checked against the pinned
bootstrap, and worker/archive hashes reject mismatched cached assets. PySide6,
the Web server backend, and cookbook application code are not shipped.

## Tests

```sh
python -m pytest -q
npx playwright install chromium
npm run test:browser
```

To use an existing Chrome installation locally, set `CHROME_PATH` to its executable.
Python tests cover rendering, model validation, desktop font selection/saving,
printer adapters, batch preflight/failure behavior, and background UI dispatch,
browser-backend bindings/lifecycle,
relative font paths and binary image round trips. Playwright exercises the actual Pyodide app,
tabs, data-cell commits, content edits, extensionless image imports, .lbl round
trips, and PNG downloads. Install `.[dev,printers]` to run all offline printer
conversion tests; without printer extras those tests are skipped. Automated tests
never send real print jobs; physical output still requires hardware verification.

## Desktop package

```bash
python -m pip install -e '.[printers]' pyinstaller
python scripts/build_package.py            # macOS asks for a codesign identity
python scripts/build_package.py --codesign-identity "" --no-dmg   # ad-hoc signed, no dmg
dist/Labelate.app/Contents/MacOS/Labelate --check-printers         # Windows: dist\Labelate\Labelate.exe
```

The script bundles the fonts, `LICENSE`, `THIRD_PARTY_LICENSES.txt` and every installed
printer driver (`--collect-all`, because `printing.module()` imports them by name), plus
bleak's platform backends. On macOS it sets the bundle identifier
`io.github.buganini.labelate`, the release version and `NSBluetoothAlwaysUsageDescription`
(macOS terminates apps that use Bluetooth without it), then re-signs ad hoc or with the
given Developer ID. `--check-printers` imports every driver module, reports which libusb
pyusb loaded, and exits non-zero on failure.

### USB and libusb

brother_ql and pytsc talk USB through pyusb, which needs a libusb shared library.
Windows has none, so pyusb reported "No backend available". The `brother`, `tsc` and
`printers` extras therefore install `libusb-package` (Apache-2.0, bundling libusb
1.0.30 under LGPL-2.1); `printing.prepare_usb()` loads that library into pyusb before
either driver runs, and its PyInstaller hook copies it to the bundle root, where
`bundled_libusb()` also looks. On Windows libusb can only open a printer bound to the
WinUSB driver (for example via Zadig); a printer bound to the Windows printer driver
stays invisible to the USB backend.

## CI and GitHub Pages

[Build and deploy Labelate](../.github/workflows/pages.yml) runs tests and builds on
pull requests, pushes to main, and manual dispatch. Each successful build uploads
a `labelate-pyodide` artifact. Main and manual runs also deploy to GitHub Pages;
pull requests never deploy. Repository Settings → Pages → Source must be
**GitHub Actions**. Deployment uses the `github-pages` environment and minimal
`pages: write` / `id-token: write` permissions in the deploy job only.

## Printer adapters

Printer libraries are optional and pinned to Git commits:

```sh
python -m pip install -e '.[printers]'   # All printer families
# Or select one:
python -m pip install -e '.[brother]'
python -m pip install -e '.[niim]'
python -m pip install -e '.[tsc]'
python -m pip install -e '.[cubiio]'
```

- [brother_ql](https://github.com/pklaus/brother_ql): Brother QL USB discovery and
  printing. Network discovery is not implemented upstream and is not offered here.
- [pyniim](https://github.com/buganini/pyniim): BLE discovery; the supported model
  is currently M2_H. Discovery may include unrelated BLE advertisements; the library
  verifies the service and model on connection.
- [pytsc](https://github.com/buganini/pytsc): serial, CUPS, and optional direct USB
  discovery. Direct USB currently targets the PL2305 adapter, not arbitrary USB
  printers. Adapter discovery does not identify the attached printer model.
- [pycubiio](https://github.com/buganini/pycubiio): the 1st-gen Cubiio laser engraver
  over BLE. Labels render at 254 DPI (10 px/mm, up to 100 × 100 mm); power, speed and
  the unlock code come from Printer settings and are passed to `send()`, which uploads
  each page as a BMP and reports upload/engrave progress to the message bar.

USB requires system libusb (for example, `brew install libusb` on macOS), and BLE
requires Bluetooth permissions. Missing libraries or device access errors appear
in the message bar without preventing editing.

Pillow images pass directly to each converter and jobs are sent from memory;
Labelate creates no temporary image or instruction files. CUPS can spool files
internally. Existing CUPS queues are preserved (`recreate_queue=False`). Failures
stop the batch, report completed submissions and uncertain current-label progress,
and never automatically resend. A queued/sent result does not claim physical
printing; only a printer-confirmed result is shown as printed.

## Font handling

Labelate bundles two fonts in both the desktop package and the browser archive:

| Family | Template `font` value | Source |
| --- | --- | --- |
| Noto Sans CJK TC Regular 2.004 (default) | `""` | [noto-cjk Sans2.004](https://github.com/notofonts/noto-cjk/tree/Sans2.004) |
| Noto Sans Mono Regular | `"bundled:Noto Sans Mono"` | [notofonts.github.io @ 15f23a0](https://github.com/notofonts/notofonts.github.io/tree/15f23a0fd72c87285f50e890af8cf64d82d588a3/fonts/NotoSansMono/hinted/ttf) |

Both are under the [SIL Open Font License 1.1](https://openfontlicense.org/).
The font picker lists the bundled families first. Desktop then lists installed
families (resolved to a Pillow-readable file; collection fonts also store a
zero-based `font_index`), and manual font-file selection remains available. The
web version offers only the bundled fonts and resets other font paths to the
default when a template is opened.

Font binaries are **not checked into this repository**. `python scripts/fetch_fonts.py`
downloads them into ignored `labelate/fonts/` and verifies their SHA-256 hashes;
`scripts/build_package.py` and `scripts/build_pyodide.py` run it automatically.
The CJK font adds about 16 MB before compression. Without the downloaded files a
bundled reference falls back to an installed copy of that family, then to the
platform/Pillow default.

PUI is pinned to commit `7723c057276e80e511d43ce8d567a14c311f46bf` for the QPUIQ 1.11 release.

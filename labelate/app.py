"""Declarative QPUIQ editor, including its canvas and input controls."""
import math
import copy
from pathlib import Path

import PUI.PySide6 as UI
from PUI.state import Unstate
from PIL import Image, ImageDraw, ImageColor

from .model import (new_template, new_object, variable_names, reconcile_variables,
                    dumps, display_length, millimetres, UNIT_MM, Z_LIMIT, draw_order)
from .renderer import render, object_image, pixels, composite_object
from .template_io import open_document
from .data_import import read_data
from .geometry import view_size, object_corners, object_point, contains_point, resize_corner, rotate_vector
from . import platform
from .version import __version__


from .printing import BRANDS as PRINTER_BRANDS, CUBIIO_DPI

OBJECT_TYPES = ['Text', 'Image', 'QR', 'Code128', 'Rect']


class Labelate(UI.Application):
    def __init__(self):
        super().__init__(icon=str(Path(__file__).resolve().parent / "icon.svg"))
        self.template, self.path = new_template(), None
        self.selected, self.modified = None, False
        self.state = UI.State()
        self.state.revision = 0
        self.state.selected_data_row = None
        self.state.objects = UI.State([])
        self.template['objects'] = self.state.objects
        self.template['data_rows'] = UI.State([])
        self.object_inputs = {}
        self.accepted_objects = {}
        self.state.active_tab = 'Label'
        self.brand = 'File'
        self.printers = []
        self.printer_choice = 'PNG'
        self.state.copies = '1'
        self.busy = False
        self.print_message = ''
        self.printer_configs = {}
        self.settings_open = False
        self.settings_draft = {}
        self.model_choices = []
        self.stock_choices = []
        self.pending_print = False
        self.drag = None
        self.viewport = (0, 0, 1)
        self.preview = None
        self.status = ''
        self.error = ''  # shown in red after the New/Open/Save toolbar
        self.project_dir = None
        self.inputs = UI.State({})
        self.input_callbacks = {}
        self.binding_scope = "label"
        self.refresh_preview()

    def snapshot(self):
        """Detach reactive objects at the persistence/render/worker boundary."""
        return {**self.template, 'objects': Unstate(self.state.objects),
                'data_rows': Unstate(self.template['data_rows'])}

    def install_template(self, template):
        with self.state:
            self.state.selected_data_row = None
            self.object_inputs.clear()
            self.accepted_objects.clear()
            self.template = dict(template)
            objects = [self.make_object_state(obj) for obj in template['objects']]
            self.state.objects.clear()
            self.state.objects.extend(objects)
            self.template = {**template, 'objects': self.state.objects,
                             'data_rows': UI.State([self.make_data_row(row) for row in template.get('data_rows', [])])}

    def make_object_state(self, data):
        # Supply defaults for fields omitted by older templates before binding them.
        values = {**new_object(data['type']), **data}
        for key in self.NUMBER_FIELDS:
            values[key] = int(values[key]) if key == 'z' else float(values[key])
        obj = UI.State(values)
        oid = obj['id']
        self.accepted_objects[oid] = Unstate(obj)
        inputs = self.object_inputs[oid] = UI.State({
            key: self.object_number_text(obj, key) for key in self.NUMBER_FIELDS})
        inputs['font_family'] = platform.font_family(obj)
        for key in self.NUMBER_FIELDS:
            inputs(key).change(lambda value, k=key: self.commit_object_number(obj, k, value))
        for key in obj.keys():
            obj(key).change(lambda value, item=obj: self.object_state_changed(item))
        return obj

    NUMBER_FIELDS = ('x_mm', 'y_mm', 'width_mm', 'height_mm', 'stroke_mm', 'radius_mm', 'font_size', 'rotation_deg', 'z')

    def object_number_text(self, obj, key):
        value = obj[key]
        if key.endswith('_mm'):
            value = display_length(value, self.template['canvas']['unit'])
        return f'{value:.3f}'.rstrip('0').rstrip('.')

    def sync_object_inputs(self, obj):
        with self.state:
            for key in self.NUMBER_FIELDS:
                self.object_inputs[obj['id']][key] = self.object_number_text(obj, key)

    def commit_object_number(self, obj, key, text):
        if self.object_by_id(obj['id']) is not obj:
            return
        inputs = self.object_inputs[obj['id']]
        # Ignore old notifications and formatted values synchronized from the model.
        if inputs[key] != text or text == self.object_number_text(obj, key):
            return
        try:
            value = float(text)
            if key == 'z':
                if not value.is_integer() or not -Z_LIMIT <= value <= Z_LIMIT:
                    raise ValueError(f'z must be an integer between {-Z_LIMIT} and {Z_LIMIT}')
                value = int(value)
            minimum = -Z_LIMIT if key == 'z' else 0 if key in ('x_mm', 'y_mm', 'radius_mm', 'rotation_deg') else 1 if key == 'font_size' else .001
            maximum = Z_LIMIT if key == 'z' else 360 if key == 'rotation_deg' else 1000 if key == 'font_size' else 10000
            if not math.isfinite(value) or not minimum <= value <= maximum:
                raise ValueError(f'{key} must be between {minimum} and {maximum}')
            if key.endswith('_mm'):
                value = millimetres(value, self.template['canvas']['unit'])
            obj[key] = value
        except ValueError as exc:
            self.error = str(exc)
            self.sync_object_inputs(obj)
            self.notify()

    def object_state_changed(self, obj):
        oid = obj['id']
        if self.object_by_id(oid) is not obj:
            return
        previous = self.accepted_objects[oid]
        current = Unstate(obj)
        if current == previous:
            return
        try:
            dumps(self.snapshot())
        except ValueError as exc:
            with self.state:
                for key, value in previous.items():
                    obj[key] = value
                self.sync_object_inputs(obj)
                self.error = str(exc)
                self.notify()
            return
        self.accepted_objects[oid] = current
        if current.get('font') != previous.get('font') or current.get('font_index') != previous.get('font_index'):
            self.object_inputs[oid]['font_family'] = platform.font_family(obj)
        self.changed()

    def update(self, prev=None):
        self.prepare_inputs()
        super().update(prev)
        platform.attach(self)

    def prepare_inputs(self):
        """Synchronize converted form values before entering the UI builder."""
        canvas = self.template['canvas']
        unit = canvas['unit']
        values = {
            'label:unit': unit,
            'label:rotation': str(canvas.get('rotation', 0)),
            'label:mode': canvas['mode'].title(),
            'brand': self.brand,
            'printer': self.printer_choice,
            'print-settings': self.settings_open,
            'printer-settings:printer-model': self.settings_draft.get('model', ''),
            'printer-settings:printer-stock': self.settings_draft.get('stock', '62'),
            'printer-settings:printer-media': self.settings_draft.get('media', 'gap'),
            'printer-gap': self.settings_draft.get('gap', '2'),
            'printer-baud': self.settings_draft.get('baudrate', '9600'),
            'printer-dither': bool(self.settings_draft.get('dither', True)),
            'printer-power': str(self.settings_draft.get('power', '75')),
            'printer-speed': str(self.settings_draft.get('speed', '100')),
            'printer-password': str(self.settings_draft.get('password', '')),
        }
        for key in ('width_mm', 'height_mm', 'dpi'):
            value = canvas[key] if key == 'dpi' else display_length(canvas[key], unit)
            values['label:' + key] = f'{value:.3f}'.rstrip('0').rstrip('.')
        values.update(('variable:' + key, str(value)) for key, value in self.template['variables'].items())
        self.input_values = values
        with self.inputs:
            for key, value in values.items():
                if key not in self.inputs:
                    self.inputs[key] = value
                    self.inputs(key).change(lambda value, k=key: self.commit_input(k, value))
                else:
                    self.inputs[key] = value

    def input_state(self, key, setter):
        self.input_callbacks[key] = setter
        return self.inputs(key)

    def commit_input(self, key, value):
        # Model-to-form synchronization does not run user edit actions.
        if self.inputs[key] != value or self.input_values[key] == value:
            return
        self.input_callbacks[key](value)

    def notify(self):
        self.state.revision += 1
        platform.modified(self.modified)

    def current(self):
        return self.object_by_id(self.selected)

    def object_by_id(self, key):
        return next((obj for obj in self.template['objects'] if obj['id'] == key), None)

    def button(self, text, action, key=None, disabled=False):
        return UI.Button(text, disabled=disabled).id(key or text).click(lambda event: action())

    def select(self, label, choices, value, setter, key):
        UI.Label(label)
        with UI.ComboBox(text_model=self.input_state(self.binding_scope + ':' + key, setter)).id(key):
            for choice in choices:
                UI.ComboBoxItem(choice)

    def number(self, label, value, setter, key, minimum=0, maximum=10000):
        UI.Label(label)
        def commit(text):
            try:
                number = float(text)
                if not math.isfinite(number) or not minimum <= number <= maximum:
                    raise ValueError(f'{label} must be between {minimum} and {maximum}')
                setter(number)
            except ValueError as exc:
                self.error = str(exc)
                self.notify()
        return UI.TextField(self.input_state(self.binding_scope + ':' + key, commit)).id(key).layout(minWidth=48)

    def window_title(self):
        import PUI
        parts = [f'PUI {PUI.__version__} {UI.__name__.rsplit(".", 1)[-1]}']
        if platform.PRINTING:
            from .printing import driver_versions
            parts += [f'{package} {version}' for package, version in driver_versions()]
        return f'Labelate v{__version__} — Label Template Editor ({", ".join(parts)})'

    def content(self):
        _ = self.state.revision
        with UI.Window(title=self.window_title(), size=(1280, 800), maximize=True).id('window'):
            with UI.VBox().layout(padding=10):
                with UI.Tabs(model=self.state('active_tab')).id('tabs').layout(weight=1):
                    with UI.Tab('Label').id('Label'):
                        with UI.VBox():
                            with UI.HBox().id('toolbar'):
                                self.button('New', self.new)
                                self.button('Open .lbl', self.open)
                                self.button('Save .lbl', self.save)
                                if platform.DESKTOP_DOWNLOAD:
                                    self.button('Desktop version', lambda: UI.OpenURL(platform.DESKTOP_DOWNLOAD), 'desktop-version')
                                if self.error:
                                    UI.Label(self.error).id('error').style(color=0xdc2626)
                                UI.Spacer()
                            with UI.Splitter().id('workspace'):
                                UI.Canvas(self.paint).id('canvas').layout(width=720, minWidth=240, minHeight=300).mousedown(self.pointer_down).mousemove(self.pointer_move).mouseup(self.pointer_up)
                                with UI.Scroll().id('sidebar').layout(width=520, minWidth=460):
                                    with UI.VBox().layout(padding=10):
                                        self.label_panel()
                                        UI.Divider()
                                        self.objects_panel()
                                        UI.Divider()
                                        self.variables_panel()
                                        UI.Spacer()
                    with UI.Tab('Data').id('Data'):
                        self.data_panel()
                self.print_panel()
                if platform.PRINTING:
                    self.print_settings_panel()

    def data_panel(self):
        names = variable_names(self.template)
        rows = self.template.get('data_rows', [])
        with UI.HBox():
            self.button('Import XLSX/CSV', self.import_data)
            self.button('Add row', self.add_data_row)
            self.button('Dedup', self.dedup_data_rows)
            self.button('Remove selected row', self.remove_data_row,
                        disabled=not any(id(row) == self.state.selected_data_row for row in rows))
            UI.Label(f'{len(rows)} row(s) · one label per row')
            UI.Spacer()
        if not names:
            UI.Label('Add {variables} in the Label tab to create data columns.')
        with UI.Table(columnHeader=names, rowHeader=[str(i + 1) for i in range(len(rows))]).id('data-table').layout(weight=1):
            for i, row in enumerate(rows):
                with UI.TableNode().id(f'data-row-{id(row)}'):
                    for name in names:
                        UI.TableNode(row(name)).id(name).click(self.select_data_row, id(row))

    def import_data(self):
        path = UI.OpenFile(title='Import data', types={'Tables': ['xlsx', 'csv']})
        if not path:
            return
        try:
            rows = read_data(path, variable_names(self.template))
            dumps({**self.snapshot(), 'data_rows': rows})
            prepared = [self.make_data_row(row) for row in rows]
            with self.state:
                target = self.template['data_rows']
                target.clear()
                target.extend(prepared)
                self.state.selected_data_row = None
                self.modified = True
                self.print_message = f'Imported {len(rows)} row(s) from {Path(path).name}.'
                self.notify()
        except Exception as exc:
            self.print_message = f'Import failed: {exc}'
            self.notify()

    def add_data_row(self):
        if (len(self.template.get('data_rows', [])) + 1) * max(1, len(variable_names(self.template))) > 10000:
            self.print_message = 'Data table exceeds 10,000 cells'
            self.notify()
            return
        self.template['data_rows'].append(self.make_data_row(dict(self.template['variables'])))
        self.modified = True
        self.notify()

    def select_data_row(self, event, row_id):
        self.state.selected_data_row = row_id

    def dedup_data_rows(self):
        rows = self.template['data_rows']
        names = variable_names(self.template)
        seen = set()
        duplicates = []
        for i, row in enumerate(rows):
            key = tuple(str(row.get(n, '')) for n in names)
            if key in seen:
                duplicates.append(i)
            else:
                seen.add(key)
        if not duplicates:
            return
        with self.state:
            for i in reversed(duplicates):
                rows.pop(i)
            self.state.selected_data_row = None
            self.modified = True
        self.notify()

    def remove_data_row(self):
        rows = self.template['data_rows']
        index = next((i for i, row in enumerate(rows)
                      if id(row) == self.state.selected_data_row), None)
        if index is None:
            return
        with self.state:
            rows.pop(index)
            self.state.selected_data_row = None
            self.modified = True
        self.notify()

    def make_data_row(self, values):
        row = UI.State({name: str(values.get(name, self.template['variables'].get(name, '')))
                        for name in variable_names(self.template)})
        for name in row.keys():
            row(name).change(lambda value: self.data_changed())
        return row

    def data_changed(self):
        self.modified = True
        platform.modified(True)

    def print_panel(self):
        with UI.HBox().id('message-bar'):
            UI.Label(self.print_message or self.status).id('status').layout(weight=1)
            UI.Spacer()
            UI.Label("Output")
            with UI.ComboBox(text_model=self.input_state('brand', self.set_brand),
                             disabled=self.busy).id('printer-brand'):
                for brand in self.output_brands():
                    UI.ComboBoxItem(brand)
            with UI.ComboBox(text_model=self.input_state('printer', self.set_printer),
                             disabled=self.busy or not self.brand).id('printer-device'):
                UI.ComboBoxItem('PNG' if self.brand == 'File' else 'Scan for printers…')
                for printer in self.printers:
                    UI.ComboBoxItem(printer.display)
                if self.selected_printer():
                    UI.ComboBoxItem('Printer settings…')
            disabled = self.busy or (self.brand != 'File' and not self.selected_printer())
            if self.state.active_tab == 'Label':
                UI.Label('Copies')
                binding = self.state('copies')
                UI.TextField(binding, edit_model=binding).id('copies').layout(width=60)
                self.button('Print Single Label', self.request_print, disabled=disabled)
            else:
                self.button('Print All', self.request_print, disabled=disabled or not self.template.get('data_rows'))

    @staticmethod
    def output_brands():
        return ('File', *PRINTER_BRANDS) if platform.PRINTING else ('File',)

    def selected_printer(self):
        return next((p for p in self.printers if p.display == self.printer_choice), None)

    def set_brand(self, value):
        if self.busy or value not in self.output_brands():
            return
        self.brand = value
        if value == 'Cubiio' and self.template['canvas']['dpi'] != CUBIIO_DPI:
            self.set_canvas('dpi', CUBIIO_DPI)  # the Cubiio engraves at 10 px/mm
        self.printers = []
        self.printer_choice = 'PNG' if value == 'File' else 'Scan for printers…'
        self.print_message = ''
        if value == 'File':
            self.notify()
        else:
            self.scan_printers()

    def set_printer(self, value):
        if self.busy:
            return
        if value == 'Scan for printers…':
            self.scan_printers()
        elif value == 'Printer settings…':
            self.configure_printer(False)
        else:
            self.printer_choice = value
            self.notify()

    def run_task(self, message, work, complete):
        self.busy = True
        self.print_message = message
        self.notify()
        def done(result, error):
            self.busy = False
            if error:
                self.print_message = str(error)
            else:
                complete(result)
            self.notify()
        platform.run_background(self, work, done)

    def scan_printers(self):
        if self.busy or self.brand == 'File' or not self.brand or not platform.PRINTING:
            return
        from . import printing
        brand = self.brand
        def complete(result):
            self.printers, warnings = result
            self.printer_choice = self.printers[0].display if self.printers else 'Scan for printers…'
            self.print_message = f'Found {len(self.printers)} {brand} device(s).'
            if warnings:
                self.print_message += ' ' + ' | '.join(warnings)
        self.run_task('Scanning printers…', lambda progress: printing.discover(brand), complete)

    def config_key(self):
        printer = self.selected_printer()
        return (printer.brand, printer.backend, printer.identifier)

    def configure_printer(self, pending):
        from . import printing
        if not self.selected_printer():
            return
        try:
            self.model_choices = printing.models(self.brand)
            self.stock_choices = printing.stocks() if self.brand == 'Brother' else []
            self.settings_draft = dict(self.printer_configs.get(
                self.config_key(), printing.settings(self.brand, self.selected_printer())))
            self.pending_print = pending
            self.settings_open = True
        except Exception as exc:
            self.print_message = str(exc)
        self.notify()

    def print_settings_panel(self):
        with UI.Modal(self.input_state('print-settings', self.close_settings),
                      offValue=False, title='Printer settings', size=(520, 340)).id('print-settings'):
            with UI.VBox().layout(padding=12):
                self.binding_scope = 'printer-settings'
                with UI.HBox():
                    self.select('Model', ['', *self.model_choices], self.settings_draft.get('model', ''),
                                lambda value: self.set_print_setting('model', value), 'printer-model')
                if self.brand == 'Brother':
                    with UI.HBox():
                        self.select('Stock', self.stock_choices, self.settings_draft.get('stock', '62'),
                                    lambda value: self.set_print_setting('stock', value), 'printer-stock')
                    UI.Label('Label dimensions must match stock. Keep objects inside printable margins.')
                # The driver dithers the whole label: good for photos and grey text,
                # but it also roughens the anti-aliased edges of rotated barcodes.
                UI.Checkbox('Dither (photos and grey text)',
                            self.input_state('printer-dither', lambda value: self.set_print_setting('dither', bool(value))))
                if self.brand == 'TSC':
                    with UI.HBox():
                        self.select('Media', ['gap', 'continuous', 'black-mark'], self.settings_draft.get('media', 'gap'),
                                    lambda value: self.set_print_setting('media', value), 'printer-media')
                    with UI.HBox():
                        UI.Label('Gap / mark (mm)')
                        UI.TextField(self.input_state('printer-gap', lambda value: self.set_print_setting('gap', value)))
                    if self.selected_printer() and self.selected_printer().backend == 'serial':
                        with UI.HBox():
                            UI.Label('Baud rate')
                            UI.TextField(self.input_state('printer-baud', lambda value: self.set_print_setting('baudrate', value)))
                if self.brand == 'Cubiio':
                    with UI.HBox():
                        UI.Label('Power (%)')
                        UI.TextField(self.input_state('printer-power', lambda value: self.set_print_setting('power', value))).id('printer-power')
                        UI.Label('Speed (%)')
                        UI.TextField(self.input_state('printer-speed', lambda value: self.set_print_setting('speed', value))).id('printer-speed')
                    with UI.HBox():
                        UI.Label('Password')
                        UI.MaskedField(self.input_state('printer-password', lambda value: self.set_print_setting('password', value))).id('printer-password')
                    UI.Label('Lower speed engraves deeper. Wear laser safety glasses and stay with the machine.')
                UI.Spacer()
                with UI.HBox():
                    self.button('Cancel', lambda: self.close_settings(False), key='cancel-printer-settings')
                    self.button('Save and Print' if self.pending_print else 'Apply', self.apply_print_settings,
                                key='apply-printer-settings', disabled=not self.settings_draft.get('model'))

    def set_print_setting(self, key, value):
        self.settings_draft[key] = value
        self.notify()

    def close_settings(self, value):
        self.settings_open = bool(value)
        if not value:
            self.pending_print = False
        self.notify()

    def apply_print_settings(self):
        self.printer_configs[self.config_key()] = dict(self.settings_draft)
        pending = self.pending_print
        self.close_settings(False)
        if pending:
            self.request_print()

    def request_print(self):
        if not self.busy and self.brand == 'File':
            self.export()
            return
        if self.busy or not platform.PRINTING or not self.selected_printer():
            return
        from . import printing
        try:
            copies = printing.positive_integer(self.state.copies) if self.state.active_tab == 'Label' else 1
            rows = Unstate(self.template.get('data_rows', [])) if self.state.active_tab == 'Data' else [{}]
            if not rows:
                raise ValueError('No data rows to print')
            config = self.printer_configs.get(self.config_key())
            if not config:
                defaults = printing.settings(self.brand, self.selected_printer())
                if printing.needs_settings(self.brand, defaults):
                    self.configure_printer(True)
                    return
                # Everything is known from discovery: remember it and print without asking.
                config = self.printer_configs[self.config_key()] = defaults
            template_bytes = dumps(self.snapshot())
            printer = self.selected_printer()
            config = dict(config)
        except ValueError as exc:
            self.print_message = str(exc)
            self.notify()
            return
        def complete(result):
            self.print_message = result
        self.run_task('Preparing print…',
                      lambda progress: printing.print_labels(printer, config, template_bytes, rows, copies, progress),
                      complete)

    def label_panel(self):
        self.binding_scope = 'label'
        canvas = self.template['canvas']
        unit = canvas['unit']
        UI.Label('Label').style(fontWeight=700)
        with UI.HBox().id('dimensions-row'):
            self.number('Width', display_length(canvas['width_mm'], unit),
                        lambda v: self.set_canvas('width_mm', millimetres(v, unit)), 'width_mm', .001).layout(width=60, minWidth=60)
            self.number('Height', display_length(canvas['height_mm'], unit),
                        lambda v: self.set_canvas('height_mm', millimetres(v, unit)), 'height_mm', .001).layout(width=60, minWidth=60)
            self.select('Unit', list(UNIT_MM), unit, self.set_unit, 'unit')
            self.select('Rotation', ['0', '90', '180', '270'], str(canvas.get('rotation', 0)),
                        self.set_rotation, 'rotation')
        with UI.HBox().id('output-row'):
            self.number('DPI', canvas['dpi'], lambda v: self.set_canvas('dpi', round(v)), 'dpi', 36, 2400).layout(width=60, minWidth=60)
            self.select('Mode', ['Greyscale', 'Color'], canvas['mode'].title(), lambda v: self.set_canvas('mode', v.lower()), 'mode')

    def objects_panel(self):
        UI.Label('Objects').style(fontWeight=700)
        with UI.HBox().id('object-toolbar'):
            for name in OBJECT_TYPES:
                self.button(name, lambda k=name.lower(): self.add(k))
            UI.Spacer()
            if self.current():
                self.button('To Front', self.to_front)
                self.button('To Back', self.to_back)
                self.button('Delete', self.delete)
        obj = self.current()
        if obj:
            with UI.VBox().id('properties-' + obj['id']):
                self.object_properties(obj)

    def object_properties(self, obj):
        unit, oid = self.template['canvas']['unit'], obj['id']
        self.binding_scope = oid
        with UI.HBox():
            UI.Label('X')
            UI.TextField(self.object_inputs[oid]('x_mm')).id('x_mm').layout(width=75, minWidth=48)
            UI.Label('Y')
            UI.TextField(self.object_inputs[oid]('y_mm')).id('y_mm').layout(width=75, minWidth=48)
            UI.Label('W')
            UI.TextField(self.object_inputs[oid]('width_mm')).id('width_mm').layout(width=75, minWidth=48)
            UI.Label('H')
            UI.TextField(self.object_inputs[oid]('height_mm')).id('height_mm').layout(width=75, minWidth=48)
            UI.Label('R')
            UI.TextField(self.object_inputs[oid]('rotation_deg')).id('rotation_deg').layout(width=60, minWidth=48)
            UI.Label('Z')
            UI.TextField(self.object_inputs[oid]('z')).id('z').layout(width=50, minWidth=40)
        if obj['type'] == 'image':
            with UI.HBox():
                UI.Label('Image')
                UI.Label(obj.get('image_name', '')).id('image-name')
                self.button('Choose image…', self.browse_image)
        elif obj['type'] != 'rect':
            UI.Label('Content')
            UI.TextEdit(obj('content')).input(self.content_edited).id('content-' + oid).layout(height=90)
        if obj['type'] == 'rect':
            with UI.HBox():
                UI.Label(f'Line width ({unit})')
                UI.TextField(self.object_inputs[oid]('stroke_mm')).id('stroke_mm').layout(minWidth=48)
                UI.Label(f'Corner R ({unit})')
                UI.TextField(self.object_inputs[oid]('radius_mm')).id('radius_mm').layout(minWidth=48)
        if obj['type'] == 'text':
            platform.font_controls(self, obj, lambda key, value: self.set_object(key, value, oid))
            with UI.HBox().id('typography-row'):
                UI.Label('Size')
                UI.TextField(self.object_inputs[oid]('font_size')).id('font_size').layout(width=60, minWidth=48)
                UI.Label('Style')
                with UI.ComboBox(text_model=obj('font_style')).id('font_style'):
                    UI.ComboBoxItem('Normal', value='normal')
                    UI.ComboBoxItem('Italic', value='italic')
                UI.Label('Weight')
                with UI.ComboBox(text_model=obj('font_weight')).id('font_weight'):
                    UI.ComboBoxItem('Normal', value='normal')
                    UI.ComboBoxItem('Bold', value='bold')
                UI.Label('Color')
                self.button(obj.get('color', '#000000'), self.choose_color, 'color')

    def variables_panel(self):
        UI.Label('Variables').style(fontWeight=700)
        names = variable_names(self.template)
        with UI.Grid().id('variables-grid'):
            for row, name in enumerate(names):
                UI.Label(name).grid(row=row, column=0)
                UI.TextField(self.input_state('variable:' + name, lambda v, k=name: self.set_variable(k, v))).grid(row=row, column=1).id(name)
        if not names:
            UI.Label('Use {name} in object content.')

    def content_edited(self, event):
        self.modified = True
        platform.modified(True)

    def changed(self):
        self.modified = True
        reconcile_variables(self.template)
        for row in self.template['data_rows']:
            for name in variable_names(self.template):
                if name not in row:
                    row[name] = str(self.template['variables'].get(name, ''))
                    row(name).change(lambda value: self.data_changed())
        for obj in self.state.objects:
            self.sync_object_inputs(obj)
        self.refresh_preview()
        self.notify()

    def set_canvas(self, key, value):
        old = self.template['canvas'][key]
        self.template['canvas'][key] = value
        try:
            dumps(self.snapshot())
        except ValueError as exc:
            self.template['canvas'][key] = old
            self.error = str(exc)
            self.notify()
            return
        self.changed()

    def set_unit(self, unit):
        self.set_canvas('unit', unit)

    def set_rotation(self, value):
        self.drag = None
        self.template['canvas'].setdefault('rotation', 0)
        self.set_canvas('rotation', int(value))

    def set_object(self, key, value, oid=None):
        obj = self.object_by_id(oid if oid is not None else self.selected)
        if obj is None or obj.get(key) == value:
            return
        obj[key] = value

    def set_variable(self, key, value):
        self.template['variables'][key] = value
        self.changed()

    def add(self, kind):
        # New objects go on top of everything already on the label.
        data = {**new_object(kind), 'z': max((o.get('z', 0) + 1 for o in self.state.objects), default=0)}
        obj = self.make_object_state(data)
        self.state.objects.append(obj)
        self.selected = obj['id']
        self.changed()

    def delete(self):
        obj = self.current()
        if obj is not None:
            self.state.objects.remove(obj)
            self.object_inputs.pop(obj['id'], None)
            self.accepted_objects.pop(obj['id'], None)
        self.selected = None
        self.changed()

    def restack(self, front):
        obj = self.current()
        if obj is None:
            return
        others = [o.get('z', 0) for o in self.state.objects if o is not obj]
        if not others:
            return
        z = max(others) + 1 if front else min(others) - 1
        # Already strictly in front/behind: keep z stable instead of drifting.
        if (front and obj['z'] > max(others)) or (not front and obj['z'] < min(others)):
            return
        obj['z'] = z

    def to_front(self):
        self.restack(True)

    def to_back(self):
        self.restack(False)

    def select_object(self, oid):
        self.selected = oid
        self.notify()

    PREVIEW_PIXELS = 1024 * 1024
    PREVIEW_SIDE = 16384

    @classmethod
    def preview_paintable(cls, image):
        return (image is not None and 1 <= min(image.size) and max(image.size) <= cls.PREVIEW_SIDE
                and image.width * image.height <= cls.PREVIEW_PIXELS)

    def refresh_preview(self):
        canvas = self.template['canvas']
        size = tuple(pixels(length, canvas['dpi']) for length in view_size(canvas))
        result = Image.new('RGBA', size, 'white')
        errors = []
        for obj in draw_order(self.template['objects']):
            try:
                tile = object_image(obj, canvas, self.template['variables'])
            except Exception as exc:
                name = next(t for t in OBJECT_TYPES if t.lower() == obj['type'])
                errors.append(f"{name}: {exc}")
                tile = Image.new('RGBA', (pixels(obj['width_mm'], canvas['dpi']), pixels(obj['height_mm'], canvas['dpi'])), '#ffe4e6')
                ImageDraw.Draw(tile).rectangle((0, 0, tile.width-1, tile.height-1), outline='red', width=2)
            composite_object(result, tile, obj, canvas['dpi'])
        if canvas['mode'] == 'greyscale' and not errors:
            result = result.convert('L').convert('RGBA')
        # PUI's loadRGBA accepts at most 16384 px per side and 1048576 px in total.
        result.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
        if result.width * result.height > self.PREVIEW_PIXELS:
            factor = math.sqrt(self.PREVIEW_PIXELS / (result.width * result.height))
            result = result.resize((max(1, math.floor(result.width * factor)), max(1, math.floor(result.height * factor))),
                                   Image.Resampling.LANCZOS)
        self.preview = result
        # Render errors replace any earlier input error; a clean render clears it.
        self.error = ' | '.join(errors)
        self.status = f"{size[0]} × {size[1]} px · {canvas['dpi']} DPI · {canvas.get('rotation', 0)}° view · Drag to move · Corners resize · Top handle rotates"

    def paint(self, canvas):
        c = self.template['canvas']
        vw, vh = view_size(c)
        padding = 50
        scale = max(.001, min((canvas.width - 2 * padding) / vw,
                             (canvas.height - 2 * padding) / vh))
        w, h = vw*scale, vh*scale
        x, y = (canvas.width-w)/2, (canvas.height-h)/2
        self.viewport = x, y, scale
        canvas.drawRect(0, 0, canvas.width, canvas.height, fill=0x000000)
        # Check PUI's loadRGBA limits first: skip drawing rather than raising inside paint.
        if self.preview_paintable(self.preview):
            canvas.drawImage(canvas.loadRGBA(self.preview.width, self.preview.height, self.preview.tobytes()), x, y, w, h)
        obj = self.current()
        if obj:
            corners, rotation = self.transform_handles(obj)
            for start, end in zip(corners, corners[1:] + corners[:1]):
                canvas.drawLine(*start, *end, color=0x2563eb, width=2)
            top = ((corners[0][0] + corners[1][0]) / 2, (corners[0][1] + corners[1][1]) / 2)
            canvas.drawLine(*top, *rotation, color=0x2563eb, width=2)
            for hx, hy in corners:
                canvas.drawRect(hx-4, hy-4, hx+4, hy+4, fill=0xffffff, stroke=0x2563eb, width=2)
            canvas.drawEllipse(*rotation, 5, 5, fill=0x2563eb)

    def transform_handles(self, obj):
        x, y, scale = self.viewport
        corners = [(x + px * scale, y + py * scale) for px, py in object_corners(obj)]
        top = object_point(obj, .5, 0)
        dx, dy = rotate_vector(0, -24, obj.get('rotation_deg', 0))
        return corners, (x + top[0] * scale + dx, y + top[1] * scale + dy)

    def pointer_down(self, event):
        if event.button != 1:
            return
        x, y, scale = self.viewport
        mx, my = (event.x-x)/scale, (event.y-y)/scale
        obj = self.current()
        self.drag = None
        if obj:
            corners, rotation = self.transform_handles(obj)
            if math.hypot(event.x-rotation[0], event.y-rotation[1]) <= 8:
                cx, cy = object_point(obj, .5, .5)
                self.drag = dict(mode='rotate', original=Unstate(obj),
                                 start=math.degrees(math.atan2(my-cy, mx-cx)))
                return
            for corner, (hx, hy) in enumerate(corners):
                if math.hypot(event.x-hx, event.y-hy) <= 7:
                    self.drag = dict(mode='resize', original=Unstate(obj), corner=corner)
                    return
        vw, vh = view_size(self.template['canvas'])
        hit = None
        if 0 <= mx <= vw and 0 <= my <= vh:
            hit = next((o for o in reversed(draw_order(self.template['objects'])) if contains_point(o, mx, my)), None)
        self.selected = hit['id'] if hit else None
        if hit:
            self.drag = dict(mode='move', offset=(mx-hit['x_mm'], my-hit['y_mm']))
        self.notify()

    def pointer_move(self, event):
        obj = self.current()
        if self.drag is None or obj is None:
            return
        x, y, scale = self.viewport
        mx, my = (event.x-x)/scale, (event.y-y)/scale
        mode = self.drag['mode']
        if mode == 'rotate':
            original = self.drag['original']
            cx, cy = object_point(original, .5, .5)
            angle = math.degrees(math.atan2(my-cy, mx-cx))
            updates = {'rotation_deg': (original.get('rotation_deg', 0) + angle - self.drag['start']) % 360}
        elif mode == 'resize':
            updates = resize_corner(self.drag['original'], self.drag['corner'], mx, my)
        else:
            vw, vh = view_size(self.template['canvas'])
            dx, dy = self.drag['offset']
            updates = dict(x_mm=max(0, min(max(0, vw-obj['width_mm']), mx-dx)),
                           y_mm=max(0, min(max(0, vh-obj['height_mm']), my-dy)))
        candidate = {**Unstate(obj), **updates}
        try:
            snapshot = self.snapshot()
            snapshot['objects'] = [candidate if item['id'] == obj['id'] else item for item in snapshot['objects']]
            dumps(snapshot)
        except ValueError:
            return
        with self.state:
            for key, value in updates.items():
                obj[key] = value

    def pointer_up(self, event):
        self.drag = None

    def browse_image(self):
        path = UI.OpenFile(title='Choose image', types={'Images': ['png', 'jpg', 'jpeg', 'bmp', 'gif', 'webp'], 'All files': ['*']})
        if path:
            try:
                if Path(path).stat().st_size > 100 * 1024 * 1024:
                    raise ValueError('Image exceeds 100 MiB')
                data = Path(path).read_bytes()
                from io import BytesIO
                with Image.open(BytesIO(data)) as image:
                    image.verify()
                obj = self.current()
                candidate = dict(obj, data=data, image_name=Path(path).name, content='')
                updated = dict(self.snapshot(), objects=[candidate if item is obj else Unstate(item) for item in self.state.objects])
                dumps(updated)
                with self.state:
                    for key, value in candidate.items():
                        obj[key] = value
            except (OSError, ValueError) as exc:
                UI.Warning(str(exc), title='Image error')

    def choose_color(self):
        value = UI.Prompt('Enter a color (e.g. #ff0000)', title='Text color', default=self.current().get('color', '#000000'))
        if value is not None:
            try:
                ImageColor.getrgb(value)
                self.set_object('color', value)
            except ValueError:
                UI.Warning('Enter a valid color name or hex value.', title='Invalid color')

    def confirm_discard(self):
        if not self.modified:
            return True
        if UI.Confirm('Save changes before continuing?', title='Unsaved changes'):
            return self.save()
        return UI.Confirm('Discard unsaved changes and continue?', title='Unsaved changes')

    def new(self):
        if self.confirm_discard():
            self.install_template(new_template())
            self.path, self.selected, self.modified = None, None, False
            self.input_callbacks.clear()
            self.inputs = UI.State({})
            self.project_dir = None
            self.refresh_preview()
            self.notify()

    def load_path(self, path):
        try:
            template, directory = open_document(path)
            template = platform.prepare_template(template)
            self.install_template(template)
            self.project_dir = directory
            self.path, self.selected, self.modified = Path(path), None, False
            self.input_callbacks.clear()
            self.inputs = UI.State({})
            self.refresh_preview()
            self.notify()
        except (OSError, ValueError) as exc:
            UI.Warning(str(exc), title='Open error')

    def open(self):
        if not self.confirm_discard():
            return
        path = UI.OpenFile(title='Open template', types=['lbl'])
        if path:
            self.load_path(path)

    def save(self):
        path = UI.SaveFile(default='label.lbl', title='Save label', types=['lbl'])
        if not path:
            return False
        try:
            self.status = platform.save_document(self.snapshot(), path, self.project_dir)
            self.modified = False
            self.notify()
            return True
        except (OSError, ValueError) as exc:
            UI.Warning(str(exc), title='Save error')
            return False

    def export(self):
        from io import BytesIO
        from .printing import positive_integer

        try:
            copies = positive_integer(self.state.copies) if self.state.active_tab == 'Label' else 1
            rows = Unstate(self.template.get('data_rows', [])) if self.state.active_tab == 'Data' else [{}]
            if not rows:
                raise ValueError('No data rows to export')
            template = dumps(self.snapshot())
            total = len(rows) * copies
            files = []
            for row in rows:
                image = render(template, row)
                png = BytesIO()
                image.save(png, format='PNG', dpi=image.info['dpi'])
                for _ in range(copies):
                    files.append((f'label-{len(files)+1:04d}.png', png.getvalue()))
            if total == 1:
                path = UI.SaveFile(default='label.png', title='Export PNG', types=['png'])
                if path:
                    Path(path).write_bytes(files[0][1])
            else:
                path = platform.save_pngs(files)
            if path:
                self.print_message = f'Exported {total} PNG label(s) to {path}'
                self.notify()
        except Exception as exc:
            UI.Warning(str(exc), title='Export error')


def main():
    import sys
    if sys.argv[1:] == ['--check-printers']:
        # Packaging smoke test: prove the frozen app can import every printer driver.
        from .printing import check_drivers
        ok, lines = check_drivers()
        print('\n'.join(lines))
        sys.exit(0 if ok else 1)
    app = Labelate()
    if len(sys.argv) > 1:
        app.load_path(sys.argv[1])
    return app.start()

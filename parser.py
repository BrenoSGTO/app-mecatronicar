# -*- coding: utf-8 -*-
import os
import re
import datetime
import functools
import logging
import threading
import unicodedata
import xlrd

log = logging.getLogger("mecatronicar.parser")

# openpyxl é importado sob demanda (_openpyxl()): o import custa ~0,5 s e atrasava a
# subida do servidor/abertura da janela, mesmo sem nenhuma planilha para ler ainda.

# ------------------------------------------------------------------------------
# Leitura rápida de .xlsx: células mescladas
# ------------------------------------------------------------------------------
# O profiling (scripts/benchmark.py --profile) mostrou que ~55% do tempo de
# openpyxl.load_workbook nas fichas da oficina vai para WorksheetReader.bind_merged_cells,
# que cria um MergedCell e recalcula as bordas de cada célula de cada intervalo mesclado.
# O parser só lê valores, cores e comentários; das células mescladas basta saber que
# as não-âncora não têm valor. A versão rápida apenas remove essas células (o mesmo
# efeito visível para o parser, conferido arquivo a arquivo em planilhas_exemplo/).
# É ligada só dentro de parse_xlsx e por thread, então o excel_writer (que salva as
# planilhas e precisa dos intervalos mesclados) continua usando o caminho original.
_fast_merge_tls = threading.local()
_openpyxl_lock = threading.Lock()
_openpyxl_mod = None


def _install_fast_merge_patch():
    try:
        from openpyxl.worksheet import _reader as ox_reader
        from openpyxl.utils.cell import range_boundaries
    except Exception:  # versão do openpyxl sem esse ponto interno: segue no caminho padrão
        return
    orig = ox_reader.WorksheetReader.bind_merged_cells
    if getattr(orig, "_mecatronicar_fast", False):
        return

    def _bind_merged_cells_fast(self):
        if not getattr(_fast_merge_tls, "on", False):
            return orig(self)
        merged = getattr(self.parser, "merged_cells", None)
        if not merged:
            return
        cells = self.ws._cells
        for cr in merged.mergeCell:
            min_col, min_row, max_col, max_row = range_boundaries(cr.ref)
            for r in range(min_row, max_row + 1):
                for c in range(min_col, max_col + 1):
                    if r != min_row or c != min_col:
                        cells.pop((r, c), None)

    _bind_merged_cells_fast._mecatronicar_fast = True
    ox_reader.WorksheetReader.bind_merged_cells = _bind_merged_cells_fast


def _openpyxl():
    global _openpyxl_mod
    if _openpyxl_mod is None:
        with _openpyxl_lock:
            if _openpyxl_mod is None:
                import openpyxl
                _install_fast_merge_patch()
                _openpyxl_mod = openpyxl
    return _openpyxl_mod


def _load_workbook_for_reading(filepath):
    openpyxl = _openpyxl()
    _fast_merge_tls.on = True
    try:
        return openpyxl.load_workbook(filepath, data_only=True)
    finally:
        _fast_merge_tls.on = False

def remove_accents(input_str):
    if not input_str:
        return ""
    nfkd = unicodedata.normalize('NFKD', str(input_str))
    return u"".join([c for c in nfkd if not unicodedata.combining(c)])

def clean_plate(plate_str):
    if not plate_str:
        return ""
    cleaned = re.sub(r'[^A-Za-z0-9]', '', str(plate_str).upper())
    m = re.search(r'([A-Z]{3}[0-9][A-Z0-9][0-9]{2})', cleaned)
    if m:
        return m.group(1)
    return cleaned[:7]

def format_plate_display(plate_str):
    if not plate_str:
        return ""
    cleaned = clean_plate(plate_str)
    if len(cleaned) == 7:
        return f"{cleaned[:3]}-{cleaned[3:]}"
    return str(plate_str).strip()

def parse_filename(filename):
    """
    Examples:
    - 'FNB 1A77 -7 -  Danilo Pereira - VW Fox - Prata.xlsx'
    - 'EVI 2484 - 13 Cauê  Raquel (cunhados ) NovoDono - (Nissan ) Sentra - Prata.xls'
    - 'DTZ 9080 - 35 - NATANAEL novo dono - Partner - Branco.xls'
    - 'FQE 5724 - 4 - Natanael - Sentra - Prata.xls'
    """
    base_name = os.path.splitext(filename)[0].strip()
    
    # Try regex matching plate at beginning (supports space, hyphen, or contiguous)
    plate_match = re.search(r'^\s*([A-Za-z]{3}[\s\-]*[\dA-Za-z]{4})', base_name)
    if plate_match:
        plate = re.sub(r'[^A-Za-z0-9]', '', plate_match.group(1)).upper()
        remainder = base_name[plate_match.end():].strip()
        parts = [plate] + [p.strip() for p in remainder.split('-') if p.strip()]
    else:
        plate = ""
        parts = [p.strip() for p in base_name.split('-') if p.strip()]
    
    visit_num = ""
    owner = ""
    model = ""
    color = ""
    
    if len(parts) >= 2:
        v_match = re.match(r'^(\d+)\s*(.*)$', parts[1])
        if v_match:
            visit_num = v_match.group(1)
            rest_of_v = v_match.group(2).strip()
            if rest_of_v:
                owner = rest_of_v
                if len(parts) >= 3:
                    model = parts[2]
                if len(parts) >= 4:
                    color = parts[3]
            else:
                if len(parts) >= 3:
                    owner = parts[2]
                if len(parts) >= 4:
                    model = parts[3]
                if len(parts) >= 5:
                    color = parts[4]
        else:
            owner = parts[1]
            if len(parts) >= 3:
                model = parts[2]
            if len(parts) >= 4:
                color = parts[3]
                
    return {
        "filename": filename,
        "plate": plate,
        "visit_num": visit_num,
        "owner": owner,
        "model": model,
        "color": color
    }

def format_date_val(val, datemode=0):
    if val is None or val == "":
        return ""
    if isinstance(val, (datetime.datetime, datetime.date)):
        return val.strftime("%d/%m/%Y")
    if isinstance(val, float) or isinstance(val, int):
        if 20000 < val < 70000:
            try:
                dt = xlrd.xldate_as_datetime(float(val), datemode)
                return dt.strftime("%d/%m/%Y")
            except (ValueError, OverflowError, xlrd.xldate.XLDateError):
                pass  # não era data: devolve o número como está
        return str(val)
    return str(val).strip()

def format_number_val(val):
    if val is None or val == "":
        return ""
    if isinstance(val, (int, float)):
        if float(val).is_integer():
            return str(int(val))
        return f"{float(val):.2f}".replace(".", ",")
    return str(val).strip()

def format_currency_val(val):
    if val is None or val == "":
        return ""
    try:
        fval = float(str(val).replace(",", ".").replace("R$", "").strip())
        if fval == 0:
            return "R$ 0,00"
        return f"R$ {fval:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except Exception:
        return str(val).strip()

def get_xlsx_color(cell):
    fill = cell.fill
    if not fill or not fill.fill_type or fill.fill_type == 'none':
        return None
    sc = fill.start_color
    if not sc or not sc.rgb:
        return None
    s = str(sc.rgb)
    if len(s) == 8:
        rgb = s[2:]
    elif len(s) == 6:
        rgb = s
    else:
        return None
    if rgb.upper() in ('000000', 'FFFFFF', '00000000', 'FFFFFFFF'):
        return None
    return '#' + rgb.lower()

def get_xls_color(wb, ws, r, c):
    xf = wb.xf_list[ws.cell_xf_index(r, c)]
    bg = xf.background.pattern_colour_index
    if bg in (64, 65, 0):
        return None
    rgb = wb.colour_map.get(bg)
    if rgb and rgb != (255, 255, 255) and rgb != (0, 0, 0):
        return f'#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}'
    return None

def get_contrast_text_color(hex_color):
    if not hex_color or not hex_color.startswith('#') or len(hex_color) != 7:
        return '#1e293b'
    try:
        r = int(hex_color[1:3], 16)
        g = int(hex_color[3:5], 16)
        b = int(hex_color[5:7], 16)
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        return '#ffffff' if lum < 135 else '#1e293b'
    except Exception:
        return '#1e293b'

PARSER_VERSION = 4

def is_pecas_header(val_clean):
    s = val_clean.rstrip(':').strip()
    return s in ('pecas', 'peca', 'peças', 'peça', 'pecas utilizadas', 'pecas trocadas')

def is_servico_header(val_clean):
    s = val_clean.rstrip(':').strip()
    return s in (
        'servico', 'servicos', 'serviço', 'serviços',
        'servico executado', 'servicos executados',
        'servicos realizados', 'servico realizado',
        'mao de obra', 'm.o', 'm.o.'
    )

def format_time_val(val, datemode=0):
    if val is None or val == "":
        return ""
    if isinstance(val, datetime.time):
        return val.strftime("%H:%M")
    if isinstance(val, datetime.datetime):
        return val.strftime("%H:%M")
    if isinstance(val, (float, int)):
        if 0 < float(val) < 1:
            total_minutes = int(round(float(val) * 24 * 60))
            hh = (total_minutes // 60) % 24
            mm = total_minutes % 60
            return f"{hh:02d}:{mm:02d}"
    return str(val).strip()

def parse_currency_float(val):
    if val is None or val == "":
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    try:
        s = str(val).replace("R$", "").strip()
        if "," in s and "." in s:
            s = s.replace(".", "").replace(",", ".")
        elif "," in s:
            s = s.replace(",", ".")
        return float(s)
    except Exception:
        return 0.0

def parse_file(filepath):
    ext = os.path.splitext(filepath)[1].lower()
    if ext == '.xlsx':
        return parse_xlsx(filepath)
    elif ext == '.xls':
        return parse_xls(filepath)
    else:
        raise ValueError(f"Formato não suportado: {ext}")

# ------------------------------------------------------------------------------
# Leitura da ficha (.xlsx e .xls)
# ------------------------------------------------------------------------------
# Os dois formatos têm o mesmo layout; só muda a biblioteca. _XlsxSheet e _XlsSheet
# dão a mesma visão da aba (linhas e colunas a partir de 1, célula vazia = None) e o
# resto do código não sabe de qual arquivo os dados vieram.

_MAX_ROWS = 200
_MAX_COLS = 15


class _XlsxSheet:
    datemode = 0
    # Planilhas .xlsx gravadas por outros programas podem vir sem o valor calculado das
    # fórmulas; aí o total da linha é refeito a partir de quantidade x unitário.
    infer_line_total = True
    complaint_end = 30  # sem o título "Peças", a reclamação é procurada antes desta linha
    entry_label, exit_labels = 'data de entrada:', ('data de saida:', 'data de saida :')

    def __init__(self, ws):
        self._ws = ws
        self.rows = min(ws.max_row, _MAX_ROWS)
        self.cols = min(ws.max_column, _MAX_COLS)
        # Uma leitura só: ws.cell() criaria um objeto para cada célula vazia consultada.
        self._width = min(ws.max_column, _MAX_COLS + 6)  # o valor pode estar à direita do último rótulo
        self._values = list(ws.iter_rows(max_row=self.rows, max_col=self._width, values_only=True))

    def value(self, r, c):
        return self._values[r - 1][c - 1] if r <= self.rows and c <= self._width else None

    def is_date(self, r, c):
        return isinstance(self.value(r, c), (datetime.datetime, datetime.date))

    def note(self, r, c):
        comment = self._ws.cell(r, c).comment
        return comment.text.strip() if comment else ""

    def color(self, r, c):
        return get_xlsx_color(self._ws.cell(r, c))


class _XlsSheet:
    infer_line_total = False
    complaint_end = 29
    entry_label, exit_labels = 'data de entrada', ('data de saida',)

    def __init__(self, wb, ws):
        self._wb = wb
        self._ws = ws
        self.datemode = wb.datemode
        self.rows = min(ws.nrows, _MAX_ROWS)
        self.cols = min(ws.ncols, _MAX_COLS)

    def value(self, r, c):
        if r > self._ws.nrows or c > self._ws.ncols:
            return None
        val = self._ws.cell_value(r - 1, c - 1)
        return None if val == '' else val

    def is_date(self, r, c):
        return self._ws.cell_type(r - 1, c - 1) == xlrd.XL_CELL_DATE

    def note(self, r, c):
        note = self._ws.cell_note_map.get((r - 1, c - 1))
        return note.text.strip() if note else ""

    def color(self, r, c):
        return get_xls_color(self._wb, self._ws, r - 1, c - 1)


def _is_blank(val):
    return val is None or str(val).strip() == ''


def _first_value(sheet, r, c, offsets):
    """Primeira célula preenchida à direita do rótulo (as fichas mesclam colunas)."""
    for offset in offsets:
        val = sheet.value(r, c + offset)
        if not _is_blank(val):
            return val
    return None


def _text(val):
    return str(val).strip()


# (rótulos, campo, formato, aceita zero): o valor fica na célula à direita do rótulo.
_FIELDS_BY_PREFIX = (
    (('nome:',), 'client_name', _text, False),
    (('end.:', 'endereco:'), 'address', _text, False),
    (('nº:', 'no:', 'n°:', 'num:', 'numero:'), 'address_num', format_number_val, True),
    (('compl.:', 'complemento:'), 'address_compl', format_number_val, True),
    (('bairro:',), 'neighborhood', _text, False),
    (('cidade:',), 'city', _text, False),
    (('cep:',), 'cep', format_number_val, True),
    (('cpf:', 'cnpj:'), 'cpf', format_number_val, True),
    (('rg:',), 'rg', format_number_val, True),
    (('email:', 'e-mail:'), 'email', _text, False),
    (('marca:',), 'car_brand', _text, False),
    (('modelo:',), 'car_model', _text, False),
    (('ano:',), 'car_year', format_number_val, False),
    (('placa:',), 'plate', _text, False),
    (('cor:',), 'car_color', _text, False),
    (('combust.',), 'car_fuel', _text, False),
    (('chassi:',), 'car_chassis', _text, False),
)
_FIELDS_BY_CONTENT = (
    ('tel. res', 'tel_res'),
    ('tel. com', 'tel_com'),
    ('celular:', 'phone'),
)
_FIELD_NOTES = {'car_model': 'model_comment', 'plate': 'plate_comment'}


@functools.lru_cache(maxsize=4096)  # os rótulos se repetem em todas as fichas
def _find_field(label):
    for prefixes, name, fmt, allow_zero in _FIELDS_BY_PREFIX:
        # O número do endereço exige o rótulo exato ("no:" é começo de muita frase).
        if label in prefixes if name == 'address_num' else label.startswith(prefixes):
            return name, fmt, allow_zero
    for piece, name in _FIELDS_BY_CONTENT:
        if piece in label:
            return name, format_number_val, False
    return None


def _read_datetime(sheet, r, c):
    """Data ao lado do rótulo e a hora na mesma linha, depois de 'Hora:'."""
    date = time = ""
    for offset in (1, 2):
        val = sheet.value(r, c + offset)
        if val:
            date = format_date_val(val, sheet.datemode)
            break
    for col in range(c + 2, min(c + 6, sheet.cols + 1)):
        if remove_accents(str(sheet.value(r, col) or '')).lower().strip().startswith('hora:'):
            val = sheet.value(r, col + 1)
            if val:
                time = format_time_val(val, sheet.datemode)
            break
    return date, time


_COLUMN_TITLES = ("quant.", "valor uni.", "valor tot.", "subtotal:", "total:", "desconto:")


def _read_items(sheet, rows, section, servico_row, totais_row, totals, main_sheet):
    """
    Lê as linhas de peças e serviços. `totals` ("pecas"/"servicos") é completado com os
    totais das linhas sem descrição que fecham cada bloco, quando ainda não se conhecem.
    """
    items = []
    for r in rows:
        if r == servico_row:
            section = "Serviço"
            continue
        if r == totais_row:
            break

        desc_raw = sheet.value(r, 1)
        desc = str(desc_raw or '').strip()
        looks_like_date = main_sheet and isinstance(desc_raw, (int, float)) and 20000 < desc_raw < 70000
        if desc_raw is not None and (looks_like_date or sheet.is_date(r, 1)):
            desc = format_date_val(desc_raw, sheet.datemode)

        color = None
        comment = ""
        for c in range(1, sheet.cols + 1):
            color = color or sheet.color(r, c)
            comment = comment or sheet.note(r, c)

        qty_raw, unit_raw, total_raw = (sheet.value(r, c) if c <= sheet.cols else None for c in (7, 8, 9))
        qty = format_number_val(qty_raw)
        unit = format_currency_val(unit_raw)
        line_total = format_currency_val(total_raw)
        amount = parse_currency_float(total_raw)

        if sheet.infer_line_total and main_sheet and amount == 0.0 and qty and unit and desc:
            inferred = parse_currency_float(qty) * parse_currency_float(unit)
            if parse_currency_float(qty) > 0 and inferred > 0:
                amount = inferred
                line_total = format_currency_val(inferred)

        if not desc and not comment:
            if amount > 0:
                if servico_row != -1 and r == servico_row - 1 and not totals["pecas"]:
                    totals["pecas"] = line_total
                elif totais_row != -1 and r in (totais_row - 1, totais_row - 2) and section == "Serviço" and not totals["servicos"]:
                    totals["servicos"] = line_total
            continue
        if desc.lower() in _COLUMN_TITLES:
            continue

        if not main_sheet:  # nas abas extras, zero é célula de fórmula sem uso
            qty = "" if qty in ("0", "0,00") else qty
            unit = "" if unit in ("R$ 0,00", "0") else unit
            line_total = "" if line_total in ("R$ 0,00", "0") else line_total
        items.append({
            "section": section,
            "row_index": r,
            "description": desc,
            "quantity": qty,
            "unit_price": unit,
            "total_price": line_total,
            "color": color,
            "text_color": get_contrast_text_color(color),
            "comment": comment
        })
    return items


def _split_items(items, totals):
    """Separa peças e serviços e completa os totais que a planilha não trouxe."""
    pecas = [i for i in items if i["section"] != "Serviço"]
    servicos = [i for i in items if i["section"] == "Serviço"]
    sum_pecas = sum(parse_currency_float(i["total_price"]) for i in pecas)
    sum_servicos = sum(parse_currency_float(i["total_price"]) for i in servicos)
    if not totals["pecas"] and sum_pecas > 0:
        totals["pecas"] = format_currency_val(sum_pecas)
    if not totals["servicos"] and sum_servicos > 0:
        totals["servicos"] = format_currency_val(sum_servicos)
    return pecas, servicos, sum_pecas + sum_servicos


def _parse_main_sheet(sheet):
    d = dict.fromkeys((
        "client_name", "phone", "tel_res", "tel_com", "cpf", "rg", "email",
        "address", "address_num", "address_compl", "neighborhood", "city", "cep",
        "car_brand", "car_model", "model_comment", "car_year", "plate", "plate_comment",
        "car_color", "car_fuel", "car_chassis",
        "entry_date", "entry_time", "exit_date", "exit_time", "odometer",
        "complaint", "complaint_comment", "payment_method",
        "subtotal", "discount", "total",
    ), "")
    totals = {"pecas": "", "servicos": ""}
    pecas_row = servico_row = totais_row = -1

    for r in range(1, sheet.rows + 1):
        for c in range(1, sheet.cols + 1):
            raw = sheet.value(r, c)
            if not raw or not isinstance(raw, str):
                continue
            label = remove_accents(raw.strip()).lower()

            field = _find_field(label)
            if field:
                name, fmt, allow_zero = field
                val = sheet.value(r, c + 1)
                if val or (allow_zero and not _is_blank(val)):
                    d[name] = fmt(val)
                if name in _FIELD_NOTES:
                    d[_FIELD_NOTES[name]] = sheet.note(r, c + 1) or d[_FIELD_NOTES[name]]
            elif sheet.entry_label in label:
                date, time = _read_datetime(sheet, r, c)
                d["entry_date"] = date or d["entry_date"]
                d["entry_time"] = time or d["entry_time"]
            elif any(exit_label in label for exit_label in sheet.exit_labels):
                date, time = _read_datetime(sheet, r, c)
                d["exit_date"] = date or d["exit_date"]
                d["exit_time"] = time or d["exit_time"]
            elif 'hodometro:' in label or 'odometro:' in label:
                if not d["odometer"]:
                    d["odometer"] = format_number_val(_first_value(sheet, r, c, range(1, 4)))
            elif 'forma de pagamento:' in label:
                val = _first_value(sheet, r, c, range(1, min(5, sheet.cols - c + 1)))
                if val is not None:
                    d["payment_method"] = _text(val)
            elif is_pecas_header(label) and pecas_row == -1 and r > 18:
                pecas_row = r
            elif is_servico_header(label) and servico_row == -1 and r > 18:
                servico_row = r
            elif 'subtotal:' in label and totais_row == -1 and r > 24:
                totais_row = r
                for col in range(c + 1, c + 4):
                    val = sheet.value(r, col)
                    if _is_blank(val):
                        continue
                    if not d["subtotal"]:
                        d["subtotal"] = format_currency_val(val)
                    elif col == 9 and parse_currency_float(val) > 0:
                        totals["servicos"] = format_currency_val(val)
                if not totals["servicos"] and sheet.cols >= 9 and c + 1 != 9:
                    val = sheet.value(r, 9)
                    if parse_currency_float(val) > 0:
                        totals["servicos"] = format_currency_val(val)
            elif label in ('total:', 'desconto:') and r > 24:
                val = _first_value(sheet, r, c, range(1, 4))
                if val is not None:
                    d["total" if label == 'total:' else "discount"] = format_currency_val(val)

    # Modelo antigo sem o título "Serviços": as posições são fixas.
    if servico_row == -1 and pecas_row == 28 and totais_row == 51:
        servico_row = 45

    for r in range(20, min(pecas_row if pecas_row != -1 else sheet.complaint_end, sheet.rows + 1)):
        val = str(sheet.value(r, 1) or '').strip()
        label = remove_accents(val).lower()
        if val and not any(k in label for k in ('ordem de servico', 'data de entrada', 'data de saida', 'hora:')):
            d["complaint"] = val
            d["complaint_comment"] = sheet.note(r, 1)
            break

    rows = range(pecas_row + 1 if pecas_row != -1 else 28,
                 (totais_row if totais_row != -1 else sheet.rows) + 1)
    items = _read_items(sheet, rows, "Peças", servico_row, totais_row, totals, main_sheet=True)
    pecas, servicos, items_total = _split_items(items, totals)
    if items_total > 0:
        d["subtotal"] = d["subtotal"] or format_currency_val(items_total)
        d["total"] = d["total"] or format_currency_val(max(0.0, items_total - parse_currency_float(d["discount"])))

    d.update(items=items, pecas_items=pecas, servicos_items=servicos,
             total_pecas=totals["pecas"], total_servicos=totals["servicos"])
    return d


def _parse_extra_sheet(sheet, sheet_name):
    """Aba além da ficha: outra lista de peças/serviços ou, sem esses títulos, texto livre."""
    pecas_row = servico_row = totais_row = -1
    money = {"subtotal:": "", "total:": "", "desconto:": ""}

    for r in range(1, sheet.rows + 1):
        for c in range(1, sheet.cols + 1):
            raw = sheet.value(r, c)
            if not raw:
                continue
            label = remove_accents(str(raw).strip()).lower()
            if is_pecas_header(label) and pecas_row == -1 and c <= 3:
                pecas_row = r
            elif is_servico_header(label) and servico_row == -1 and c <= 3:
                servico_row = r
            else:
                if "subtotal:" in label and totais_row == -1:
                    totais_row = r
                    key = "subtotal:"
                elif label in ("total:", "desconto:"):
                    key = label
                else:
                    continue
                for col in range(c + 1, min(c + 3, sheet.cols) + 1):
                    val = sheet.value(r, col)
                    if not _is_blank(val) and str(val).strip() not in ("0", "0.0"):
                        money[key] = format_currency_val(val)
                        break

    result = {
        "sheet_name": sheet_name, "title": "",
        "items": [], "pecas_items": [], "servicos_items": [],
        "total_pecas": "", "total_servicos": "", "grid_rows": [],
        "subtotal": "", "discount": "", "total": ""
    }

    first_row = pecas_row if pecas_row != -1 else servico_row
    if first_row == -1:
        for r in range(1, sheet.rows + 1):
            values = (sheet.value(r, c) for c in range(1, sheet.cols + 1))
            cells = ["" if v is None else str(v).strip() for v in values]
            if not any(s and s not in ("0", "0.0") for s in cells):
                continue
            while not cells[-1]:
                cells.pop()
            while not cells[0]:
                cells.pop(0)
            result["grid_rows"].append(cells)
        return result if result["grid_rows"] else None

    notes = []
    for r in range(1, first_row):
        for c in range(1, sheet.cols + 1):
            val = str(sheet.value(r, c) or "").strip()
            if val and remove_accents(val).lower() not in ("pecas", "quant.", "valor uni.", "valor tot."):
                notes.append(val)

    totals = {"pecas": "", "servicos": ""}
    rows = range(first_row + 1, (totais_row if totais_row != -1 else sheet.rows) + 1)
    items = _read_items(sheet, rows, "Peças" if pecas_row != -1 else "Serviço",
                        servico_row, totais_row, totals, main_sheet=False)
    money = {k: "" if v == "R$ 0,00" else v for k, v in money.items()}
    if not items and not notes and not money["subtotal:"] and not money["total:"]:
        return None

    pecas, servicos, _ = _split_items(items, totals)
    result.update(
        title=" • ".join(notes), items=items, pecas_items=pecas, servicos_items=servicos,
        total_pecas=totals["pecas"], total_servicos=totals["servicos"],
        subtotal=money["subtotal:"], discount=money["desconto:"], total=money["total:"],
    )
    return result


def _parse_workbook(filepath, file_format, sheet_names, active_sheet, open_sheet):
    filename = os.path.basename(filepath)
    meta = parse_filename(filename)
    d = _parse_main_sheet(open_sheet(active_sheet))

    extra_sheets = []
    for name in sheet_names:
        if name == active_sheet:
            continue
        try:
            extra = _parse_extra_sheet(open_sheet(name), name)
        except Exception:
            # A ficha principal continua valendo; a falha não pode passar despercebida.
            log.exception("Aba %r ignorada em %s", name, filename)
            continue
        if extra:
            extra_sheets.append(extra)

    # O que a ficha não traz vem do nome do arquivo.
    d["client_name"] = d["client_name"] or meta["owner"]
    d["car_model"] = d["car_model"] or meta["model"]
    d["car_color"] = d["car_color"] or meta["color"]
    d["plate"] = d["plate"] or meta["plate"]
    d["phone"] = d["phone"] or d["tel_res"] or d["tel_com"]
    d.update({
        "parser_version": PARSER_VERSION,
        "file_path": filepath,
        "file_name": filename,
        "file_size": os.path.getsize(filepath),
        "file_mtime": os.path.getmtime(filepath),
        "format": file_format,
        "sheets": sheet_names,
        "active_sheet": active_sheet,
        "extra_sheets_data": extra_sheets,
        "plate_clean": clean_plate(d["plate"]),
        "plate_display": format_plate_display(d["plate"]),
        "visit_num": meta["visit_num"],
    })
    return d


def parse_xlsx(filepath):
    wb = _load_workbook_for_reading(filepath)
    names = wb.sheetnames
    active = 'Plan1' if 'Plan1' in names else names[0]
    return _parse_workbook(filepath, "xlsx", names, active, lambda name: _XlsxSheet(wb[name]))


def parse_xls(filepath):
    wb = xlrd.open_workbook(filepath, formatting_info=True)
    names = wb.sheet_names()
    return _parse_workbook(filepath, "xls", names, names[0], lambda name: _XlsSheet(wb, wb.sheet_by_name(name)))

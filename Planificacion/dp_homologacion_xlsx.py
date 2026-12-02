#!/usr/bin/env python3
"""dp_homologacion_xlsx.py · Tabla de homologación de referencias por proveedor y producto (Excel).

Entradas: data/dp/homologacion_drive.json (lectura de la carpeta IMPORTACIONES de Drive: PI, facturas
comerciales, packing lists, costeos), data/dp/odoo_dp.json (fichas Odoo) y data/dp/plan.json (demanda y
cantidades sugeridas del asistente).
Salida: Planificacion/salidas/Homologacion_Referencias_Proveedores_<fecha>.xlsx (los .xlsx no van al repo).
"""
import json, re, datetime, collections
from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.comments import Comment

ROOT = Path(__file__).resolve().parent.parent
D = ROOT / "data" / "dp"
H = json.loads((D / "homologacion_drive.json").read_text())
O = json.loads((D / "odoo_dp.json").read_text())
P = json.loads((D / "plan.json").read_text())
norm = lambda s: re.sub(r"[\s\-_\.]", "", (s or "").upper())
HOY = datetime.date.today()

odoo = {norm(p.get("default_code")): p for p in O["productos"] if p.get("default_code")}
items = {pais: {x["k"]: x for x in P["paises"][pais]["items"]} for pais in ("EC", "CO")}
# cantidad sugerida esta quincena por (proveedor Odoo, SKU) desde las órdenes sugeridas del asistente
PARTNER_NOMBRE = {525: "HYXION", 6613: "HICON", 6694: "SNOOKER", 6695: "NINGBO HAWK", 6711: "GUANGDONG VOOMA", 6816: "GUANGDONG CANDOR"}
sug = collections.defaultdict(dict)
for pr in P.get("propuestas", []):
    pv = PARTNER_NOMBRE.get(pr["partner_id"])
    for l in pr["lineas"]:
        if pv: sug[pv][(pr["pais"], norm(l["cod"]))] = l["qty_est"]

# ---------------------------------------------------------------- estilos
F = "Arial"
f_base = Font(name=F, size=10); f_b = Font(name=F, size=10, bold=True); f_h = Font(name=F, size=10, bold=True, color="FFFFFF")
f_t = Font(name=F, size=14, bold=True, color="0B5D8C"); f_s = Font(name=F, size=9, italic=True, color="5A6876")
f_link = Font(name=F, size=10, color="0563C1", underline="single"); f_in = Font(name=F, size=10, color="0000FF")
fill_h = PatternFill("solid", fgColor="0B5D8C"); fill_in = PatternFill("solid", fgColor="FFFF00")
fill_sup = PatternFill("solid", fgColor="E1F3E8"); fill_z = PatternFill("solid", fgColor="F3F5F7")
fill_conf = {"alta": PatternFill("solid", fgColor="E1F3E8"), "media": PatternFill("solid", fgColor="FDF0D9"), "baja": PatternFill("solid", fgColor="FDE8E6")}
thin = Side(style="thin", color="D3DAE1"); box = Border(left=thin, right=thin, top=thin, bottom=thin)
wrap = Alignment(wrap_text=True, vertical="top"); top = Alignment(vertical="top")


def header(ws, row, cols, widths=None):
    for i, c in enumerate(cols, 1):
        x = ws.cell(row=row, column=i, value=c); x.font = f_h; x.fill = fill_h; x.alignment = Alignment(wrap_text=True, vertical="center"); x.border = box
    if widths:
        for i, w in enumerate(widths, 1): ws.column_dimensions[get_column_letter(i)].width = w
    ws.row_dimensions[row].height = 30


def drive_url(i): return "https://drive.google.com/file/d/%s/view" % i if i else None


wb = Workbook()
# ---------------------------------------------------------------- Léeme
ws = wb.active; ws.title = "Léeme"
ws["A1"] = "Homologación de referencias por proveedor y producto · Grupo VICOMER"; ws["A1"].font = f_t
ws["A2"] = "Generado el %s desde la carpeta IMPORTACIONES de Drive (PI, facturas comerciales, packing lists, costeos), Odoo y el Asistente de Planificación de Demanda." % HOY.isoformat(); ws["A2"].font = f_s
txt = [
    ("Para qué sirve", "Traducir nuestros códigos (Odoo) a los códigos y descripciones que usa cada proveedor, para pedir cotizaciones sin ambigüedad."),
    ("Homologación", "Tabla maestra: una fila por proveedor y producto, con el código que hay que usar en la RFQ (columna «Código proveedor»), el código de fábrica cuando existe, descripción del proveedor, partida arancelaria, CBM y peso por unidad, último FOB con su documento, y la evidencia que respalda la equivalencia."),
    ("Proveedores", "Razón social, contacto y condiciones comerciales (incoterm, pago, lead time) leídas de sus documentos."),
    ("RFQ <proveedor>", "Una hoja por proveedor, en inglés, lista para enviar. Llenar las celdas amarillas (cantidad y precio objetivo) y borrar las columnas internas si no deben verse. El proveedor llena las columnas verdes; el total se calcula solo."),
    ("Revisar", "Equivalencias de confianza media o baja, descripciones de Odoo que no cuadran con el proveedor y modelos nuevos sin código VICOMER."),
    ("Confianza", "Alta: un costeo, OC o factura relaciona explícitamente ambos códigos, o son idénticos. Media: inferida por descripción, cantidad o precio. Baja: sin evidencia suficiente."),
    ("Cantidad precargada", "En las RFQ, la cantidad amarilla trae lo que sugiere el asistente esta quincena (política estadística) para Ecuador y Colombia. Es un punto de partida: ajustarla antes de enviar."),
    ("Colores", "Amarillo: lo llena VICOMER antes de enviar. Verde: lo llena el proveedor. Azul: dato de entrada copiado de un documento. Negro: fórmula."),
    ("Fuentes", "Google Drive (solo lectura), Odoo (solo lectura), Asistente de Planificación de Demanda. Precios FOB en USD por unidad tal como figuran en el documento citado; nada se promedió ni estimó."),
]
for i, (a, b) in enumerate(txt, 4):
    ws.cell(row=i, column=1, value=a).font = f_b; c = ws.cell(row=i, column=2, value=b); c.font = f_base; c.alignment = wrap
    ws.cell(row=i, column=1).alignment = top; ws.row_dimensions[i].height = 44
ws.column_dimensions["A"].width = 22; ws.column_dimensions["B"].width = 120
r = len(txt) + 5
ws.cell(row=r, column=1, value="Notas de la lectura").font = f_b
for n in H.get("notas", []):
    r += 1; c = ws.cell(row=r, column=2, value=n); c.font = f_base; c.alignment = wrap; ws.row_dimensions[r].height = 30

# ---------------------------------------------------------------- Homologación
filas = sorted(H["filas"], key=lambda x: (x["proveedor"], x.get("marca") or "", x.get("codigo_interno") or "~", x.get("codigo_proveedor") or ""))
hs = wb.create_sheet("Homologación")
cols = ["Proveedor", "Marca", "Código VICOMER (Odoo)", "Descripción VICOMER (Odoo)", "Código proveedor (usar en RFQ)", "Código fábrica",
        "Descripción proveedor", "Partida arancelaria", "CBM / unidad", "Peso bruto kg / unidad", "Último FOB USD", "Fecha documento",
        "Documento", "Venta/mes EC (uds)", "Venta/mes CO (uds)", "Confianza", "Nota", "Evidencia"]
header(hs, 1, cols, [16, 13, 16, 40, 22, 18, 34, 14, 10, 11, 12, 12, 34, 11, 11, 10, 50, 44])
for i, x in enumerate(filas, 2):
    k = norm(x.get("codigo_interno")); od = odoo.get(k)
    ec = items["EC"].get(k); co = items["CO"].get(k)
    vals = [x["proveedor"], x.get("marca"), x.get("codigo_interno") or "(sin código)", (od or {}).get("name") or x.get("descripcion_interna"),
            x.get("codigo_proveedor"), x.get("codigo_fabrica"), x.get("descripcion_proveedor"), x.get("partida_arancelaria"),
            x.get("cbm_unidad"), x.get("peso_kg"), x.get("ultimo_fob_usd"), x.get("fecha"), x.get("documento"),
            round(ec["base"], 1) if ec else None, round(co["base"], 1) if co else None, x.get("confianza"), x.get("nota"),
            "; ".join(e["doc"] for e in x.get("evidencia") or [])]
    for j, v in enumerate(vals, 1):
        c = hs.cell(row=i, column=j, value=v); c.font = f_base; c.border = box; c.alignment = top
    for j in (9,): hs.cell(row=i, column=j).number_format = "0.000"
    for j in (10,): hs.cell(row=i, column=j).number_format = "0.0"
    hs.cell(row=i, column=11).number_format = "#,##0.00"; hs.cell(row=i, column=11).font = f_in
    for j in (14, 15): hs.cell(row=i, column=j).number_format = "0.0"
    hs.cell(row=i, column=16).fill = fill_conf.get(x.get("confianza"), PatternFill())
    for j in (17, 18): hs.cell(row=i, column=j).alignment = wrap
    u = drive_url(x.get("drive_id_documento"))
    if u: hs.cell(row=i, column=13).hyperlink = u; hs.cell(row=i, column=13).font = f_link
hs.freeze_panes = "D2"; hs.auto_filter.ref = "A1:%s%d" % (get_column_letter(len(cols)), len(filas) + 1)
n_hom = len(filas) + 1

# ---------------------------------------------------------------- Proveedores
ps = wb.create_sheet("Proveedores")
header(ps, 1, ["Proveedor", "Razón social", "Contacto", "Condiciones comerciales", "Marcas", "Productos homologados", "Confianza alta", "Hoja RFQ"],
       [18, 46, 40, 70, 24, 14, 12, 18])
provs = H.get("proveedores", {})
orden = sorted(provs, key=lambda k: -sum(1 for f in filas if f["proveedor"] == k))
for i, k in enumerate(orden, 2):
    v = provs[k]
    vals = [k, v.get("nombre_legal"), v.get("contacto"), v.get("condiciones"), ", ".join(v.get("marcas") or [])]
    for j, val in enumerate(vals, 1):
        c = ps.cell(row=i, column=j, value=val); c.font = f_base; c.alignment = wrap; c.border = box
    ps.cell(row=i, column=6, value="=COUNTIF('Homologación'!$A$2:$A$%d,A%d)" % (n_hom, i)).font = f_base
    ps.cell(row=i, column=7, value="=COUNTIFS('Homologación'!$A$2:$A$%d,A%d,'Homologación'!$P$2:$P$%d,\"alta\")" % (n_hom, i, n_hom)).font = f_base
    for j in (6, 7): ps.cell(row=i, column=j).border = box
    ps.row_dimensions[i].height = 60
ps.freeze_panes = "B2"

# ---------------------------------------------------------------- RFQ por proveedor
SHEET = {"HYXION": "RFQ Hyxion", "HICON": "RFQ Hicon", "SNOOKER": "RFQ Snooker", "NINGBO HAWK": "RFQ Hawk", "GUANGDONG VOOMA": "RFQ Vooma",
         "GUANGDONG CANDOR": "RFQ Candor", "ARDA": "RFQ ARDA", "KANGAROO": "RFQ Kangaroo", "THOR INTERNATIONAL": "RFQ Thor Intl"}
for k in orden:
    fs = [f for f in filas if f["proveedor"] == k and (f.get("codigo_proveedor") or f.get("codigo_interno"))]
    if not fs: continue
    w = wb.create_sheet(SHEET.get(k, ("RFQ " + k.title())[:31]))
    v = provs.get(k, {})
    w["A1"] = "REQUEST FOR QUOTATION"; w["A1"].font = f_t
    meta = [("To", v.get("nombre_legal") or k), ("Attn.", v.get("contacto") or ""), ("From", "VICOMER S.A.S. (Ecuador) / VINTRAL S.A.S. (Colombia)"),
            ("RFQ No.", "RFQ-%s-%s" % (re.sub(r"[^A-Z]", "", k)[:6], HOY.strftime("%Y%m%d"))), ("Date", HOY.isoformat()),
            ("Incoterm / terms (last PI)", v.get("condiciones") or ""), ("Reply by", "")]
    for i, (a, b) in enumerate(meta, 3):
        w.cell(row=i, column=1, value=a).font = f_b; c = w.cell(row=i, column=2, value=b); c.font = f_base; c.alignment = wrap
        w.merge_cells(start_row=i, start_column=2, end_row=i, end_column=8)
    for i in (4, 9): w.cell(row=i, column=2).fill = fill_in
    hr = len(meta) + 4
    cols = ["Item", "Supplier model", "Factory code", "Description", "Our ref.", "HS code", "CBM / unit", "Last FOB USD (our records)",
            "Qty requested", "Target FOB USD", "Quoted FOB USD", "Amount USD", "MOQ", "Lead time (days)", "Remarks"]
    header(w, hr, cols, [6, 20, 16, 38, 14, 12, 9, 14, 11, 12, 12, 13, 8, 11, 30])
    for c in range(9, 11): w.cell(row=hr, column=c).fill = PatternFill("solid", fgColor="A15C00")
    for c in (11, 13, 14, 15): w.cell(row=hr, column=c).fill = PatternFill("solid", fgColor="1F7A4A")
    for n, f in enumerate(fs, 1):
        r = hr + n; kk = norm(f.get("codigo_interno"))
        q = (sug.get(k, {}).get(("EC", kk)) or 0) + (sug.get(k, {}).get(("CO", kk)) or 0)
        vals = [n, f.get("codigo_proveedor") or f.get("codigo_interno"), f.get("codigo_fabrica"), f.get("descripcion_proveedor"),
                f.get("codigo_interno") or "new model", f.get("partida_arancelaria"), f.get("cbm_unidad"), f.get("ultimo_fob_usd"),
                q or None, None, None, '=IF(AND(ISNUMBER(I{r}),ISNUMBER(K{r})),I{r}*K{r},"")'.format(r=r), None, None, None]
        for j, val in enumerate(vals, 1):
            c = w.cell(row=r, column=j, value=val); c.font = f_base; c.border = box; c.alignment = top
        w.cell(row=r, column=4).alignment = wrap
        w.cell(row=r, column=7).number_format = "0.000"; w.cell(row=r, column=8).number_format = "#,##0.00"; w.cell(row=r, column=8).font = f_in
        for j in (9, 10): w.cell(row=r, column=j).fill = fill_in
        w.cell(row=r, column=9).number_format = "#,##0"; w.cell(row=r, column=10).number_format = "#,##0.00"
        for j in (11, 13, 14, 15): w.cell(row=r, column=j).fill = fill_sup
        w.cell(row=r, column=11).number_format = "#,##0.00"; w.cell(row=r, column=12).number_format = "#,##0.00"
        if q: w.cell(row=r, column=9).comment = Comment("Precargado con la cantidad sugerida por el asistente esta quincena (EC + CO). Ajustar antes de enviar.", "VICOMER")
    last = hr + len(fs)
    tr = last + 1
    w.cell(row=tr, column=8, value="TOTAL").font = f_b
    w.cell(row=tr, column=9, value="=SUM(I%d:I%d)" % (hr + 1, last)).font = f_b
    w.cell(row=tr, column=12, value="=SUM(L%d:L%d)" % (hr + 1, last)).font = f_b
    w.cell(row=tr, column=9).number_format = "#,##0"; w.cell(row=tr, column=12).number_format = "#,##0.00"
    w.cell(row=tr + 1, column=9, value="=SUMPRODUCT(I%d:I%d,G%d:G%d)" % (hr + 1, last, hr + 1, last)).number_format = "#,##0.00"
    w.cell(row=tr + 1, column=8, value="CBM total").font = f_b
    nr = tr + 3
    for t in ["Please quote FOB unit prices in USD per model as listed (supplier model and factory code). Indicate MOQ, production lead time after deposit, "
              "packing (CBM and gross weight per unit) and any model change or replacement.",
              "Columns «Our ref.» and «Last FOB USD (our records)» are VICOMER internal references; delete them before sending if not needed."]:
        c = w.cell(row=nr, column=1, value=t); c.font = f_s; w.merge_cells(start_row=nr, start_column=1, end_row=nr, end_column=15); c.alignment = wrap
        w.row_dimensions[nr].height = 28; nr += 1
    w.freeze_panes = w.cell(row=hr + 1, column=3)

# ---------------------------------------------------------------- Revisar
rv = wb.create_sheet("Revisar")
header(rv, 1, ["Tipo", "Proveedor", "Código VICOMER", "Código proveedor", "Qué revisar"], [30, 18, 18, 26, 100])
rr = 2
def add(t, pv, ci, cp, q):
    global rr
    for j, val in enumerate([t, pv, ci, cp, q], 1):
        c = rv.cell(row=rr, column=j, value=val); c.font = f_base; c.alignment = wrap; c.border = box
    rr += 1
for f in filas:
    if f.get("confianza") in ("baja", "media"):
        add("Equivalencia de confianza " + f["confianza"], f["proveedor"], f.get("codigo_interno") or "(sin código)", f.get("codigo_proveedor"), f.get("nota") or "")
for n in H.get("notas", []):
    if re.search(r"revisar|no cuadra|Descripciones internas|BCMC2301|IG280", n, re.I): add("Nota de la lectura", "", "", "", n)
rv.freeze_panes = "A2"

out = ROOT / "Planificacion" / "salidas" / ("Homologacion_Referencias_Proveedores_%s.xlsx" % HOY.strftime("%Y%m%d"))
out.parent.mkdir(parents=True, exist_ok=True); wb.save(out); print(out)

#!/usr/bin/env python3
"""dp_odoo.py · Planificación de demanda — extracción SOLO LECTURA de Odoo principal.
Salida: data/dp/odoo_dp.json con stock por compañía, demanda mensual por SKU,
órdenes de compra (abiertas e históricas) y recepciones para medir lead time."""
import os, sys, json, xmlrpc.client, datetime
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); import odoo_proxy  # noqa
cfg = json.loads((ROOT/"odoo_config.json").read_text())
URL = os.environ.get("ODOO_URL") or cfg["url"]; DB = os.environ.get("ODOO_DB") or cfg["db"]
LOGIN = os.environ.get("ODOO_LOGIN") or cfg["login"]; KEY = os.environ["ODOO_APIKEY"]
uid = xmlrpc.client.ServerProxy(f"{URL}/xmlrpc/2/common").authenticate(DB, LOGIN, KEY, {})
M = xmlrpc.client.ServerProxy(f"{URL}/xmlrpc/2/object", allow_none=True)
CIAS = {2: "EC", 1: "CO", 3: "CR"}
def kw(model, method, args, opts=None, cids=None):
    o = dict(opts or {}); o["context"] = {"allowed_company_ids": cids or list(CIAS)}
    return M.execute_kw(DB, uid, KEY, model, method, args, o)
def sr(model, dom, fields, cids=None, step=2000):
    out, off = [], 0
    while True:
        r = kw(model, "search_read", [dom], {"fields": fields, "limit": step, "offset": off}, cids)
        out += r; off += step
        if len(r) < step: return out
m2o = lambda v: (v[0], v[1]) if isinstance(v, list) and v else (None, None)
OUT = {"generado": datetime.datetime.now().isoformat(timespec="seconds"), "cias": CIAS}

# 1) Stock real: quants internos por compañía
q = sr("stock.quant", [("location_id.usage", "=", "internal")],
       ["product_id", "company_id", "quantity", "reserved_quantity", "location_id"])
stock = {}
for r in q:
    pid, _ = m2o(r["product_id"]); cid, _ = m2o(r["company_id"])
    if cid not in CIAS or not pid: continue
    e = stock.setdefault(CIAS[cid], {}).setdefault(str(pid), {"q": 0, "res": 0, "loc": {}})
    e["q"] += r["quantity"] or 0; e["res"] += r["reserved_quantity"] or 0
    ln = m2o(r["location_id"])[1] or "?"
    l = e["loc"].setdefault(ln, {"q": 0, "res": 0})
    l["q"] += r["quantity"] or 0; l["res"] += r["reserved_quantity"] or 0
OUT["stock"] = stock; print("quants", len(q))

# 2) Demanda: facturas de venta publicadas por compañía, ids explícitos (regla l10n_ec)
dem = {}
for cid, cod in CIAS.items():
    movs = sr("account.move", [("move_type", "in", ["out_invoice", "out_refund"]), ("state", "=", "posted"),
              ("company_id", "=", cid), ("invoice_date", ">=", "2024-01-01")],
              ["id", "invoice_date", "move_type", "partner_id"], [cid])
    meta = {m["id"]: (str(m["invoice_date"])[:7], -1 if m["move_type"] == "out_refund" else 1,
                      m2o(m["partner_id"])[1] or "") for m in movs}
    ids = list(meta); agg = {}
    for k in range(0, len(ids), 200):
        recs = kw("account.move.line", "search_read", [[("move_id", "in", ids[k:k+200]), ("product_id", "!=", False)]],
                  {"fields": ["move_id", "product_id", "quantity", "price_subtotal", "display_type"]}, [cid])
        for r in recs:
            if r.get("display_type") not in (False, None, "", "product"): continue
            mid, _ = m2o(r["move_id"]); pid, _ = m2o(r["product_id"])
            if mid not in meta or not pid: continue
            mes, sg, cli = meta[mid]
            # Intercompañía (VICOMER↔VINTRAL↔CR) no es demanda del mercado: se guarda aparte
            ic = any(x in cli.upper() for x in ("VINTRAL", "VICOMER", "3-102-940094"))
            e = agg.setdefault(str(pid), {"u": {}, "v": {}, "cli": {}, "ic_u": {}})
            if ic:
                e["ic_u"][mes] = e["ic_u"].get(mes, 0) + (r["quantity"] or 0) * sg; continue
            e["u"][mes] = e["u"].get(mes, 0) + (r["quantity"] or 0) * sg
            e["v"][mes] = e["v"].get(mes, 0) + (r["price_subtotal"] or 0) * sg
            e["cli"][cli] = e["cli"].get(cli, 0) + (r["price_subtotal"] or 0) * sg
    dem[cod] = agg; print(cod, "facturas", len(movs), "skus", len(agg))
OUT["demanda"] = dem

# 3) Compras: todas las OC confirmadas con líneas
pos = sr("purchase.order", [("state", "in", ["purchase", "done"])],
         ["id", "name", "partner_id", "company_id", "date_order", "date_approve", "date_planned",
          "partner_ref", "origin", "state", "currency_id", "amount_untaxed"])
pol = sr("purchase.order.line", [("order_id.state", "in", ["purchase", "done"])],
         ["order_id", "product_id", "product_qty", "qty_received", "price_unit", "date_planned", "company_id"])
pk = sr("stock.picking", [("picking_type_code", "=", "incoming"), ("state", "=", "done")],
        ["id", "name", "origin", "date_done", "scheduled_date", "company_id", "partner_id", "purchase_id"])
OUT["po"] = pos; OUT["pol"] = pol; OUT["recepciones"] = pk
print("po", len(pos), "pol", len(pol), "recepciones", len(pk))

# 3b) Plantillas para órdenes sugeridas: TODAS las OC no canceladas (borrador, enviada, confirmada)
#     con los campos que definen "la forma" de una OC de importación, y sus líneas (precio FOB histórico).
po_ref = sr("purchase.order", [("state", "!=", "cancel")],
            ["id", "name", "state", "partner_id", "company_id", "date_order", "date_planned", "currency_id",
             "picking_type_id", "user_id", "fiscal_position_id", "incoterm_id", "payment_term_id",
             "partner_ref", "origin", "notes", "amount_untaxed", "order_line"])
pol_ref = sr("purchase.order.line", [("order_id.state", "!=", "cancel"), ("display_type", "=", False)],
             ["order_id", "product_id", "product_qty", "qty_received", "price_unit", "product_uom", "company_id", "name"])
OUT["po_ref"] = po_ref; OUT["pol_ref"] = pol_ref
print("po_ref", len(po_ref), "pol_ref", len(pol_ref))

# 3c) Facturas de proveedor con producto (FOB facturado: FacExt de importaciones). Solo lectura.
fmov = sr("account.move", [("move_type", "=", "in_invoice"), ("state", "!=", "cancel")],
          ["id", "name", "ref", "partner_id", "invoice_date", "currency_id", "company_id", "state"])
fmeta = {m["id"]: m for m in fmov}; fids = list(fmeta); fact = []
for k in range(0, len(fids), 200):
    for l in kw("account.move.line", "search_read", [[("move_id", "in", fids[k:k+200]), ("product_id", "!=", False)]],
                {"fields": ["move_id", "product_id", "quantity", "price_unit", "display_type"]}):
        if l.get("display_type") not in (False, None, "", "product"): continue
        m = fmeta[m2o(l["move_id"])[0]]
        fact.append({"pid": m2o(l["product_id"])[0], "precio": l["price_unit"], "qty": l["quantity"],
                     "moneda": m2o(m["currency_id"])[1], "partner_id": m2o(m["partner_id"])[0],
                     "proveedor": m2o(m["partner_id"])[1], "fecha": m["invoice_date"], "doc": m["ref"] or m["name"],
                     "company_id": m2o(m["company_id"])[0]})
OUT["fact_prov"] = fact; print("lineas factura proveedor", len(fact))

# 4) Maestro de productos involucrados
pids = set(int(p) for c in stock.values() for p in c) | set(int(p) for c in dem.values() for p in c) \
       | {m2o(l["product_id"])[0] for l in pol if l["product_id"]}
# + catálogo completo vendible (para detectar SKU sin stock que sí se vendían en Perseo)
cat_ids = kw("product.product", "search", [[("sale_ok", "=", True), ("active", "in", [True, False])]])
pids |= set(cat_ids)
pl = sorted(p for p in pids if p)
def leer(ids, fields, cids=None):
    """Lee por bloques; si un bloque tiene un registro restringido, lo parte en dos."""
    if not ids: return []
    try:
        return kw("product.product", "search_read", [[("id", "in", ids), ("active", "in", [True, False])]],
                  {"fields": fields}, cids)
    except xmlrpc.client.Fault:
        if len(ids) == 1: print("  restringido", ids[0]); return []
        h = len(ids)//2; return leer(ids[:h], fields, cids) + leer(ids[h:], fields, cids)
prods = []
for k in range(0, len(pl), 300):
    prods += leer(pl[k:k+300], ["default_code", "name", "display_name", "categ_id", "standard_price", "list_price",
                                "type", "active", "purchase_ok", "uom_id", "uom_po_id"])
OUT["productos"] = prods
# costo por compañía (standard_price depende de compañía)
costo = {}
for cid, cod in CIAS.items():
    r = []
    for k in range(0, len(pl), 300):
        r += leer(pl[k:k+300], ["standard_price"], [cid])
    costo[cod] = {str(x["id"]): x["standard_price"] for x in r}
OUT["costo"] = costo
try:
    OUT["supplierinfo"] = sr("product.supplierinfo", [], ["partner_id", "product_tmpl_id", "product_id", "delay", "min_qty", "price", "company_id"])
except Exception as e:
    OUT["supplierinfo"] = []; print("supplierinfo", e)
out = ROOT/"data"/"dp"/"odoo_dp.json"; out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(OUT, ensure_ascii=False, default=str)); print("LISTO", out, len(prods), "productos")

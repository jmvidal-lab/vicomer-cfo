#!/usr/bin/env python3
"""Comisiones canal Digital (Elizabeth Zeas) y base para el presupuesto Digital.

SOLO LECTURA sobre Odoo. Salida: data/comisiones_digital_<YYYY-MM>.json + CSV del detalle.

Regla de la base (vigente desde la liquidación de nov-2026 enviada por JM):
  - Facturas y notas de crédito PUBLICADAS de VICOMER S.A.S. (Ecuador) cuyo
    vendedor (invoice_user_id) es Elizabeth Zeas. Esto es lo que manda.
  - Sin IVA (price_subtotal), sin repuestos (categoría "Repuestos / ...") y sin
    Thor (el plan cubre solo HiHeat + iGlace). Lo excluido se reporta aparte.
  - La etiqueta de cliente "C. Digital" es solo observación: se listan las
    facturas cuyo cliente no la tiene, pero NO se excluyen.

Uso:
  python3 comisiones_digital.py                 # mes en curso, corte hoy
  python3 comisiones_digital.py 2026-12         # mes indicado
  python3 comisiones_digital.py 2026-12 --hist 6  # + histórico mensual 6 meses
"""
import csv, json, os, sys, datetime as dt
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import odoo_proxy  # noqa: F401  (enruta XML-RPC por el proxy de la nube)
import xmlrpc.client

VENDEDORA = "Elizabeth Zeas"
COMPANY_ID = 2            # VICOMER S.A.S.
TAG_DIGITAL = "C. Digital"
TRAMOS = [(1.50, 0.0125), (1.25, 0.0100), (1.00, 0.0075)]  # plan aprobado ago-2026


def conectar():
    cfg = json.load(open(ROOT / "odoo_config.json"))
    key = os.environ.get("ODOO_API_KEY") or open(os.path.expanduser("~/.odoo_apikey")).read().strip()
    uid = xmlrpc.client.ServerProxy(cfg["url"] + "/xmlrpc/2/common").authenticate(cfg["db"], cfg["login"], key, {})
    obj = xmlrpc.client.ServerProxy(cfg["url"] + "/xmlrpc/2/object", allow_none=True)
    return lambda mod, meth, *a, **k: obj.execute_kw(cfg["db"], uid, key, mod, meth, list(a), k)


def marca(nombre, categ):
    s = f"{nombre} {categ}".upper()
    if categ.upper().startswith("REPUESTOS"):
        return "REPUESTO"
    if "THOR" in s or categ.upper() == "ENCIMERA":
        return "THOR"
    if "HIHEAT" in s or "HI HEAT" in s or "CAFETERA" in s:
        return "HIHEAT"
    return "IGLACE/OTRO"   # hielo, vineras, dispensadores, exteriores, refrigeración


def tramo(cumpl):
    for umbral, pct in TRAMOS:
        if cumpl is not None and cumpl >= umbral:
            return pct
    return 0.0


def lineas(X, uid_v, desde, hasta):
    dom = [["move_id.invoice_user_id", "=", uid_v], ["move_id.state", "=", "posted"],
           ["move_id.company_id", "=", COMPANY_ID],
           ["move_id.move_type", "in", ["out_invoice", "out_refund"]],
           ["move_id.invoice_date", ">=", desde], ["move_id.invoice_date", "<", hasta],
           ["display_type", "=", "product"]]
    L = X("account.move.line", "search_read", dom,
          fields=["move_id", "date", "partner_id", "product_id", "name", "quantity", "price_subtotal"])
    pids = list({l["product_id"][0] for l in L if l["product_id"]})
    P = {p["id"]: p for p in X("product.product", "read", pids, fields=["name", "default_code", "categ_id"])} if pids else {}
    for l in L:
        p = P.get(l["product_id"][0]) if l["product_id"] else None
        l["categ"] = p["categ_id"][1] if p else ""
        l["sku"] = (p or {}).get("default_code") or ""
        l["marca"] = marca(p["name"] if p else l["name"], l["categ"])
    return L


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    hoy = dt.date.today()
    mes = args[0] if args else hoy.strftime("%Y-%m")
    y, m = map(int, mes.split("-"))
    ini = dt.date(y, m, 1)
    fin = dt.date(y + (m == 12), m % 12 + 1, 1)
    nhist = int(sys.argv[sys.argv.index("--hist") + 1]) if "--hist" in sys.argv else 0

    X = conectar()
    uid_v = X("res.users", "search", [["name", "=", VENDEDORA]])[0]
    tag = X("res.partner.category", "search", [["name", "=", TAG_DIGITAL]])
    tag_id = tag[0] if tag else None

    L = lineas(X, uid_v, ini.isoformat(), fin.isoformat())
    partners = list({l["partner_id"][0] for l in L if l["partner_id"]})
    con_tag = set(X("res.partner", "search", [["id", "in", partners], ["category_id", "in", [tag_id]]])) if tag_id and partners else set()

    base = sum(l["price_subtotal"] for l in L if l["marca"] in ("HIHEAT", "IGLACE/OTRO"))
    excl = defaultdict(float)
    for l in L:
        if l["marca"] in ("REPUESTO", "THOR"):
            excl[l["marca"]] += l["price_subtotal"]
    por_marca = defaultdict(float)
    for l in L:
        por_marca[l["marca"]] += l["price_subtotal"]

    sin_tag = defaultdict(float)
    for l in L:
        if l["partner_id"] and l["partner_id"][0] not in con_tag and l["marca"] in ("HIHEAT", "IGLACE/OTRO"):
            sin_tag[(l["move_id"][1], l["partner_id"][1])] += l["price_subtotal"]

    # pedidos confirmados del mes aún no facturados (venta que caerá al ajuste)
    so = X("sale.order", "search_read", [["user_id", "=", uid_v], ["company_id", "=", COMPANY_ID],
            ["state", "in", ["sale", "done"]], ["date_order", ">=", ini.isoformat()],
            ["date_order", "<", fin.isoformat()], ["invoice_status", "=", "to invoice"]],
           fields=["name", "partner_id", "amount_untaxed", "date_order"])

    hist = {}
    if nhist:
        d = ini
        for _ in range(nhist):
            d = (d.replace(day=1) - dt.timedelta(days=1)).replace(day=1)
            f = dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1)
            H = lineas(X, uid_v, d.isoformat(), f.isoformat())
            hist[d.strftime("%Y-%m")] = round(sum(l["price_subtotal"] for l in H if l["marca"] in ("HIHEAT", "IGLACE/OTRO")), 2)

    out = {
        "mes": mes, "corte": hoy.isoformat(), "vendedora": VENDEDORA, "odoo_user_id": uid_v,
        "base_comisionable": round(base, 2),
        "por_marca": {k: round(v, 2) for k, v in por_marca.items()},
        "excluido": {k: round(v, 2) for k, v in excl.items()},
        "n_facturas": len({l["move_id"][0] for l in L}),
        "obs_sin_tag_digital": [{"factura": k[0], "cliente": k[1], "monto": round(v, 2)} for k, v in sorted(sin_tag.items())],
        "pedidos_por_facturar": [{"pedido": o["name"], "cliente": o["partner_id"][1], "monto": o["amount_untaxed"], "fecha": o["date_order"][:10]} for o in so],
        "historico_base": hist,
        "tramos": [{"desde_cumplimiento": u, "pct": p} for u, p in sorted(TRAMOS)],
    }
    outdir = ROOT / "data"
    outdir.mkdir(exist_ok=True)
    jp = outdir / f"comisiones_digital_{mes}.json"
    jp.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    cp = outdir / f"ventas_Elizabeth_Zeas_{mes}.csv"
    with open(cp, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["fecha", "factura", "cliente", "sku", "producto", "categoria", "marca", "cantidad", "subtotal_sin_iva", "comisionable", "cliente_con_tag_digital"])
        for l in sorted(L, key=lambda r: (r["date"], r["move_id"][1])):
            w.writerow([l["date"], l["move_id"][1], l["partner_id"][1] if l["partner_id"] else "", l["sku"], l["name"].replace("\n", " ")[:80],
                        l["categ"], l["marca"], l["quantity"], round(l["price_subtotal"], 2),
                        "si" if l["marca"] in ("HIHEAT", "IGLACE/OTRO") else "no",
                        "si" if l["partner_id"] and l["partner_id"][0] in con_tag else "no"])
    print(json.dumps({k: out[k] for k in ("mes", "corte", "base_comisionable", "por_marca", "excluido", "n_facturas", "historico_base")}, ensure_ascii=False))
    print(f"JSON: {jp}\nCSV:  {cp}\nSin tag '{TAG_DIGITAL}': {len(out['obs_sin_tag_digital'])} facturas · Pedidos por facturar: {len(so)}")


if __name__ == "__main__":
    main()

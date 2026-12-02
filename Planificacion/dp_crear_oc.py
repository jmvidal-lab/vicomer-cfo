#!/usr/bin/env python3
"""dp_crear_oc.py · Crea en Odoo, EN BORRADOR, las órdenes de compra aprobadas en el Asistente de
Planificación de Demanda. Es la ÚNICA escritura en Odoo de Planificacion/ y la autorizó el Gerente
General el 2026-12-01 (ver CLAUDE.md §3). Todo lo demás sigue siendo solo lectura.

Entrada : data/dp/ordenes/*.json   (colección "ordenes" del asistente, bajada con ArtifactData)
Salida  : data/dp/ordenes_resultado.json  [{doc_id, estado, odoo_id, odoo_po, total, error}]

Salvaguardas (no negociables):
- Solo `purchase.order.create` con `state` por defecto (borrador). Nunca button_confirm, write, unlink
  ni action_post. Una orden existente no se toca.
- Solo procesa documentos con estado "aprobada" y aprobado_por presente.
- Idempotente: cada OC lleva en notas la marca [PLAN-DEM:<doc_id>]. Si ya existe una OC con esa marca,
  no se crea otra; se informa la existente.
- Solo compañías VICOMER (2) y VINTRAL (1). Proveedor, productos y plantilla se validan contra Odoo.
- Tope por orden: USD 400.000 (DP_TOPE_OC). Cantidades enteras > 0, precio > 0.
- Sin DP_CREAR_OC=1 corre en seco: valida y muestra lo que crearía, sin escribir.
"""
import os, sys, json, re, datetime, xmlrpc.client
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); import odoo_proxy  # noqa
D = ROOT / "data" / "dp"
REAL = os.environ.get("DP_CREAR_OC") == "1"
TOPE = float(os.environ.get("DP_TOPE_OC", "400000"))
CIAS_OK = {1, 2}

cfg = json.loads((ROOT / "odoo_config.json").read_text())
URL = os.environ.get("ODOO_URL") or cfg["url"]; DB = os.environ.get("ODOO_DB") or cfg["db"]
LOGIN = os.environ.get("ODOO_LOGIN") or cfg["login"]; KEY = os.environ["ODOO_APIKEY"]
uid = xmlrpc.client.ServerProxy(f"{URL}/xmlrpc/2/common").authenticate(DB, LOGIN, KEY, {})
M = xmlrpc.client.ServerProxy(f"{URL}/xmlrpc/2/object", allow_none=True)


def kw(model, method, args, opts=None, cid=None):
    if method not in ("search_read", "read", "search", "search_count", "fields_get", "check_access_rights", "create"):
        raise RuntimeError("método no permitido: " + method)          # cinturón de seguridad
    if method == "create" and model != "purchase.order":
        raise RuntimeError("create solo en purchase.order")
    o = dict(opts or {}); ctx = {"allowed_company_ids": [cid] if cid else [2, 1]}
    if cid: ctx["company_id"] = cid
    o["context"] = ctx
    return M.execute_kw(DB, uid, KEY, model, method, args, o)


def id_de(v):
    return v[0] if isinstance(v, list) and v else (v if isinstance(v, int) else None)


def procesar(doc_id, d):
    tag = "[PLAN-DEM:%s]" % doc_id
    cid = int(d.get("company_id") or 0)
    if cid not in CIAS_OK: return {"estado": "error", "error": "Compañía no permitida: %s" % cid}
    if d.get("estado") != "aprobada" or not d.get("aprobado_por"):
        return None
    prev = kw("purchase.order", "search_read", [[("notes", "ilike", tag)]], {"fields": ["id", "name", "state", "amount_untaxed"]}, cid)
    if prev:
        p = prev[0]
        return {"estado": "creada", "odoo_id": p["id"], "odoo_po": p["name"], "total": p["amount_untaxed"],
                "nota": "Ya existía con la marca %s; no se creó otra." % tag}
    partner = kw("res.partner", "search_read", [[("id", "=", int(d["partner_id"]))]], {"fields": ["id", "name"]}, cid)
    if not partner: return {"estado": "error", "error": "Proveedor %s no existe en Odoo." % d["partner_id"]}
    lineas = [l for l in d.get("lineas", []) if l.get("incluir", True)]
    if not lineas: return {"estado": "error", "error": "La orden no tiene líneas."}
    notas_l = [l for l in lineas if l.get("nota")]           # producto sin ficha en Odoo → línea de nota
    lineas = [l for l in lineas if not l.get("nota")]
    if not lineas: return {"estado": "error", "error": "La orden solo tiene notas: necesita al menos un producto con ficha."}
    pids = sorted({int(l["product_id"]) for l in lineas})
    prods = {p["id"]: p for p in kw("product.product", "search_read", [[("id", "in", pids)]],
                                    {"fields": ["id", "display_name", "purchase_ok", "uom_id", "uom_po_id", "default_code"]}, cid)}
    t = d.get("plantilla") or {}
    plan = (d.get("date_planned") or (datetime.date.today() + datetime.timedelta(days=90)).isoformat())[:10] + " 12:00:00"
    ol, total, errs = [], 0.0, []
    for l in lineas:
        p = prods.get(int(l["product_id"]))
        q = float(l.get("qty") or 0); pr = float(l.get("precio") or 0)
        if not p: errs.append("%s: producto no existe" % l.get("cod")); continue
        if not p.get("purchase_ok", True): errs.append("%s: no se puede comprar" % l.get("cod")); continue
        if q <= 0 or q != int(q): errs.append("%s: cantidad inválida (%s)" % (l.get("cod"), q)); continue
        if pr <= 0: errs.append("%s: falta precio" % l.get("cod")); continue
        total += q * pr
        ol.append((0, 0, {"product_id": p["id"], "name": p["display_name"], "product_qty": q, "price_unit": pr,
                          "product_uom": id_de(p.get("uom_po_id")) or id_de(p.get("uom_id")),
                          "date_planned": plan, "taxes_id": [(6, 0, [])]}))
    for n in notas_l:
        txt = str(n.get("texto") or "").strip()[:300]
        q = float(n.get("qty") or 0); pr = float(n.get("precio") or 0)
        if not txt or q <= 0: errs.append("nota sin texto o sin cantidad"); continue
        total += q * pr
        ol.append((0, 0, {"display_type": "line_note", "product_qty": 0,   # Odoo exige cantidad aun en notas
                          "name": "PRODUCTO SIN FICHA EN ODOO — crear la ficha y reemplazar esta nota antes de confirmar: "
                                  "%s · %s uds · FOB %.2f · subtotal %.2f" % (txt, int(q), pr, q * pr)}))
    if errs: return {"estado": "error", "error": "; ".join(errs)}
    if total > TOPE: return {"estado": "error", "error": "Total %.2f supera el tope de %.0f por orden." % (total, TOPE)}
    nota_base = (t.get("notes_base") or "").strip()
    quien = d.get("aprobado_por_nombre") or d.get("aprobado_por")
    aviso = ("<p><b>%d línea(s) de producto sin ficha en Odoo</b> van como nota: el total de la OC no las incluye.</p>" % len(notas_l)) if notas_l else ""
    notas = ("<p>%s</p>" % nota_base if nota_base else "") + aviso + \
            "<p>Orden sugerida por el Asistente de Planificación de Demanda (quincena %s, política %s). " \
            "Aprobada en el asistente por %s el %s. Borrador: revisar contra la PI antes de confirmar.</p><p>%s</p>" % (
                d.get("quincena"), "plan 8 meses" if d.get("politica") == "8m" else "estadística", quien,
                (d.get("aprobado_en") or "")[:16].replace("T", " "), tag)
    vals = {"partner_id": int(d["partner_id"]), "company_id": cid, "date_order": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "date_planned": plan, "notes": notas, "order_line": ol}
    for f in ("currency_id", "picking_type_id", "user_id", "fiscal_position_id", "incoterm_id", "payment_term_id"):
        v = id_de(t.get(f))
        if v: vals[f] = v
    if d.get("partner_ref"): vals["partner_ref"] = str(d["partner_ref"])[:60]
    if not REAL:
        print("EN SECO", doc_id, json.dumps({k: v for k, v in vals.items() if k != "order_line"}, default=str), len(ol), "líneas", round(total, 2))
        return {"estado": "seco", "total": round(total, 2), "nota": "Validada; no se creó (falta DP_CREAR_OC=1)."}
    new_id = kw("purchase.order", "create", [vals], None, cid)
    r = kw("purchase.order", "read", [[new_id]], {"fields": ["name", "state", "amount_untaxed", "currency_id"]}, cid)[0]
    if r["state"] != "draft":
        return {"estado": "error", "odoo_id": new_id, "odoo_po": r["name"], "error": "Quedó en estado %s, no borrador: revisar." % r["state"]}
    return {"estado": "creada", "odoo_id": new_id, "odoo_po": r["name"], "total": r["amount_untaxed"]}


def main():
    carpeta = D / "ordenes"
    res = []
    for f in sorted(carpeta.glob("*.json")) if carpeta.exists() else []:
        d = json.loads(f.read_text()); d = d.get("data", d)
        try:
            r = procesar(f.stem, d)
        except Exception as e:
            r = {"estado": "error", "error": "%s: %s" % (type(e).__name__, str(e)[:300])}
        if r is None: continue
        r["doc_id"] = f.stem; r["procesado_en"] = datetime.datetime.now().isoformat(timespec="seconds"); res.append(r)
        print(f.stem, "→", r.get("estado"), r.get("odoo_po") or "", r.get("error") or r.get("nota") or "")
    (D / "ordenes_resultado.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(len(res), "órdenes procesadas", "(REAL)" if REAL else "(EN SECO)")


if __name__ == "__main__":
    main()

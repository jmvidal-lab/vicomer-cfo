#!/usr/bin/env python3
"""dp_propuestas.py · Órdenes de compra sugeridas por proveedor, con la "forma" de las OC de
importación que ya existen en Odoo. Lo llama dp_modelo.py; no toca Odoo.

Para cada país (EC, CO) y cada SKU que hay que pedir en esta quincena o la próxima:
- Proveedor = el de la OC más reciente (cualquier estado salvo cancelada) que trajo ese producto a
  esa compañía; si nunca se compró en esa compañía, el de cualquier compañía; si no, el proveedor
  por defecto de su familia (DEFAULT_PARTNER).
- Precio = último precio unitario de ese producto con ese proveedor en una OC en USD (FOB histórico).
  Sin precio histórico la línea sale con precio 0 y marcada "precio por confirmar".
- Plantilla de cabecera, campo por campo: el valor más reciente no vacío entre las OC de esa
  compañía con ese proveedor; si ese proveedor nunca tuvo el campo, el valor más frecuente entre las
  OC de importación de la compañía. Así se copia lo que Compras ya hace (recepción, comprador,
  régimen fiscal, incoterm, condiciones de pago en notas).
"""
import collections, datetime, re

CIA = {"EC": 2, "CO": 1, "CR": 3}
# Familia del asistente → res.partner de Odoo (ids leídos de las OC existentes el 2026-12-01)
DEFAULT_PARTNER = {"THOR Kitchen (Hyxion)": 525, "iGlace (Hicon / Candor)": 6613,
                   "Cafeteras (Ningbo Hawk / Vibrossi)": 6695, "Hornos pizza (Vooma)": 6711}
norm_c = lambda s: re.sub(r"[\s\-_\.]", "", (s or "").upper())
INTERCO = re.compile(r"VINTRAL|VICOMER|3-102-940094", re.I)   # traslados entre compañías: van por Rebalanceo
CAMPOS = ["currency_id", "picking_type_id", "user_id", "fiscal_position_id", "incoterm_id", "payment_term_id"]
URG_OK = ("atrasada", "esta quincena", "próxima quincena")
m2o = lambda v: (v[0], v[1]) if isinstance(v, list) and v else (None, None)
strip_html = lambda s: re.sub(r"<[^>]+>", " ", s or "").strip()


import json as _json
from pathlib import Path as _Path
_OVR = _Path(__file__).resolve().parent / "parametros" / "proveedor_sku.json"
PROVEEDOR_SKU = {k: v for k, v in (_json.loads(_OVR.read_text()) if _OVR.exists() else {}).items() if not k.startswith("_")}


# Precio FOB de referencia, en este orden: (1) OC viva (borrador/enviada, nace de la PI); (2) factura de
# proveedor en USD (FacExt de la importación); (3) documento de Drive (PI / factura comercial / costeo,
# parametros/fob_referencia.json); (4) OC confirmada, marcada "verificar" porque puede estar registrada al
# recibir con costo puesto en bodega. Siempre del mismo proveedor: no se mezclan precios entre proveedores.
_FOBR = _Path(__file__).resolve().parent / "parametros" / "fob_referencia.json"
FOB_DRIVE = _json.loads(_FOBR.read_text()) if _FOBR.exists() else {}
_FACT = {}


def _init_fact(O):
    _FACT.clear()
    for f in O.get("fact_prov", []):
        if f["moneda"] != "USD" or not f["precio"] or INTERCO.search(f.get("proveedor") or ""): continue
        k = (f["pid"], f["partner_id"]); cur = _FACT.get(k)
        if not cur or (f["fecha"] or "") > (cur["fecha"] or ""): _FACT[k] = f


def precio_fob(pid, partner_id, h, cod=None):
    cand = [e for e in h if e[1][0] == partner_id and e[3] == "USD" and e[2]]
    viva = [e for e in cand if e[5] in ("draft", "sent")]
    if viva: return round(viva[0][2], 2), viva[0][4]
    f = _FACT.get((pid, partner_id))
    if f: return round(f["precio"], 2), "Factura %s (%s)" % (f["doc"], f["fecha"])
    dr = (FOB_DRIVE.get("por_sku") or {}).get("%s|%s" % (cod, partner_id)) if cod else None
    if dr: return round(dr["fob_usd"], 2), "Drive: %s (%s)" % (dr["documento"], dr.get("fecha_doc") or "s/f")
    if cand: return round(cand[0][2], 2), cand[0][4] + " · verificar: OC confirmada, puede incluir costos"
    return None, None


def construir(O, paises_out, odoo_by_norm, hoy, quincena):
    _init_fact(O)
    prods = {p["id"]: p for p in O["productos"]}
    po = {p["id"]: p for p in O.get("po_ref", [])}
    lines = O.get("pol_ref", [])
    # historial: (company, product) → [(date, partner, price, currency, po_name)]
    hist = collections.defaultdict(list)
    for l in lines:
        o = po.get(m2o(l["order_id"])[0]); pid = m2o(l["product_id"])[0]
        if not o or not pid: continue
        hist[(m2o(o["company_id"])[0], pid)].append((o["date_order"], m2o(o["partner_id"]), l["price_unit"],
                                                     m2o(o["currency_id"])[1], o["name"], o["state"]))
    for v in hist.values(): v.sort(reverse=True)

    def plantilla(cid, partner_id):
        # Orden de preferencia: OC de importación vivas (borrador/enviada, nacen de una PI) y luego el resto
        mine = [o for o in po.values() if m2o(o["company_id"])[0] == cid and m2o(o["partner_id"])[0] == partner_id]
        mine.sort(key=lambda o: (o["state"] in ("draft", "sent"), o["date_order"]), reverse=True)
        cia = [o for o in po.values() if m2o(o["company_id"])[0] == cid and not INTERCO.search(m2o(o["partner_id"])[1] or "")]
        t, src, avisos = {}, {}, []
        for f in CAMPOS:
            val = next((o[f] for o in mine if o.get(f)), None)
            if val: src[f] = "OC %s" % next(o["name"] for o in mine if o.get(f))
            else:
                c = collections.Counter(tuple(o[f]) for o in cia if o.get(f))
                val = list(c.most_common(1)[0][0]) if c else None
                if val: src[f] = "más frecuente en la compañía"
            t[f] = val
        # Régimen fiscal: el que usa la compañía para sus importaciones (mayoría), no un caso aislado
        c = collections.Counter(tuple(o["fiscal_position_id"]) for o in cia if o.get("fiscal_position_id"))
        if c:
            mayor = list(c.most_common(1)[0][0])
            if t["fiscal_position_id"] and t["fiscal_position_id"][0] != mayor[0]:
                avisos.append("Este proveedor tiene una OC con «%s»; se usa «%s», como el resto de importaciones de la compañía."
                              % (t["fiscal_position_id"][1], mayor[1]))
            t["fiscal_position_id"] = mayor; src["fiscal_position_id"] = "régimen de las importaciones de la compañía"
        nota = next((strip_html(o["notes"]) for o in mine if strip_html(o.get("notes"))), "")
        t["notes_base"] = nota
        t["ref"] = [o["name"] + " (" + o["state"] + ")" for o in mine[:4]]
        t["src"] = src; t["avisos"] = avisos
        return t

    props = []
    for pais in ("EC", "CO"):
        cid = CIA[pais]
        g = collections.defaultdict(list)
        for x in paises_out[pais]["items"]:
            if x["urg"] not in URG_OK: continue
            pid = int(x["pid"]) if x.get("pid") else (int(odoo_by_norm[x["k"]]) if x["k"] in odoo_by_norm else None)
            if not pid: continue    # "no comprable" en Odoo no se excluye: va marcado y viaja como nota (ver construir)
            todos = sorted([e for (c2, p2), v in hist.items() if p2 == pid for e in v], reverse=True)
            ext = [e for e in todos if not INTERCO.search(e[1][1] or "")]
            local = [e for e in ext if any(e is z for z in hist.get((cid, pid), []))]
            partner_id = (local or ext)[0][1][0] if (local or ext) else DEFAULT_PARTNER.get(x["prov"])
            if x["k"] in PROVEEDOR_SKU: partner_id = int(PROVEEDOR_SKU[x["k"]])     # confirmado por el GG
            if not partner_id: continue
            g[partner_id].append((x, pid, ext))
        for partner_id, xs in g.items():
            t = plantilla(cid, partner_id)
            partner_name = next((m2o(o["partner_id"])[1] for o in po.values() if m2o(o["partner_id"])[0] == partner_id), str(partner_id))
            lineas = []
            for x, pid, h in xs:
                # FOB: primero OC vivas (nacen de la PI); una OC confirmada puede estar registrada al recibir
                # con costo puesto en bodega, así que su precio sale marcado para verificar.
                precio, fuente = precio_fob(pid, partner_id, h, x["k"])
                p = prods.get(pid, {})
                rebal = (x.get("rebal") or {}).get("uds", 0)
                lineas.append({"k": x["k"], "cod": x["cod"], "product_id": pid,
                               "descripcion": p.get("display_name") or "[%s] %s" % (x["cod"], p.get("name", "")),
                               "uom_id": m2o(p.get("uom_po_id") or p.get("uom_id"))[0],
                               "uom": m2o(p.get("uom_po_id") or p.get("uom_id"))[1],
                               "clase": x["clase"], "urg": x["urg"], "dias_limite": x["dias_limite"],
                               "qty_est": max(0, x["qty"] - rebal), "qty_8m": max(0, x["qty_8m"] - rebal), "rebal": rebal,
                               "stock": x["stock"], "transito": x["transito"], "base": x["base"],
                               "precio": precio, "precio_fuente": fuente,
                               "no_comprable": p.get("purchase_ok") is False})
            lineas.sort(key=lambda l: (l["dias_limite"] if l["dias_limite"] is not None else 9999))
            abiertas = [o for o in po.values() if m2o(o["company_id"])[0] == cid and m2o(o["partner_id"])[0] == partner_id
                        and o["state"] in ("draft", "sent")]
            ab_pids = {}
            for l in lines:
                o = po.get(m2o(l["order_id"])[0])
                if o in abiertas and m2o(l["product_id"])[0]:
                    ab_pids.setdefault(m2o(l["product_id"])[0], []).append("%s: %d" % (o["name"], l["product_qty"]))
            for l in lineas:
                l["en_borrador"] = ab_pids.get(l["product_id"], [])
            lt = xs[0][0]["lt"]
            moneda = (t.get("currency_id") or [None, "USD"])[1]
            props.append({"id": "%s-%d-%s" % (pais, partner_id, quincena), "pais": pais, "company_id": cid, "moneda": moneda,
                          "partner_id": partner_id, "partner": partner_name, "familia": xs[0][0]["prov"],
                          "lt": lt, "date_planned": (hoy + datetime.timedelta(days=lt)).isoformat(),
                          "plantilla": t, "lineas": lineas,
                          "borradores_abiertos": [{"name": o["name"], "state": o["state"], "total": o["amount_untaxed"],
                                                   "fecha": o["date_order"][:10]} for o in abiertas]})
    props.sort(key=lambda p: (p["pais"], -sum(l["qty_est"] * (l["precio"] or 0) for l in p["lineas"])))
    return props


def catalogo(O, cias=(1, 2)):
    """Productos comprables para agregar a mano en una orden: todo lo que tiene ficha en Odoo con
    purchase_ok, salvo repuestos (-F-C/E/M-) y servicios. Precio = último FOB por proveedor (USD; OC
    vivas primero) para precargar la línea."""
    po = {p["id"]: p for p in O.get("po_ref", [])}
    precios = collections.defaultdict(dict)       # pid → {partner_id: (precio, viva, fecha, oc)}
    for l in O.get("pol_ref", []):
        o = po.get(m2o(l["order_id"])[0]); pid = m2o(l["product_id"])[0]
        if not o or not pid or m2o(o["currency_id"])[1] != "USD" or not l.get("price_unit"): continue
        part = m2o(o["partner_id"])
        if INTERCO.search(part[1] or ""): continue
        viva = o["state"] in ("draft", "sent")
        cur = precios[pid].get(part[0])
        cand = (round(l["price_unit"], 2), viva, o["date_order"], o["name"])
        if not cur or (viva, o["date_order"]) > (cur[1], cur[2]): precios[pid][part[0]] = cand
    _init_fact(O)
    # Completa con factura de proveedor y Drive donde no hay OC viva de ese proveedor (misma cadena que precio_fob)
    for (pid, part), f in _FACT.items():
        cur = precios[pid].get(part)
        if not cur or not cur[1]: precios[pid][part] = (round(f["precio"], 2), True, f["fecha"] or "", "Factura " + f["doc"])
    codpid = {norm_c(p.get("default_code")): p["id"] for p in O["productos"] if p.get("default_code")}
    for key, v in (FOB_DRIVE.get("por_sku") or {}).items():
        pid = codpid.get(v["sku"]); part = int(v["partner_id"])
        if not pid: continue
        cur = precios[pid].get(part)
        if not cur or (not cur[1] and not str(cur[3]).startswith("Factura")):
            precios[pid][part] = (round(v["fob_usd"], 2), True, v.get("fecha_doc") or "", "Drive: " + v["documento"])
    out = []
    for p in O["productos"]:
        cod = p.get("default_code") or ""
        if not cod or re.search(r"-F-[CEM]-\d", cod): continue
        if re.search(r"Repuestos|SERVICIOS|Otros Cargos|Expenses", (p.get("categ_id") or [0, ""])[1] or "", re.I): continue
        out.append({"id": p["id"], "cod": cod, "nombre": (p.get("name") or "")[:80], "no_comprable": p.get("purchase_ok") is False,
                    "desc": p.get("display_name") or "[%s] %s" % (cod, p.get("name", "")),
                    "uom": m2o(p.get("uom_po_id") or p.get("uom_id"))[1],
                    "precios": {str(k): {"p": v[0], "oc": v[3] + ("" if v[1] else " · verificar")} for k, v in precios.get(p["id"], {}).items()}})
    out.sort(key=lambda x: x["cod"])
    return out

#!/usr/bin/env python3
"""dp_resumen.py · Arma el correo de la quincena desde data/dp/plan.json → data/dp/resumen.html
(cuerpo HTML para el conector Gmail) y data/dp/resumen.txt (texto plano / bitácora)."""
import json, html
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
P = json.loads((ROOT / "data" / "dp" / "plan.json").read_text())
URL = "https://claude.ai/artifact/XWfQhARhVXdEbwSk7eR7Wj"
NOM = {"EC": "Ecuador", "CO": "Colombia", "CR": "Costa Rica"}
MES = ["ene","feb","mar","abr","may","jun","jul","ago","sep","oct","nov","dic"]
fd = lambda s: "%d-%s-%s" % (int(s[8:10]), MES[int(s[5:7]) - 1], s[2:4]) if s else "—"
def money(v, m):
    if m == "COP": return "COP %s M" % format(round(v / 1e6, 1), ",").replace(",", ".")
    return "USD " + format(round(v), ",").replace(",", ".")
e = html.escape
q0 = P["meta"]["quincenas"][0]; q1 = P["meta"]["quincenas"][1]
H = ['<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#14212e;max-width:760px">',
     '<h2 style="margin:0 0 4px">Planificación de demanda · quincena del %s</h2>' % fd(q0),
     '<p style="color:#5a6876;margin:0 0 14px">Datos de Odoo al %s. Próxima revisión: %s. <a href="%s">Abrir el asistente</a> para marcar cada OC como colocada, transferida o descartada.</p>' % (fd(P["meta"]["hoy"]), fd(q1), URL)]
T = ["PLANIFICACIÓN DE DEMANDA · quincena del %s (datos al %s)" % (fd(q0), fd(P["meta"]["hoy"])), URL, ""]
for pais in ("EC", "CO", "CR"):
    b = P["paises"][pais]; m = b["moneda"]; it = b["items"]
    ahora = [x for x in it if x["urg"] in ("atrasada", "esta quincena")]
    prox = [x for x in it if x["urg"] == "próxima quincena"]
    quieb = [x for x in it if x["salud"] == "quiebre" and x["politica"] in ("reponer", "reponer con cautela")]
    uv = lambda x: x["valor_oc"] / x["qty"] if x["qty"] else x["costo_u"]
    val = sum(x["qty"] * uv(x) for x in ahora)
    H.append('<h3 style="margin:18px 0 6px;border-bottom:2px solid #14212e">%s</h3>' % NOM[pais])
    resumen = "%d OC por colocar ya (%s al costo) · %d en la próxima quincena · %d quiebres activos (venta perdida ≈ %s/mes)" % (
        len(ahora), money(val, m), len(prox), len(quieb), money(sum(x["venta_perdida_mes"] for x in quieb), m))
    H.append('<p style="margin:0 0 8px">%s</p>' % e(resumen)); T += [NOM[pais].upper(), resumen]
    if ahora:
        g = {}
        for x in ahora: g.setdefault(x["prov"], []).append(x)
        for prov, xs in sorted(g.items(), key=lambda kv: -sum(x["qty"] * uv(x) for x in kv[1])):
            v = sum(x["qty"] * uv(x) for x in xs)
            H.append('<p style="margin:10px 0 4px"><b>%s</b> · lead time %d d · %d uds · %s</p>' % (e(prov), xs[0]["lt"], sum(x["qty"] for x in xs), money(v, m)))
            H.append('<table style="border-collapse:collapse;font-size:13px;width:100%"><tr style="color:#5a6876;text-align:left"><th>SKU</th><th>Clase</th><th style="text-align:right">Stock</th><th style="text-align:right">Venta/mes</th><th style="text-align:right">En camino</th><th style="text-align:right">Pedir</th><th>Estado</th></tr>')
            T.append("  %s · lead time %d d · %s" % (prov, xs[0]["lt"], money(v, m)))
            for x in xs[:25]:
                est = ("atrasada %d d" % -x["dias_limite"]) if x["dias_limite"] < 0 else "límite " + fd(x["fecha_limite"])
                reb = (" (−%d desde %s)" % (x["rebal"]["uds"], x["rebal"]["de"])) if x.get("rebal") else ""
                cam = ("%d · llega %s%s" % (x["transito"], fd(x["eta"]), (" (%d d sin stock)" % x["sin_stock_antes_eta_d"]) if x.get("sin_stock_antes_eta_d") else "")) if x["transito"] else "—"
                H.append('<tr style="border-top:1px solid #d3dae1"><td><b>%s</b> <span style="color:#5a6876">%s</span></td><td>%s</td><td style="text-align:right">%d</td><td style="text-align:right">%.1f</td><td style="text-align:right">%s</td><td style="text-align:right"><b>%d</b>%s</td><td>%s</td></tr>' % (
                    e(x["cod"]), e(x["nombre"][:38]), x["clase"], x["stock"], x["base"], e(cam), x["qty"], e(reb), est))
                T.append("    %-14s %-3s stock %4d  venta %.1f/mes  en camino %s  pedir %3d%s  %s" % (x["cod"], x["clase"], x["stock"], x["base"], cam, x["qty"], reb, est))
            H.append("</table>")
    reb = [r for r in P.get("rebal", []) if r["a"] == pais]
    if reb:
        H.append('<p style="margin:10px 0 4px"><b>Mover antes de comprar</b> (%d SKU, %d uds desde %s; el traslado paga aranceles otra vez, ≈ 15–20 %%): %s</p>' % (
            len(reb), sum(r["uds"] for r in reb), NOM[reb[0]["de"]], e(", ".join("%s %d" % (r["cod"], r["uds"]) for r in reb[:12]))))
        T.append("  Rebalanceo: " + ", ".join("%s %d desde %s" % (r["cod"], r["uds"], r["de"]) for r in reb))
    tarde = [x for x in it if x.get("sin_stock_antes_eta_d")]
    if tarde:
        H.append('<p style="margin:8px 0;color:#b42318"><b>Llega tarde</b> (se agota antes de la ETA): %s</p>' % e(", ".join("%s %d d (llega %s)" % (x["cod"], x["sin_stock_antes_eta_d"], fd(x["eta"])) for x in tarde)))
        T.append("  Llega tarde: " + ", ".join("%s %d d" % (x["cod"], x["sin_stock_antes_eta_d"]) for x in tarde))
    sd = [x for x in P.get("sin_detalle", []) if x["pais"] == pais]
    if sd:
        H.append('<p style="margin:8px 0;color:#a15c00">Importaciones abiertas sin contenido por SKU (el tránsito puede estar corto): %s. Cargar en la pestaña Importaciones.</p>' % e(", ".join(x["id"] for x in sd)))
        T.append("  Sin contenido por SKU: " + ", ".join(x["id"] for x in sd))
    T.append("")
for c in (P.get("control") or {}).get("consistencia", []):
    H.append('<p style="margin:4px 0;color:#5b3fa3">Registro: %s</p>' % e(c)); T.append("Registro: " + c)
H.append('<p style="color:#5a6876;font-size:12px;margin-top:18px">Cantidad sugerida = nivel objetivo (lead time + 15 días + stock de seguridad por clase ABC-XYZ) − stock disponible − tránsito. Lead time Hyxion 89 días (p90 100), medido en Drive. Generado automáticamente; Odoo es solo lectura.</p></div>')
(ROOT / "data" / "dp" / "resumen.html").write_text("\n".join(H)); (ROOT / "data" / "dp" / "resumen.txt").write_text("\n".join(T))
print("\n".join(T))

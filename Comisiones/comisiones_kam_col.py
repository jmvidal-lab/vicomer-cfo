#!/usr/bin/env python3
"""
Liquidación mensual de comisiones del KAM Colombia (VINTRAL), con corte el día 28.

Lee Odoo en SOLO LECTURA (search_read). Nunca escribe.
Reglas en Comisiones/comisiones_kam_col_reglas.json.

Uso:
    python3 Comisiones/comisiones_kam_col.py                 # corte = hoy (Bogotá) si es día 28
    python3 Comisiones/comisiones_kam_col.py --corte 2026-11-28
Salidas (data/ está en .gitignore):
    data/comisiones_kam_col_<corte>.json
    data/comisiones_kam_col_<corte>.html   (cuerpo del correo)

Lógica:
  * Período = día siguiente al corte anterior .. día 28 del mes (el primero arranca en
    `inicio_primer_periodo`).
  * Base = facturas y notas de crédito publicadas de VINTRAL en el período, sin IVA
    (amount_untaxed_signed), solo clientes empresa (commercial partner is_company).
  * Cumplimiento = base / meta del mes → tasa por tramo, aplicada a toda la base.
  * Pago del período = 30% de la comisión del período
                     + 70% de la comisión de cada factura (desde `inicio_regla_30_70`)
                       cuyo cobro total quedó registrado dentro del período,
                       a la tasa del período en que se facturó.
"""
import argparse
import datetime as dt
import html
import json
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import odoo_proxy  # noqa: F401,E402  (enruta XML-RPC por el proxy de la nube)
import odoo_ventas as ov  # noqa: E402

REGLAS = json.loads((Path(__file__).with_name("comisiones_kam_col_reglas.json")).read_text(encoding="utf-8"))
D = dt.date
# Odoo no siempre marca is_company (p. ej. USA ELECTRODOMESTICOS SAS); se usa también la razón social.
RX_EMPRESA = re.compile(r"\b(S\.?\s?A\.?\s?S\.?|S\.\s?A\.?|LTDA\.?|S\.?\s?EN\s?C\.?|INC\.?|LLC|CORP\.?)\s*$", re.I)


def fmt(n):
    return f"{n:,.0f}".replace(",", ".")


def pct(x):
    return f"{x*100:,.1f}%".replace(".", ",")


# ---------------------------------------------------------------- períodos
def corte_de(fecha: D) -> D:
    return D(fecha.year, fecha.month, REGLAS["dia_corte"])


def corte_anterior(corte: D) -> D:
    y, m = (corte.year, corte.month - 1) if corte.month > 1 else (corte.year - 1, 12)
    return D(y, m, REGLAS["dia_corte"])


def periodo(corte: D):
    inicio_primero = D.fromisoformat(REGLAS["inicio_primer_periodo"])
    ini = corte_anterior(corte) + dt.timedelta(days=1)
    if ini < inicio_primero <= corte:
        ini = inicio_primero
    return ini, corte


def tramo(cumpl):
    for t in REGLAS["tramos"]:
        if cumpl >= t["desde"] and (t["hasta"] is None or cumpl < t["hasta"]):
            return t
    return None


# ---------------------------------------------------------------- Odoo
class Fuente:
    def __init__(self):
        self.od = ov.Odoo(ov.load_config())
        self.od.authenticate()
        comps = self.od.search_read("res.company", [], ["id", "name"])
        c = [x for x in comps if REGLAS["compania_odoo"].upper() in x["name"].upper()]
        if not c:
            sys.exit(f"No encuentro la compañía {REGLAS['compania_odoo']} en Odoo")
        self.cid = c[0]["id"]
        self.ctx = {"allowed_company_ids": [self.cid]}
        self._es_empresa = {}

    def facturas(self, ini: D, fin: D):
        dom = [("company_id", "=", self.cid), ("state", "=", "posted"),
               ("move_type", "in", ["out_invoice", "out_refund"]),
               ("invoice_date", ">=", ini.isoformat()), ("invoice_date", "<=", fin.isoformat())]
        f = ["name", "move_type", "partner_id", "commercial_partner_id", "invoice_date", "ref",
             "invoice_origin", "amount_untaxed_signed", "amount_total_signed", "payment_state",
             "amount_residual_signed", "reversed_entry_id"]
        rows = self.od.search_read("account.move", dom, f, context=self.ctx)
        self._cargar_empresas({r["commercial_partner_id"][0] for r in rows if r["commercial_partner_id"]})
        for r in rows:
            cp = r["commercial_partner_id"]
            r["cliente"] = cp[1] if cp else (r["partner_id"] or [0, ""])[1]
            r["es_empresa"] = bool(cp and self._es_empresa.get(cp[0])) or bool(RX_EMPRESA.search(r["cliente"]))
            r["excluido_regex"] = any(re.search(p, r["cliente"], re.I) for p in REGLAS["excluir_partners_regex"])
        return sorted(rows, key=lambda r: (r["invoice_date"], r["name"]))

    def _cargar_empresas(self, ids):
        faltan = [i for i in ids if i not in self._es_empresa]
        if faltan:
            for p in self.od.search_read("res.partner", [("id", "in", faltan)], ["is_company", "vat"],
                                         context={**self.ctx, "active_test": False}):
                self._es_empresa[p["id"]] = bool(p["is_company"])

    def fecha_cobro_total(self, move_id):
        """Fecha del último cruce (partial reconcile) de la cuenta por cobrar de la factura."""
        lines = self.od.search_read("account.move.line",
                                    [("move_id", "=", move_id), ("account_type", "=", "asset_receivable")],
                                    ["matched_credit_ids"], context=self.ctx)
        pids = [p for l in lines for p in l["matched_credit_ids"]]
        if not pids:
            return None
        parts = self.od.search_read("account.partial.reconcile", [("id", "in", pids)], ["max_date"],
                                    context=self.ctx)
        fechas = [p["max_date"] for p in parts if p.get("max_date")]
        return D.fromisoformat(max(fechas)) if fechas else None


# ---------------------------------------------------------------- cálculo
def liquidar_periodo(src: Fuente, corte: D):
    ini, fin = periodo(corte)
    rows = src.facturas(ini, fin)
    incl = [r for r in rows if r["es_empresa"] and not r["excluido_regex"]]
    excl = [r for r in rows if r not in incl]
    base = sum(r["amount_untaxed_signed"] for r in incl)
    meta = REGLAS["metas"].get(corte.strftime("%Y-%m"))
    res = {"corte": corte.isoformat(), "inicio": ini.isoformat(), "fin": fin.isoformat(),
           "base": round(base, 2), "meta": meta, "facturas": incl, "excluidas": excl}
    if not meta:
        res.update(estado="META_PENDIENTE", cumplimiento=None, tasa=None, tramo=None, comision=None)
        return res
    cumpl = base / meta
    t = tramo(cumpl)
    tasa = t["tasa"] if t else 0.0
    res.update(estado="OK", cumplimiento=cumpl, tasa=tasa, tramo=t["nombre"] if t else "Bajo el piso (80%)",
               comision=round(base * tasa, 2))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--corte", help="YYYY-MM-DD (día 28)")
    a = ap.parse_args()
    hoy = dt.datetime.now(ZoneInfo("America/Bogota")).date()
    corte = D.fromisoformat(a.corte) if a.corte else corte_de(hoy)
    if corte.day != REGLAS["dia_corte"]:
        sys.exit("El corte debe ser un día 28")
    if corte < D.fromisoformat(REGLAS["inicio_primer_periodo"]):
        sys.exit("Corte anterior al inicio del esquema con corte al 28")

    src = Fuente()
    actual = liquidar_periodo(src, corte)

    # 70% al cobrar: facturas de períodos desde inicio_regla_30_70 cobradas dentro del período actual
    ini_act, fin_act = D.fromisoformat(actual["inicio"]), corte
    ini_7030 = D.fromisoformat(REGLAS["inicio_regla_30_70"])
    cobros, periodos_cache = [], {corte.isoformat(): actual}
    c = corte
    while periodo(c)[1] >= ini_7030 and periodo(c)[0] >= ini_7030:
        p = periodos_cache.get(c.isoformat()) or liquidar_periodo(src, c)
        periodos_cache[c.isoformat()] = p
        for r in p["facturas"]:
            if r["move_type"] != "out_invoice" or r["payment_state"] not in ("paid", "in_payment"):
                continue
            fc = src.fecha_cobro_total(r["id"])
            if fc and ini_act <= fc <= fin_act:
                tasa = p["tasa"]
                cobros.append({"factura": r["name"], "cliente": r["cliente"], "ref": r["ref"],
                               "periodo_corte": p["corte"], "fecha_cobro": fc.isoformat(),
                               "base": r["amount_untaxed_signed"], "tasa": tasa,
                               "estado_periodo": p["estado"],
                               "pago_70": round(r["amount_untaxed_signed"] * (tasa or 0) * REGLAS["pago_al_cobrar"], 2)})
        c = corte_anterior(c)
        if c < ini_7030:
            break

    pago_30 = round((actual["comision"] or 0) * REGLAS["pago_al_facturar"], 2)
    pago_70 = round(sum(x["pago_70"] for x in cobros), 2)
    pendientes_meta = [x for x in cobros if x["estado_periodo"] != "OK"]
    salida = {"generado": dt.datetime.now(ZoneInfo("America/Bogota")).isoformat(timespec="minutes"),
              "vendedor": REGLAS["vendedor"], "periodo": actual, "cobros_70": cobros,
              "pago_30": pago_30, "pago_70": pago_70, "total_a_pagar": round(pago_30 + pago_70, 2),
              "alertas": []}
    if actual["estado"] == "META_PENDIENTE":
        salida["alertas"].append(f"No hay meta aprobada para {corte:%Y-%m} en las reglas: no se liquida el 30%.")
    if pendientes_meta:
        salida["alertas"].append("Hay cobros de períodos sin meta: su 70% queda en 0 hasta definir la meta.")
    if actual["excluidas"]:
        salida["alertas"].append(f"{len(actual['excluidas'])} documento(s) excluido(s) de la base (persona natural o regla). Revisar.")
    if actual["estado"] == "OK" and actual["tasa"] == 0:
        salida["alertas"].append("Cumplimiento bajo el piso del 80%: comisión del período = 0. Cualquier excepción la aprueba JMV.")

    out = ROOT / "data"
    out.mkdir(exist_ok=True)
    (out / f"comisiones_kam_col_{corte}.json").write_text(json.dumps(salida, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (out / f"comisiones_kam_col_{corte}.html").write_text(render(salida), encoding="utf-8")
    print(json.dumps({k: salida[k] for k in ("pago_30", "pago_70", "total_a_pagar", "alertas")}, ensure_ascii=False, indent=1))
    p = actual
    print(f"Período {p['inicio']}..{p['fin']} · base {fmt(p['base'])} · meta {fmt(p['meta'] or 0)} · "
          f"cumpl {pct(p['cumplimiento']) if p['cumplimiento'] is not None else '-'} · tasa {p['tasa']} · comisión {fmt(p['comision'] or 0)}")
    print(f"Salidas: data/comisiones_kam_col_{corte}.json / .html")


# ---------------------------------------------------------------- correo
def render(s):
    p = s["periodo"]
    e = html.escape
    td = 'style="padding:4px 8px;border:1px solid #ccc"'
    tdr = 'style="padding:4px 8px;border:1px solid #ccc;text-align:right"'
    th = 'style="padding:4px 8px;border:1px solid #ccc;background:#f2f2f2;text-align:left"'
    T = 'border="0" cellspacing="0" style="border-collapse:collapse;font-size:13px"'

    filas = "".join(
        f"<tr><td {td}>{e(r['invoice_date'])}</td><td {td}>{e(r['name'])}</td><td {td}>{e(r['cliente'][:40])}</td>"
        f"<td {td}>{e(str(r['ref'] or ''))}</td><td {tdr}>{fmt(r['amount_untaxed_signed'])}</td><td {td}>{e(r['payment_state'])}</td></tr>"
        for r in p["facturas"])
    excl = "".join(
        f"<li>{e(r['name'])} · {e(r['cliente'])} · {fmt(r['amount_untaxed_signed'])}</li>" for r in p["excluidas"])
    cobros = "".join(
        f"<tr><td {td}>{e(x['factura'])}</td><td {td}>{e(x['cliente'][:40])}</td><td {td}>{e(x['periodo_corte'])}</td>"
        f"<td {td}>{e(x['fecha_cobro'])}</td><td {tdr}>{fmt(x['base'])}</td><td {tdr}>{pct(x['tasa'] or 0)}</td><td {tdr}>{fmt(x['pago_70'])}</td></tr>"
        for x in s["cobros_70"])
    alertas = "".join(f"<li>{e(a)}</li>" for a in s["alertas"])
    cum = pct(p["cumplimiento"]) if p["cumplimiento"] is not None else "—"
    tasa = pct(p["tasa"]) if p["tasa"] is not None else "—"

    return f"""<p>Estimadas Daysi y Mariuxi:</p>
<p>Comparto la liquidación de la comisión del KAM Colombia (<b>{e(s['vendedor'])}</b>, VINTRAL) con corte al
<b>{e(p['fin'])}</b>. Período: {e(p['inicio'])} al {e(p['fin'])}. Fuente: Odoo VINTRAL, facturas y notas de crédito publicadas, sin IVA.</p>

<p><b>1. Resumen</b></p>
<table {T}>
<tr><th {th}>Concepto</th><th {th}>COP</th></tr>
<tr><td {td}>Base comisionable (ventas netas sin IVA)</td><td {tdr}>{fmt(p['base'])}</td></tr>
<tr><td {td}>Meta del mes</td><td {tdr}>{fmt(p['meta']) if p['meta'] else 'PENDIENTE'}</td></tr>
<tr><td {td}>Cumplimiento</td><td {tdr}>{cum}</td></tr>
<tr><td {td}>Tramo y tasa (sobre todo lo facturado)</td><td {tdr}>{e(p['tramo'] or '—')} · {tasa}</td></tr>
<tr><td {td}>Comisión generada en el período</td><td {tdr}>{fmt(p['comision'] or 0)}</td></tr>
<tr><td {td}>(a) 30% al facturar</td><td {tdr}>{fmt(s['pago_30'])}</td></tr>
<tr><td {td}>(b) 70% de facturas anteriores cobradas en el período</td><td {tdr}>{fmt(s['pago_70'])}</td></tr>
<tr><td {td}><b>Total a cargar en nómina (a + b)</b></td><td {tdr}><b>{fmt(s['total_a_pagar'])}</b></td></tr>
</table>

{'<p><b>Alertas</b></p><ul>' + alertas + '</ul>' if alertas else ''}

<p><b>2. Facturas del período (base)</b></p>
<table {T}><tr><th {th}>Fecha</th><th {th}>Documento</th><th {th}>Cliente</th><th {th}>Ref.</th><th {th}>Sin IVA</th><th {th}>Estado pago</th></tr>{filas}</table>
{'<p>Excluidas de la base (persona natural o regla):</p><ul>' + excl + '</ul>' if excl else ''}

<p><b>3. Cobros que liberan el 70%</b></p>
{'<table ' + T + '><tr><th ' + th + '>Factura</th><th ' + th + '>Cliente</th><th ' + th + '>Período</th><th ' + th + '>Fecha cobro</th><th ' + th + '>Base</th><th ' + th + '>Tasa</th><th ' + th + '>70%</th></tr>' + cobros + '</table>' if cobros else '<p>Ningún cobro total registrado en el período.</p>'}

<p><b>4. Reglas aplicadas</b></p>
<ul>
<li>Tramos: 80–100% = 0,50% · 100–120% = 0,75% · 120–150% = 1,30% (ajuste de comité, sep-2026) · &gt;150% = 1,30%. Bajo 80%: sin comisión.</li>
<li>Pago: 30% al facturar y 70% al cobrar. La comisión es salario y se carga en nómina en la quincena siguiente al corte.</li>
<li>Cualquier excepción (pago bajo el piso, pago de contado, etc.) solo procede con aprobación escrita de Juan Marcelo Vidal.</li>
</ul>
<p>Saludos,<br>CFO VICOMER (liquidación automática · Juan Marcelo Vidal en copia)</p>"""


if __name__ == "__main__":
    main()

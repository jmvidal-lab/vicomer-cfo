#!/usr/bin/env python3
"""dp_transito.py · Tránsito por SKU desde el artefacto compartido "Control de Importaciones Vicomer"
(https://claude.ai/artifact/HJKUab4WSACkLztJ9vp47U, datos tomados de Gmail y adjuntos por logística).

Uso:
  python3 Planificacion/dp_transito.py extraer <html_guardado_por_Artifact_read>
      → data/dp/control_impo_compartido.json  (el JSON embebido en <script id="data">)
  python3 Planificacion/dp_transito.py ver
      → imprime las líneas SKU/unidades/ETA que el modelo va a sumar

Reglas:
- Solo operaciones abiertas (no "Entregada", "Cerrada", "Planificación", reclamos de courier).
- Fuente por operación, en orden: certificado de origen leído > PI final leída > orden de compra
  (la más reciente) > campo "Productos / marca". Las ampliaciones de orden se suman.
- Solo cuentan códigos que existen en el catálogo de Odoo (o alias declarados); el resto se lista
  como "código sin ficha" para que se vea, pero no altera el plan.
- ETA: la de la operación; si no hay, zarpe + 45 d (mediana embarque→levante); si no hay zarpe, sin ETA.
- Lo que Odoo ya tiene como OC abierta en el mismo país y con las mismas unidades no se duplica
  (eso lo resuelve dp_modelo.py al integrar).
"""
import json, re, sys, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "dp" / "control_impo_compartido.json"
norm = lambda s: re.sub(r"[\s\-_\.]", "", (s or "").upper())

# Alias de documentos de proveedor → código de Odoo (versión LP / nombre de fábrica)
ALIAS_DOC = {"TRG3601LPTM": "TRG3601", "HRT4806ULP": "HRT4806UM1", "HRT3606ULP": "HRT3618UM1",  # confirmado por GG 2026-12-01: mismo rangetop 36" (P00014)
             "HRT3618ULP": "HRT3618UM1", "TRG3601LP": "TRG3601",
             "TMO24": "TMO24H", "M970": "H9", "HIO16": "HIO16", "TMO30": "TMO30H", "RSG36BLP": "RSG36B"}
CERRADA = re.compile(r"^(Entregada|Cerrada|Planificaci|Reclamo)", re.I)
# Entregada físicamente pero sin recepción en Odoo: la mercadería existe y no está en ningún stock → cuenta
SIN_RECEPCION = re.compile(r"(falta registrar[^.]*recepci|no hay recepci[oó]n en Odoo|sin recepci[oó]n en Odoo)", re.I)
# Líneas estructuradas del Control ("prod"): mejor documento por proveedor
PRIO_DOC = {"factura": 0, "pi final": 1, "pi": 2, "oc": 3}


def _prod_lineas(docs, catalogo):
    """docs = d["prod"][op]. Por proveedor, el documento de mayor jerarquía; devuelve [(k, uds, code, en_cat)], fuente."""
    porprov = {}
    for doc in docs:
        r = PRIO_DOC.get(str(doc.get("estado", "")).strip().lower(), 9)
        if doc.get("prov") not in porprov or r < porprov[doc["prov"]][0]: porprov[doc.get("prov")] = (r, doc)
    out, fuentes = [], []
    for r, doc in porprov.values():
        n = 0
        for ln in doc.get("lines") or []:
            code, qty = (ln[0] or "").strip(), ln[2]
            if not code or not qty or float(qty) <= 0: continue
            m = re.search(r"\(([^)]+)\)", code)                     # "M970 (H9)" → H9
            cands = [norm(m.group(1))] if m else []
            cands += [norm(x) for x in re.split(r"[ /]", code) if x]
            k = next((norm(ALIAS_DOC.get(c, c)) for c in cands if norm(ALIAS_DOC.get(c, c)) in catalogo), norm(ALIAS_DOC.get(cands[-1] if m else norm(code), norm(code))))
            out.append((k, int(round(float(qty))), code, k in catalogo)); n += 1
        if n: fuentes.append("%s · %s" % (doc.get("prov"), doc.get("doc")))
    return out, " + ".join(fuentes)
# código + separador obligatorio (espacio y/o "x") + cantidad; así "MK04SS304" no se parte en "MK04SS30 4"
TOK = re.compile(r"\b([A-Z][A-Z0-9][A-Z0-9\-/]{0,18})(?:\s+x?\s*|x)(\d{1,4})\b(?![\.,]\d)(?!\s*(?:%|kg|cbm|CBM|ctns|d[ií]as|u\)))")
TOK_REV = re.compile(r"(?:\+|agrega)\s*(\d{1,4})\s+([A-Z][A-Z0-9\-]{2,18})\b")
NO_SKU = {"USD", "COP", "EUR", "FOB", "OA", "BL", "PI", "OC", "CBM", "IVA", "ISD", "ETA", "ETD", "LCL", "FCL", "HBL", "MBL", "COO", "DAI", "TLC"}
MESES = {m: i + 1 for i, m in enumerate(["ene","feb","mar","abr","may","jun","jul","ago","sep","oct","nov","dic"])}


def extraer(html_path):
    s = Path(html_path).read_text(encoding="utf-8")
    m = re.search(r'<script id="data" type="application/json">(.*?)</script>', s, re.S)
    if not m:
        raise SystemExit("No encontré <script id=\"data\"> en " + html_path)
    d = json.loads(m.group(1))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(d, ensure_ascii=False))
    print("Control de Importaciones (compartido): corte", d.get("corte"), d.get("corte_hora"), "·", len(d.get("ops", [])), "operaciones")


def _pais(txt):
    t = (txt or "").upper()
    if t.startswith("PA→CR") or t.startswith("CR"): return "CR"
    if t.startswith("CO"): return "CO"
    if t.startswith("EC"): return "EC"
    return None


def _parse(txt, catalogo, rev=False):
    out = []
    pares = [(c, n) for n, c in TOK_REV.findall(txt)] if rev else TOK.findall(txt)
    for code, n in pares:
        if code.upper() in NO_SKU: continue
        partes = [norm(x) for x in code.split("/")]
        k = next((x for x in partes if norm(ALIAS_DOC.get(x, x)) in catalogo), partes[0])
        k = norm(ALIAS_DOC.get(k, k))
        if k.startswith("IMPO") or k.startswith("HXM") or k.startswith("PI2") or re.match(r"^P0\d", k): continue
        out.append((k, int(n), code, k in catalogo))
    return out


def lineas(catalogo, d=None):
    """Devuelve [{op, impo, pais, sku, uds, eta, etd, estado, fuente, en_catalogo, proveedor}]"""
    if d is None:
        if not OUT.exists(): return [], None
        d = json.loads(OUT.read_text())
    dd = {}
    for r in d.get("dd", []): dd.setdefault(r[0], []).append(r)
    res = []
    for o in d.get("ops", []):
        est = o.get("Estado") or ""
        prod_docs = (d.get("prod") or {}).get(o["ID"]) or []
        if CERRADA.match(est) and not (SIN_RECEPCION.search(est) or any(SIN_RECEPCION.search(x.get("nota") or "") for x in prod_docs)):
            continue
        op = o["ID"]; pais_txt = o.get("País / Importador") or ""
        eta = (o.get("ETA") or "")[:10] or None; etd = (o.get("ETD / Carga") or "")[:10] or None
        eta_src = "operación"
        if not eta and etd:
            eta = (datetime.date.fromisoformat(etd) + datetime.timedelta(days=45)).isoformat(); eta_src = "zarpe + 45 d"
        docs = dd.get(op, [])
        pri = [lambda r: "certificado de origen" in r[1].lower() and "leído" in str(r[4]).lower(),
               lambda r: "pi final" in r[1].lower() and "leída" in str(r[4]).lower(),
               lambda r: r[1].lower().startswith("orden de compra"),
               lambda r: r[1].lower().startswith("pi ")]
        elegido, fuente = [], None
        if prod_docs:                                    # fuente estructurada del Control: manda sobre el texto
            elegido, fuente = _prod_lineas(prod_docs, catalogo)
            if elegido: fuente = "Control (líneas) · " + fuente
        for f in ([] if elegido else pri):
            for r in reversed(docs):
                if f(r):
                    p = [x for x in _parse(str(r[4]), catalogo) if x[3] or len(x[0]) >= 5]
                    if p: elegido, fuente = p, "%s %s (%s)" % (r[1], r[2], r[3]); break
            if elegido: break
        prod = [] if prod_docs and elegido else _parse(o.get("Productos / marca") or "", catalogo)
        ya = {x[0] for x in elegido}
        extra = [x for x in prod if x[0] not in ya]          # p. ej. las 70 H9 de Hawk que no están en la OC de Hicon
        if extra: elegido += extra; fuente = (fuente + " + Productos / marca") if fuente else "Productos / marca"
        for r in ([] if prod_docs and elegido else docs):   # ampliaciones de orden se suman (una vez por SKU)
            if r[1].lower().startswith("ampliaci"):
                vistos = set()
                for x in _parse(str(r[2]) + " " + str(r[4]), catalogo, rev=True):
                    if x[0] not in vistos: vistos.add(x[0]); elegido.append(x)
                fuente = (fuente or "") + " + " + r[1]
        for r in docs:                                   # "llegada esperada 29-dic-2026 (según OC)"
            mm = re.search(r"llegada esperada (\d{1,2})-([a-z]{3})-(\d{4})", str(r[4]))
            if mm and (eta_src != "operación" or not eta):
                eta = "%s-%02d-%02d" % (mm.group(3), MESES[mm.group(2)], int(mm.group(1))); eta_src = "fecha de la OC"
        pais = _pais(pais_txt)
        if "/" in pais_txt.split("(")[0] and not re.search(r"\b(EC|CO|CR)\s*\(\d+", pais_txt) and not pais_txt.upper().startswith("PA→"):
            if re.search(r"EC\s*/\s*CO|CO\s*/\s*CR|EC\s*/\s*CR", pais_txt): pais = None   # reparto por definir: no se asigna
        rep = re.findall(r"\b(EC|CO|CR)\s*\((\d+)\s*u\)", pais_txt)
        if rep and not elegido:
            toks = {norm(t) for t in re.findall(r"[A-Z][A-Z0-9\-]{2,}", o.get("Productos / marca") or "")}
            cod = next((t for t in toks if t in catalogo), None)
            if cod: elegido = [(cod, 0, cod, True)]; fuente = "Productos / marca + reparto por país"
        for k, n, code, en_cat in elegido:
            if rep:
                for pp, nn in rep:
                    res.append(dict(op=op, impo=o.get("Código IMPO"), pais=pp, sku=k, uds=int(nn), eta=eta, etd=etd, eta_src=eta_src,
                                    estado=est[:140], fuente=fuente, en_catalogo=en_cat, proveedor=o.get("Proveedor"), codigo_doc=code))
                break
            res.append(dict(op=op, impo=o.get("Código IMPO"), pais=pais, sku=k, uds=n, eta=eta, etd=etd, eta_src=eta_src,
                            estado=est[:140], fuente=fuente, en_catalogo=en_cat, proveedor=o.get("Proveedor"), codigo_doc=code))
        if not elegido:
            res.append(dict(op=op, impo=o.get("Código IMPO"), pais=pais, sku=None, uds=None, eta=eta, etd=etd, eta_src=eta_src,
                            estado=est[:140], fuente=None, en_catalogo=False, proveedor=o.get("Proveedor"),
                            productos=o.get("Productos / marca")))
    return res, {"corte": d.get("corte"), "hora": d.get("corte_hora")}


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "extraer":
        extraer(sys.argv[2])
    elif len(sys.argv) >= 2 and sys.argv[1] == "ver":
        O = json.loads((ROOT / "data" / "dp" / "odoo_dp.json").read_text())
        cat = {norm(p.get("default_code")) for p in O["productos"] if p.get("default_code")}
        L, meta = lineas(cat)
        print("corte", meta)
        for l in L:
            print(l["op"], l["pais"], l["impo"], l["sku"], l["uds"], "ETA", l["eta"], "(%s)" % l["eta_src"], "" if l["en_catalogo"] else "· sin ficha", "|", l["fuente"] or l.get("productos"))
    else:
        print(__doc__)

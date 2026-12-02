#!/usr/bin/env python3
"""dp_modelo.py · Asistente de Planificación de Demanda — Grupo VICOMER.

Une: Perseo (Ecuador may-2021 → jul-2026), Odoo principal (EC desde ago-2026, CO desde abr-2026, CR),
histórico de Colombia leído de Drive, stock real de Odoo, OC abiertas, registro de importaciones y
lead times de logística. Produce data/dp/plan.json, que la página del artefacto lee tal cual.

Solo biblioteca estándar. Solo lectura de las fuentes. Reglas:
- Ventas sin IVA. Intercompañía fuera de la demanda.
- Ecuador: Perseo hasta 2026-07-31, Odoo desde 2026-08-01 (corte de migración). Nunca ambos para un mes.
- Devoluciones de Perseo: solo NC que reversan ≥98% de la factura cuentan como reingreso de unidades.
- Repuestos, servicios, obsequios y cargos no se planifican.
- Una cifra sin fuente no entra: si un SKU no tiene lead time propio, se usa el de su proveedor
  y, si no, el supuesto declarado en LT_DEFAULT (se muestra como supuesto).
"""
import json, gzip, re, math, datetime, statistics, collections
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
D = ROOT / "data" / "dp"
HOY = datetime.date.fromisoformat(__import__("os").environ.get("DP_HOY", datetime.date.today().isoformat()))
CORTE_EC = "2026-08"
REVIEW_D = 15                      # revisión quincenal
INV_POL = {"riesgo_d": 30, "sobre_d": 180, "objetivo_d": 90}   # misma política del tablero EEFF
# Nivel de servicio por clase ABC-XYZ → z. CZ y "sin venta" no se reponen por política.
Z = {"AX": 1.96, "AY": 1.65, "AZ": 1.41, "BX": 1.65, "BY": 1.41, "BZ": 1.17,
     "CX": 1.28, "CY": 1.04, "CZ": 0.0}
LT_DEFAULT = 105                   # días pedido→bodega, supuesto si no hay histórico (se reemplaza con Drive)

norm = lambda s: re.sub(r"[\s\-_\.]", "", (s or "").upper())
ALIAS = {  # Perseo → Odoo (verificados contra el catálogo y el informe de importaciones de jul-2026)
    "TMO30": "TMO30H", "HRG4808LP": "HRG4808ULP", "HRG4808U": "HRG4808ULP", "HRT3618U": "HRT3618UM1", "HRT4806U": "HRT4806UM1",
    "HRT4806URS": "HRT4806UM1", "RSG36BLP": "RSG36B", "MK04SS304/CABINET": "MK04SS304",
    "MK04SS304US": "MK04SS304", "TRF2401": "TRF24U", "HEW3001US": "HEW3001",
    "TEW30ESREEMPLAZO": "TEW30ES", "HRH3607US": "HRH3607", "IG35P": "IG35", "TPG3601G": "TPG3601",
    "SK35C": "IG35", "IG20": "IG20",
}
NO_PLAN_NOMBRE = re.compile(r"SERVICIO|OBSEQUIO|REPUESTO|TRANSPORTE|FLETE|INSTALACI|MANTENIMIENTO|GARANT|DESCUENTO|ANTICIPO", re.I)
NO_PLAN_CAT = re.compile(r"Repuestos|SERVICIOS|Otros Cargos|Expenses", re.I)
NO_PLAN_COD = re.compile(r"-F-[CEM]-\d|^P0000|^SAMPLE|^SMANT$|^OBS|^FIL$|^R00\d|^TRANS|^HHTAZA$|^TB-THR$|^PEN|^DNTL|^TEMP|^NTBK", re.I)

def mes_add(m, k):
    y, mm = int(m[:4]), int(m[5:7]) + k
    while mm > 12: y, mm = y + 1, mm - 12
    while mm < 1: y, mm = y - 1, mm + 12
    return "%04d-%02d" % (y, mm)

MES_ACT = HOY.strftime("%Y-%m")
# El mes en curso cuenta como completo solo si estamos en su última semana; si no, la ventana termina el mes anterior.
ULT = MES_ACT if HOY.day >= 24 else mes_add(MES_ACT, -1)
VENT12 = [mes_add(ULT, -i) for i in range(11, -1, -1)]
VENT24 = [mes_add(ULT, -i) for i in range(23, -1, -1)]

# ---------------------------------------------------------------- fuentes
O = json.loads((D / "odoo_dp.json").read_text())
PRODS = {str(p["id"]): p for p in O["productos"]}
COSTO = O.get("costo", {})
P = json.load(gzip.open(D / "perseo_fact_full.json.gz", "rt"))["facturas"]
# Insumos de Drive (lead times, políticas, Colombia jun-2025→mar-2026): copia fresca en data/dp si existe;
# si no, el snapshot congelado del repo (Planificacion/parametros/drive_snapshot.json, leído 2026-11-30).
_drv = D / "drive_leadtimes.json"
if not _drv.exists(): _drv = ROOT / "Planificacion" / "parametros" / "drive_snapshot.json"
DRV = json.loads(_drv.read_text()) if _drv.exists() else {}
IMPOS = []
for f in sorted((D / "impos").glob("*.json")) if (D / "impos").exists() else []:
    x = json.loads(f.read_text()); x["id"] = f.stem; IMPOS.append(x)

ODOO_BY_NORM = {}
for pid, p in PRODS.items():
    c = p.get("default_code") or ""
    if c: ODOO_BY_NORM.setdefault(norm(c), pid)

def canon(code):
    """Código Perseo/Drive → lista de (código canónico, factor). Explota combos A/B."""
    n = norm(code)
    if n in ALIAS: n = norm(ALIAS[n])
    if n in ODOO_BY_NORM: return [(n, 1.0)]
    for suf in ("US", "COL", "RS", "REEMPLAZO", "EC"):
        if n.endswith(suf) and n[:-len(suf)] in ODOO_BY_NORM: return [(n[:-len(suf)], 1.0)]
        if n.endswith(suf) and norm(ALIAS.get(n[:-len(suf)], "")) in ODOO_BY_NORM: return [(norm(ALIAS[n[:-len(suf)]]), 1.0)]
    if "/" in (code or ""):
        parts = [canon(x) for x in code.split("/")]
        if all(len(p) == 1 and p[0][0] in ODOO_BY_NORM for p in parts):
            return [p[0] for p in parts]
    return [(n, 1.0)]

# ---------------------------------------------------------------- demanda mensual
# serie[pais][sku] = {"u": {mes: uds}, "v": {mes: venta}}, info[sku] = nombre/categoría
serie = collections.defaultdict(lambda: collections.defaultdict(lambda: {"u": collections.Counter(), "v": collections.Counter()}))
info = {}
excluidos = collections.Counter()

def add(pais, code, nombre, mes, u, v, cat=None):
    if NO_PLAN_COD.search(code or "") or NO_PLAN_NOMBRE.search(nombre or "") or (cat and NO_PLAN_CAT.search(cat)):
        excluidos[pais] += v; return
    for k, fac in canon(code):
        s = serie[pais][k]; s["u"][mes] += u * fac; s["v"][mes] += v * fac
        if k not in info:
            pid = ODOO_BY_NORM.get(k)
            p = PRODS.get(pid) if pid else None
            info[k] = {"cod": (p or {}).get("default_code") or code, "nombre": ((p or {}).get("name") or nombre or "").strip()[:70],
                       "cat": ((p or {}).get("categ_id") or [0, "—"])[1] if p else "—", "pid": pid}

# Perseo — Ecuador hasta el corte de migración
fact_by_num, perseo_u_total = {}, 0
for f in P:
    if f["sri_documentoscodigo"] == "01":
        fact_by_num["%s-%s-%s" % (f["establecimiento"], f["puntoemision"], str(f["secuencial"]).zfill(9))] = f
IC = re.compile(r"VINTRAL|VICOMER|3-102-940094", re.I)
nc_total, nc_full = 0, 0
for f in P:
    mes = "%s-%s" % (f["emision"][:4], f["emision"][4:6])
    if mes >= CORTE_EC or IC.search(f.get("razonsocial") or ""): continue
    det = (f.get("facturasd") or {}).get("detalles") or []
    if f["sri_documentoscodigo"] == "04":
        nc_total += 1
        ref = "%s-%s-%s" % (f.get("relacionestablecimiento"), f.get("relacionpuentoemision"), str(f.get("relacionsecuencia") or "").zfill(9))
        orig = fact_by_num.get(ref)
        m = re.search(r"Total de:\s*([\d\.]+)", f.get("concepto") or "")
        full = orig is not None and abs((f.get("total") or 0)) >= 0.98 * abs(orig.get("total") or 0)
        if not full: continue          # NC parcial = descuento, sin reingreso de producto
        nc_full += 1; sg = -1
    elif f["sri_documentoscodigo"] == "01":
        sg = 1
    else:
        continue
    for l in det:
        u = float(l.get("cantidad") or 0); v = float(l.get("precio") or 0) * u - float(l.get("descuentovalor") or 0)
        add("EC", l.get("productocodigo"), l.get("nombreproducto"), mes, sg * u, sg * v)

# Odoo — EC desde el corte, CO y CR completos
for pais, d in O["demanda"].items():
    for pid, e in d.items():
        p = PRODS.get(pid, {})
        cat = (p.get("categ_id") or [0, ""])[1]
        for mes, u in e["u"].items():
            if pais == "EC" and mes < CORTE_EC: continue
            add(pais, p.get("default_code") or ("ID%s" % pid), p.get("name"), mes, u, e["v"].get(mes, 0), cat)

# Colombia histórico (jun-2025 → mar-2026) desde Drive, solo meses que Odoo no cubre
co_odoo_meses = {m for s in serie["CO"].values() for m in s["u"]}
co_drive = 0
for r in DRV.get("colombia_ventas_mensuales", []) or []:
    mes = str(r.get("mes") or "")[:7]
    if not re.match(r"\d{4}-\d{2}$", mes) or mes in co_odoo_meses: continue
    u = float(r.get("unidades") or 0)
    if not u: continue
    add("CO", r.get("sku"), "", mes, u, float(r.get("venta") or 0)); co_drive += 1

# ---------------------------------------------------------------- estacionalidad (Ecuador, unidades, años completos 2023-2025)
mens = collections.Counter()
for s in serie["EC"].values():
    for m, u in s["u"].items(): mens[m] += u
idx = {}
for mm in range(1, 13):
    ratios = []
    for y in (2023, 2024, 2025):
        tot = sum(mens.get("%d-%02d" % (y, k), 0) for k in range(1, 13))
        if tot > 0: ratios.append(mens.get("%d-%02d" % (y, mm), 0) / (tot / 12))
    idx[mm] = round(statistics.mean(ratios), 3) if ratios else 1.0
# suavizado hacia 1 (la estacionalidad por SKU sería ruido con estos volúmenes): 50 %
SEAS = {m: round(0.5 + 0.5 * v, 3) for m, v in idx.items()}

# ---------------------------------------------------------------- stock, tránsito, costos
# Stock disponible para planificar: solo la ubicación de producto tipo A de cada país (instrucción del
# Gerente General, 2026-12-01). Tipo A2/B/C/O, consignación/despacho y obsequios no cubren demanda: se
# guardan aparte en "otros" para que se vean. Un país sin regla usa todas sus ubicaciones internas.
UBIC_A = {"EC": {"TURI/Existencias"}}
stock = {pais: {} for pais in ("EC", "CO", "CR")}
for pais, d in O["stock"].items():
    for pid, e in d.items():
        p = PRODS.get(pid)
        if not p: continue
        k = norm(p.get("default_code") or "ID" + pid)
        cur = stock[pais].setdefault(k, {"q": 0, "res": 0, "otros": {}})
        if pais in UBIC_A and e.get("loc"):
            for ln, v in e["loc"].items():
                if ln in UBIC_A[pais]: cur["q"] += v["q"]; cur["res"] += v["res"]
                elif abs(v["q"]) > 1e-9: cur["otros"][ln] = cur["otros"].get(ln, 0) + v["q"]
        else:
            cur["q"] += e["q"]; cur["res"] += e["res"]
        if k not in info:
            info[k] = {"cod": p.get("default_code") or "", "nombre": (p.get("name") or "")[:70],
                       "cat": (p.get("categ_id") or [0, "—"])[1], "pid": pid}

CMP2P = {2: "EC", 1: "CO", 3: "CR"}
po_by_id = {p["id"]: p for p in O["po"]}
transito = collections.defaultdict(lambda: collections.defaultdict(list))
precio_compra = {}
for l in O["pol"]:
    pid = str((l.get("product_id") or [0])[0]); p = PRODS.get(pid)
    if not p: continue
    k = norm(p.get("default_code") or ""); po = po_by_id.get(l["order_id"][0], {})
    pais = CMP2P.get((l.get("company_id") or [0])[0])
    if (po.get("currency_id") or [0, ""])[1] == "USD" or pais != "CO":
        precio_compra[(pais, k)] = l.get("price_unit")
    pend = (l.get("product_qty") or 0) - (l.get("qty_received") or 0)
    if pend > 0 and pais:
        transito[pais][k].append({"oc": po.get("name"), "prov": (po.get("partner_id") or [0, ""])[1],
                                  "uds": pend, "fecha": str(po.get("date_order"))[:10]})

# ---------------------------------------------------------------- tránsito por SKU
# Fuente 1: OC abiertas de Odoo (arriba). Fuente 2: artefacto compartido "Control de Importaciones
# Vicomer" (operaciones con detalle por SKU y ETA, tomado de Gmail/adjuntos por logística).
# Fuente 3: contenido cargado a mano en el asistente para lo que ninguna de las dos conoce.
import sys as _sys; _sys.path.insert(0, str(Path(__file__).resolve().parent))
import dp_transito
# El número de IMPO lleva el país de la serie, no el del destino: "IMPO CO 013" → CO-013, "IMPO 061" → EC-061
IMPO_NUM = lambda t, pais: ["%s-%03d" % ("CO" if re.search(r"IMPO\s*CO", t or "", re.I) else "CR" if re.search(r"\bCR\b", t or "") else "EC", int(n))
                            for n in re.findall(r"IMPO\s*(?:CO\s*)?0*(\d{1,3})", t or "")]
CTRL, CTRL_META = dp_transito.lineas(set(ODOO_BY_NORM) | {norm(v) for v in ALIAS.values()})
ctrl_impos, ctrl_ops_sin, ctrl_con_sku = set(), [], set()
for l in CTRL:
    for i in IMPO_NUM(l.get("impo"), l.get("pais") or "EC"):
        ctrl_impos.add(i)
        if l["sku"] and l["en_catalogo"] and l["pais"] and l["uds"]: ctrl_con_sku.add(i)
    if not l["sku"] or not l["pais"] or not l["en_catalogo"] or not l["uds"]:
        continue
    k = canon(l["sku"])[0][0]
    dup = [t for t in transito[l["pais"]].get(k, []) if abs(t["uds"] - l["uds"]) < 0.5 and t.get("fuente") != "control"]
    if dup:
        l["duplicado_odoo"] = dup[0]["oc"]; continue                 # ya cuenta como OC abierta de Odoo
    transito[l["pais"]][k].append({"oc": l["op"] + " · " + (l.get("impo") or ""), "prov": l.get("proveedor") or "",
                                   "uds": float(l["uds"]), "fecha": None, "eta": l.get("eta"), "eta_src": l.get("eta_src"),
                                   "etapa": l.get("estado", "")[:60], "fuente": "control"})
seen_op = {}
for l in CTRL:
    if not l["sku"] or not l["en_catalogo"] or not l["pais"]:
        seen_op.setdefault(l["op"], l)
CTRL_SIN = [{"op": op, "impo": l.get("impo"), "pais": l.get("pais"), "proveedor": l.get("proveedor"), "estado": l.get("estado"),
             "detalle": l.get("productos") or ("códigos sin ficha en Odoo: " + ", ".join(sorted({x["sku"] for x in CTRL if x["op"] == op and x["sku"] and not x["en_catalogo"]})))}
            for op, l in seen_op.items() if not any(x["op"] == op and x["sku"] and x["en_catalogo"] and x["pais"] for x in CTRL)]

ABIERTAS = {x["id"]: x for x in IMPOS if x.get("etapa") in ("oc", "anticipo", "embarcada", "nacionalizada")}
TR_REG = json.loads((D / "transito_registro.json").read_text()) if (D / "transito_registro.json").exists() else []
for f in sorted((D / "contenido").glob("*.json")) if (D / "contenido").exists() else []:
    c = json.loads(f.read_text()); c = c.get("data", c)          # ArtifactData out_dir guarda el documento
    TR_REG.append({"impo": c.get("impo"), "sku": c.get("sku"), "uds": c.get("uds"), "eta": c.get("eta"), "fuente": "asistente"})
con_detalle = set(ctrl_con_sku)
for r in TR_REG:
    imp = ABIERTAS.get(r.get("impo"))
    if not imp or not r.get("sku") or not r.get("uds"): continue      # impo cerrada/recibida: ya está en stock
    if r["impo"] in ctrl_con_sku: continue                          # el Control compartido ya la detalla por SKU
    con_detalle.add(r["impo"])
    k = canon(r["sku"])[0][0]
    transito[imp.get("pais")][k].append({"oc": r["impo"], "prov": imp.get("proveedor") or "", "uds": float(r["uds"]),
                                         "fecha": None, "etapa": imp.get("etapa"), "fuente": "asistente",
                                         "eta": r.get("eta"), "eta_src": "carga manual" if r.get("eta") else None})
RECIBIDAS_ODOO = {r.get("origin"): r for r in O["recepciones"]}
# Consistencia entre el registro propio y el Control compartido (se muestra, no se corrige)
CONSIST = []
_imp_ops = collections.defaultdict(set)
for l in CTRL:
    for i in IMPO_NUM(l.get("impo"), l.get("pais") or "EC"): _imp_ops[i].add((l["op"], l.get("proveedor") or ""))
for i, ops in sorted(_imp_ops.items()):
    provs = {p_.split()[0] if p_ else "" for _, p_ in ops}
    if len(ops) > 1 and len(provs) > 1:
        CONSIST.append("%s está asignado a dos operaciones distintas en el Control compartido: %s." % (i, "; ".join("%s (%s)" % o for o in sorted(ops))))
    if i not in {x["id"] for x in IMPOS} and any(l["sku"] for l in CTRL if i in IMPO_NUM(l.get("impo"), l.get("pais") or "EC")):
        CONSIST.append("%s viene en camino según el Control compartido pero no existe en el registro de Control de Importaciones." % i)
SIN_DETALLE = [{"id": i, "pais": x.get("pais"), "nombre": x.get("nombre"), "etapa": x.get("etapa"),
                "proveedor": x.get("proveedor")} for i, x in ABIERTAS.items() if i not in con_detalle]

def costo_u(pais, k):
    pid = ODOO_BY_NORM.get(k)
    c = (COSTO.get(pais) or {}).get(pid) if pid else None
    if not c and pid: c = (PRODS.get(pid) or {}).get("standard_price")
    return float(c or 0)

# ---------------------------------------------------------------- proveedores y lead time
def proveedor(k, nombre):
    n = (nombre or "").upper()
    if re.match(r"IG", k) or "IGLACE" in n: return "iGlace (Hicon / Candor)"
    if re.match(r"(H7|H9|S7|S8|S9|VB9)$", k) or "CAFETERA" in n: return "Cafeteras (Ningbo Hawk / Vibrossi)"
    if k.startswith("HIO") or "PIZZA" in n: return "Hornos pizza (Vooma)"
    if k.startswith("KD") or "KAMADO" in n: return "Kamados"
    if re.match(r"(T|H|L|X|MK|RSG|PIH|RHD|RHDC|LDR|TDR|SRG)", k) or "THOR" in n: return "THOR Kitchen (Hyxion)"
    if re.match(r"(DW24|RF36|CGP|JGP|PGP|GDT|JTS|PNL|HGP|E210)", k): return "GE / Café (local/USA)"
    return "Otros"

# Lead time pedido→bodega por proveedor (Drive, VICOMER LOGISTICA). Orden de preferencia:
# (1) pedido→bodega medido con n≥3; (2) producción del grupo (mediana) + embarque→levante del proveedor;
# (3) producción + embarque→levante del grupo. El p90 se arma igual con los p90.
LTD = DRV.get("leadtime_por_proveedor") or {}
ALL = (LTD.get("_TODOS") or {}).get("componentes") or {}
PROD_G = (ALL.get("dias_produccion") or {}); EMB_G = (ALL.get("emb_a_levante") or {})
PROV_KEYS = {"THOR Kitchen (Hyxion)": ["HYXION"], "iGlace (Hicon / Candor)": ["HICON", "CHUANGLI", "HEFEI SNOWKY"],
             "Cafeteras (Ningbo Hawk / Vibrossi)": ["HAWK"], "Hornos pizza (Vooma)": ["NEWBEST/VOOMA"],
             "Kamados": ["JIANGSU JINGXIN"]}
LT_PROV = {}
def lt_de(prov, pais):
    if prov in LT_PROV: e = dict(LT_PROV[prov])
    else:
        keys = [k for k in PROV_KEYS.get(prov, []) if k in LTD]
        e = None
        for k in keys:
            v = LTD[k]; c = v.get("componentes") or {}
            if (v.get("n") or 0) >= 3 and v.get("mediana_dias"):
                e = {"lt": v["mediana_dias"], "p90": v["p90_dias"], "src": "pedido→bodega medido · %s n=%d" % (k, v["n"])}; break
        if not e:
            embs = [LTD[k]["componentes"]["emb_a_levante"] for k in keys if "emb_a_levante" in (LTD[k].get("componentes") or {})]
            if embs and PROD_G:
                n = sum(x["n"] for x in embs)
                med = sum(x["mediana"] * x["n"] for x in embs) / n; p9 = max(x["p90"] for x in embs)
                e = {"lt": PROD_G["mediana"] + med, "p90": PROD_G["p90"] + p9,
                     "src": "producción grupo (%d d) + embarque→levante %s (n=%d)" % (PROD_G["mediana"], "/".join(keys), n)}
            elif PROD_G and EMB_G:
                e = {"lt": PROD_G["mediana"] + EMB_G["mediana"], "p90": PROD_G["p90"] + EMB_G["p90"],
                     "src": "producción + embarque→levante del grupo (sin histórico del proveedor)"}
            else:
                e = {"lt": LT_DEFAULT, "p90": LT_DEFAULT + 30, "src": "supuesto declarado"}
        e = {"lt": round(e["lt"]), "p90": round(e["p90"]), "src": e["src"]}
        LT_PROV[prov] = e
    extra = 10 if pais == "CO" else 0   # supuesto declarado: Colombia +10 d (Buenaventura/terrestre)
    sig = max(0.0, (e["p90"] - e["lt"]) / 1.2816)
    return {"lt": e["lt"] + extra, "lt_p90": e["p90"] + extra, "lt_sd": round(sig, 1),
            "src": e["src"] + (" · +10 d Colombia" if extra else "")}

# ---------------------------------------------------------------- cálculo por SKU
def cvar(xs):
    n = len(xs); mu = sum(xs) / n if n else 0
    if mu <= 0: return None
    return math.sqrt(sum((x - mu) ** 2 for x in xs) / n) / mu

QUINCENAS = []
d0 = HOY.replace(day=1 if HOY.day < 16 else 16)
for i in range(14):
    QUINCENAS.append(d0.isoformat())
    d0 = d0.replace(day=16) if d0.day == 1 else (d0.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)

def quincena_de(fecha):
    q = fecha.replace(day=1 if fecha.day < 16 else 16)
    return q.isoformat()

paises_out = {}
for pais in ("EC", "CO", "CR"):
    skus = set(serie[pais]) | {k for k, v in stock[pais].items() if v["q"] > 0 or v.get("otros")}
    meses_dato = sorted({m for s in serie[pais].values() for m in s["u"]})
    v12 = [m for m in VENT12 if (not meses_dato) or m >= meses_dato[0]]
    n12 = max(1, len(v12))
    items = []
    for k in skus:
        inf = info.get(k, {"cod": k, "nombre": "", "cat": "—", "pid": None})
        cod = inf["cod"] or k
        if NO_PLAN_COD.search(cod) or NO_PLAN_NOMBRE.search(inf["nombre"]) or NO_PLAN_CAT.search(inf["cat"] or ""): continue
        s = serie[pais].get(k, {"u": {}, "v": {}})
        u12 = [max(0.0, s["u"].get(m, 0)) for m in v12]
        # Venta de proyecto: un mes que concentra >50 % del año con otros meses de venta se
        # reemplaza (solo para el pronóstico) por la mediana de los demás meses con venta.
        proyecto = None
        nz = [x for x in u12 if x > 0]
        if len(nz) >= 2 and max(u12) > 0.5 * sum(u12) and max(u12) >= 5:
            i = u12.index(max(u12)); otros = sorted(x for j, x in enumerate(u12) if x > 0 and j != i)
            proyecto = {"mes": v12[i], "uds": u12[i]}
            u12 = u12[:i] + [otros[len(otros) // 2]] + u12[i + 1:]
        elif len(nz) == 1 and nz[0] >= 5:
            proyecto = {"mes": v12[u12.index(nz[0])], "uds": nz[0]}
        v12v = sum(s["v"].get(m, 0) for m in v12)
        u6 = u12[-6:] if len(u12) >= 6 else u12
        u3 = u12[-3:]
        d12 = sum(u12) / n12; d6 = sum(u6) / max(1, len(u6)); d3 = sum(u3) / max(1, len(u3))
        base = 0.6 * d6 + 0.4 * d12
        meses_venta = sum(1 for x in u12 if x > 0)
        cv = cvar(u12) if meses_venta >= 3 else None
        xyz = None if cv is None else ("X" if cv < 0.5 else "Y" if cv <= 1.0 else "Z")
        sd = statistics.pstdev(u12) if len(u12) > 1 else 0
        hist_tot = sum(s["u"].values()); ult_venta = max([m for m, u in s["u"].items() if u > 0], default=None)
        st_ = stock[pais].get(k, {"q": 0, "res": 0, "otros": {}})
        tr = transito[pais].get(k, [])
        tr_u = sum(t["uds"] for t in tr)
        cu = costo_u(pais, k)
        precio = (v12v / sum(u12)) if sum(u12) > 0 else None
        items.append({"k": k, "cod": cod, "nombre": inf["nombre"], "cat": inf["cat"],
                      "prov": proveedor(k, inf["nombre"]),
                      "u12": [round(x, 1) for x in u12], "meses": v12, "v12": round(v12v, 2),
                      "d12": round(d12, 2), "d6": round(d6, 2), "d3": round(d3, 2), "base": round(base, 3),
                      "cv": None if cv is None else round(cv, 2), "xyz": xyz, "meses_venta": meses_venta,
                      "sd": round(sd, 2), "hist_u": round(hist_tot, 1), "ult_venta": ult_venta,
                      "stock": round(st_["q"], 1), "reservado": round(st_["res"], 1),
                      "transito": round(tr_u, 1), "tr_det": tr, "costo_u": round(cu, 2),
                      "precio_u": None if precio is None else round(precio, 2),
                      "stock_val": round(max(0, st_["q"]) * cu, 2), "proyecto": proyecto,
                      "stock_otros": {k2: round(v2, 1) for k2, v2 in st_.get("otros", {}).items()},
                      "stock_otros_u": round(sum(st_.get("otros", {}).values()), 1),
                      "stock_otros_val": round(max(0, sum(st_.get("otros", {}).values())) * cu, 2)})
    # ABC por valor de venta 12 m (Pareto 80/95), igual que el tablero
    tot = sum(max(0, x["v12"]) for x in items); ac = 0
    for x in sorted(items, key=lambda x: -x["v12"]):
        if x["v12"] <= 0: x["abc"] = "C"; continue
        ac += x["v12"]; p = ac / tot if tot else 1
        x["abc"] = "A" if p <= 0.80 else "B" if p <= 0.95 else "C"
    # política, punto de pedido y fecha límite
    for x in items:
        cls = x["abc"] + (x["xyz"] or ("0" if x["meses_venta"] == 0 else "-"))
        x["clase"] = cls
        lt = lt_de(x["prov"], pais); x.update(lt)
        disp = max(0.0, x["stock"] - x["reservado"])
        ip = disp + x["transito"]
        x["ip"] = round(ip, 1)
        dd = x["base"] / 30.0
        # demanda estacional esperada en el horizonte LT + R
        hz = x["lt"] + REVIEW_D
        dem_hz, dia = 0.0, HOY
        for i in range(int(hz)):
            dia = HOY + datetime.timedelta(days=i); dem_hz += dd * SEAS[dia.month]
        dem_lt = dem_hz * x["lt"] / hz if hz else 0
        viejo = (x["ult_venta"] or "0000") < mes_add(ULT, -6)
        if pais == "CR" and x["meses_venta"] < 3:
            politica = "bajo pedido"; z = 0    # Costa Rica: mercado en arranque, ventas por proyecto
        elif x["meses_venta"] == 0:
            politica = "liquidar" if x["stock"] > 0 else ("descontinuado" if x["hist_u"] > 0 else "inactivo"); z = 0
        elif x["stock"] <= 0 and x["transito"] <= 0 and viejo:
            politica = "descontinuado"; z = 0
        elif x["abc"] == "C" and (cls.endswith("Z") or cls.endswith("-")):
            politica = "bajo pedido"; z = 0
        elif x["meses_venta"] == 1 and x["proyecto"]:
            politica = "bajo pedido"; z = 0
        elif cls.endswith("-"):
            politica = "reponer con cautela"; z = 1.0
        else:
            politica = "reponer"; z = Z.get(cls, 1.0)
        # SS = z·√(T/30·σd² + (d·σLT)²): cubre la variabilidad de la demanda y la del lead time
        ss = z * math.sqrt((hz / 30.0) * x["sd"] ** 2 + (dd * x["lt_sd"]) ** 2)
        x["z"] = z; x["ss"] = round(ss, 1); x["dem_lt"] = round(dem_lt, 1); x["rop"] = round(dem_lt + ss, 1)
        x["S"] = round(dem_hz + ss, 1)
        x["politica"] = politica
        x["cob_d"] = None if dd <= 0 else round(disp / dd)
        x["cob_ip_d"] = None if dd <= 0 else round(ip / dd)
        x["salud"] = ("quiebre" if x["stock"] <= 0 and x["d12"] > 0 else "inerte" if x["stock"] <= 0
                      else "muerto" if x["meses_venta"] == 0 else "riesgo" if (x["cob_d"] or 0) < INV_POL["riesgo_d"]
                      else "sobre" if (x["cob_d"] or 0) > INV_POL["sobre_d"] else "sano")
        x["dormido"] = round(x["stock_val"] if x["salud"] == "muerto" else
                             max(0, x["stock"] - INV_POL["objetivo_d"] * dd) * x["costo_u"] if x["salud"] == "sobre" else 0, 2)
        # cuándo cruza el punto de pedido (días desde hoy) y cuánto pedir
        if politica in ("reponer", "reponer con cautela") and dd > 0:
            dias = (ip - x["rop"]) / (dd * SEAS[HOY.month])
            limite = HOY + datetime.timedelta(days=math.floor(dias))
            qty = max(0.0, x["S"] - ip) if dias <= REVIEW_D else max(0.0, x["S"] - x["rop"])
            x["dias_limite"] = round(dias); x["fecha_limite"] = limite.isoformat()
            x["qty"] = math.ceil(qty) if qty > 0 else math.ceil(x["S"] - x["rop"]) or 1
            x["quiebre_est"] = (HOY + datetime.timedelta(days=round(disp / dd))).isoformat() if disp > 0 else HOY.isoformat()
            x["llegada_si_hoy"] = (HOY + datetime.timedelta(days=x["lt"])).isoformat()
            x["hueco_d"] = max(0, x["lt"] - round(ip / dd))
            x["urg"] = ("atrasada" if dias < 0 else "esta quincena" if dias <= REVIEW_D else "próxima quincena"
                        if dias <= 2 * REVIEW_D else "planificar" if dias <= 120 else "cubierto")
            x["quincena"] = QUINCENAS[0] if dias <= 0 else quincena_de(limite)
            x["venta_perdida_mes"] = round(dd * 30 * (x["precio_u"] or 0), 0) if x["stock"] <= 0 else 0
        else:
            x["dias_limite"] = None; x["fecha_limite"] = None; x["qty"] = 0; x["urg"] = "sin reposición"
            x["quincena"] = None; x["hueco_d"] = 0; x["venta_perdida_mes"] = 0
        # Política del plan Thor (mar/ago-2026): cobertura objetivo 8 meses (6 demanda + 2 SS), >8 = no comprar
        x["qty_8m"] = (max(0, math.ceil(8 * x["base"] - ip)) if x["politica"] in ("reponer", "reponer con cautela") else 0)
        etas = sorted(t["eta"] for t in x["tr_det"] if t.get("eta"))
        x["eta"] = etas[0] if etas else None
        if x["eta"] and dd > 0 and x["transito"] > 0:
            llega = (datetime.date.fromisoformat(x["eta"]) - HOY).days
            x["sin_stock_antes_eta_d"] = max(0, llega - round(disp / dd))
        else:
            x["sin_stock_antes_eta_d"] = 0
        x["valor_oc"] = round(x["qty"] * (precio_compra.get((pais, x["k"])) or x["costo_u"]), 2)
    for x in items:
        f = []
        if x.get("proyecto"): f.append("Venta de proyecto excluida del pronóstico: %s uds en %s" % (round(x["proyecto"]["uds"]), x["proyecto"]["mes"]))
        if x["k"] in ("IGW15", "S7", "S9", "IG35", "IG36", "IGBW", "TMO30H", "TEW30ES") and pais == "EC":
            f.append("Código con cruces de facturación en Perseo (informe jul-2026): validar demanda")
        if x["d3"] > 1.6 * max(x["d12"], 0.1) and x["d12"] > 0.5: f.append("Acelera: últimos 3 meses %.1f/mes vs %.1f/mes del año" % (x["d3"], x["d12"]))
        if x["d12"] > 0.5 and x["d3"] < 0.4 * x["d12"]: f.append("Desacelera o quiebre: últimos 3 meses %.1f/mes vs %.1f/mes del año" % (x["d3"], x["d12"]))
        if x["stock"] <= 0 and x["d12"] > 0: f.append("Sin stock: la venta reciente puede estar subestimada por el quiebre")
        x["flags"] = f
    items.sort(key=lambda x: (x["dias_limite"] if x["dias_limite"] is not None else 10**6, -x["v12"]))
    paises_out[pais] = {"items": items, "ventana": v12, "meses_dato": meses_dato,
                        "moneda": "COP" if pais == "CO" else "USD",
                        "venta12": round(tot, 2), "excluido_no_plan": round(excluidos[pais], 2)}

# ---------------------------------------------------------------- rebalanceo entre compañías
# Exceso = stock sobre la cobertura objetivo (90 d) del país que sobra; déficit = lo que le falta al otro
# para llegar a su nivel S. Mercadería de origen chino: sin preferencia CAN, el traslado paga
# aranceles otra vez en destino. Se propone, no se decide: comparar contra importación nueva.
rebal = []
idx_p = {p: {x["k"]: x for x in b["items"]} for p, b in paises_out.items()}
for k in set(idx_p["EC"]) & set(idx_p["CO"]):
    for src, dst in (("CO", "EC"), ("EC", "CO")):
        a, b = idx_p[src][k], idx_p[dst][k]
        if b["politica"] not in ("reponer", "reponer con cautela") or b["ip"] >= b["rop"]: continue
        da = a["base"] / 30.0
        exceso = a["stock"] - a["reservado"] - max(a["S"], INV_POL["objetivo_d"] * da)
        falta = b["S"] - b["ip"]
        q = math.floor(min(exceso, falta))
        if q >= 1:
            rebal.append({"k": k, "cod": a["cod"], "nombre": a["nombre"], "de": src, "a": dst, "uds": q,
                          "stock_origen": a["stock"], "cob_origen_d": a["cob_d"], "ip_destino": b["ip"],
                          "rop_destino": b["rop"], "costo_u_origen": a["costo_u"],
                          "evita_compra_usd": round(q * (b["costo_u"] or 0), 2)})
            b["rebal"] = {"de": src, "uds": q}
rebal.sort(key=lambda r: -r["evita_compra_usd"])

# ---------------------------------------------------------------- consolidación por proveedor (próximos 30 días)
consol = []
for pais, b in paises_out.items():
    g = collections.defaultdict(list)
    for x in b["items"]:
        if x["urg"] in ("atrasada", "esta quincena", "próxima quincena"): g[x["prov"]].append(x)
    for prov, xs in g.items():
        neto = [max(0, x["qty"] - (x.get("rebal") or {}).get("uds", 0)) for x in xs]
        consol.append({"pais": pais, "prov": prov, "n": len(xs), "uds": sum(neto),
                       "valor": round(sum(n * (x["valor_oc"] / x["qty"] if x["qty"] else 0) for n, x in zip(neto, xs)), 2),
                       "lt": xs[0]["lt"], "skus": [x["cod"] for x in xs][:40],
                       "fecha_limite": min(x["fecha_limite"] for x in xs)})
consol.sort(key=lambda c: (c["pais"], -c["valor"]))

# ---------------------------------------------------------------- pipeline de importaciones (registro)
pipe = []
for x in IMPOS:
    if x.get("etapa") == "cerrada": continue
    pipe.append({"id": x["id"], "pais": x.get("pais"), "nombre": x.get("nombre"), "proveedor": x.get("proveedor"),
                 "etapa": x.get("etapa"), "fecha_dai": x.get("fecha_dai"), "saldo": x.get("saldo_odoo"),
                 "alertas": [h["texto"] for h in (x.get("hallazgos") or []) if not h.get("resuelto")][:3]})

# demanda mensual agregada por país (para el gráfico de historia)
hist = {}
for pais in ("EC", "CO", "CR"):
    c = collections.Counter(); cu = collections.Counter()
    for s in serie[pais].values():
        for m, v in s["v"].items(): c[m] += v
        for m, u in s["u"].items(): cu[m] += u
    hist[pais] = [{"m": m, "v": round(c[m], 2), "u": round(cu[m], 1)} for m in sorted(c)]

import dp_propuestas
# Catálogo comprable con la foto de planificación por país, para que una línea agregada a mano en una orden
# muestre lo mismo que una sugerida. Sin historial de venta: stock y tránsito reales, venta 0.
CATALOGO = dp_propuestas.catalogo(O)
_idx_items = {p: {x["k"]: x for x in b["items"]} for p, b in paises_out.items()}
for c in CATALOGO:
    k = canon(c["cod"])[0][0]; c["info"] = {}
    for pais in ("EC", "CO"):
        x = _idx_items[pais].get(k)
        if x:
            c["info"][pais] = {f: x.get(f) for f in ("stock", "transito", "eta", "base", "d12", "d3", "clase", "qty", "qty_8m",
                                                     "urg", "politica", "salud", "cob_d", "sin_stock_antes_eta_d", "stock_otros_u",
                                                     "rop", "lt", "rebal")}
        else:
            s_ = stock[pais].get(k, {"q": 0, "res": 0, "otros": {}}); tr = transito[pais].get(k, [])
            etas = sorted(t["eta"] for t in tr if t.get("eta"))
            c["info"][pais] = {"stock": round(s_["q"], 1), "transito": round(sum(t["uds"] for t in tr), 1),
                               "eta": etas[0] if etas else None, "base": 0, "d12": 0, "d3": 0, "clase": None, "qty": 0,
                               "qty_8m": 0, "urg": "sin historial", "politica": "sin historial de venta",
                               "stock_otros_u": round(sum(s_.get("otros", {}).values()), 1)}
PROPUESTAS = dp_propuestas.construir(O, paises_out, {k: v for k, v in ODOO_BY_NORM.items()}, HOY, QUINCENAS[0])

out = {"meta": {"generado": datetime.datetime.now().isoformat(timespec="minutes"), "hoy": HOY.isoformat(),
                "ventana12": VENT12, "review_d": REVIEW_D, "inv_pol": INV_POL, "z": Z, "lt_default": LT_DEFAULT,
                "corte_ec": CORTE_EC, "quincenas": QUINCENAS, "seas": SEAS, "seas_raw": idx,
                "perseo": {"docs": len(P), "desde": min(f["emision"] for f in P), "hasta": max(f["emision"] for f in P),
                           "nc": nc_total, "nc_devolucion_total": nc_full},
                "co_drive_filas": co_drive, "lt_prov": LT_PROV,
                "fuentes": ["Perseo API facturas_consulta (EC may-2021 → jul-2026)",
                            "Odoo principal: stock.quant, facturas de venta, OC (EC ago-2026+, CO abr-2026+, CR)",
                            "Control de Importaciones (registro del artefacto)",
                            "Drive VICOMER LOGISTICA: reportes de importaciones, mínimos, plan Thor"],
                "politicas_drive": DRV.get("politicas_texto", []), "notas_drive": DRV.get("notas", []),
                "minimos": DRV.get("minimos", []), "pedidos_planificados": DRV.get("pedidos_planificados", []),
                "imports_drive": DRV.get("imports", [])},
       "paises": paises_out, "pipeline": pipe, "hist": hist, "rebal": rebal, "consol": consol,
       "sin_detalle": SIN_DETALLE, "transito_registro": TR_REG,
       "propuestas": PROPUESTAS, "catalogo_compra": CATALOGO, "control": {"corte": CTRL_META, "lineas": CTRL, "ops_sin_detalle": CTRL_SIN, "consistencia": CONSIST}}
(D / "plan.json").write_text(json.dumps(out, ensure_ascii=False, default=str))
for pais, b in paises_out.items():
    it = b["items"]
    print(pais, "skus", len(it), "venta12", round(b["venta12"]), "| atrasadas", sum(1 for x in it if x["urg"] == "atrasada"),
          "esta q", sum(1 for x in it if x["urg"] == "esta quincena"), "| quiebres", sum(1 for x in it if x["salud"] == "quiebre"),
          "muertos", sum(1 for x in it if x["salud"] == "muerto"), "dormido", round(sum(x["dormido"] for x in it)))
print("estacionalidad", SEAS); print("NC", nc_total, "devol total", nc_full, "CO drive", co_drive)

#!/usr/bin/env python3
"""Radar de importaciones — arma los datasets del tablero a partir de las consultas Cobus.

Entrada : Radar/data/<fecha>/q*.json (salida de `cobus_radar.py extraer`)
Salida  : Radar/data/<fecha>/out/*.json  (un arreglo de filas por archivo)

Reglas:
  * Cifras = FOB declarado en aduana (USD). Es un PISO del precio real: la subvaloración
    es frecuente (ver INFORME_EJECUTIVO_IMPORTACIONES.md). Se marca en el tablero.
  * Nada se inventa: si una consulta falló, su bloque queda vacío y se lista en 'calidad'.
  * Las alertas se calculan aquí con los umbrales de radar_reglas.json.

Uso: python3 Radar/radar_build.py 2026-12-03
"""
import json, re, sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
REGLAS = json.loads((HERE / "radar_reglas.json").read_text(encoding="utf-8"))
FOB = {"Colombia": "fob_dolars", "Ecuador": "valor_fob", "Costa Rica": "valor_fob"}
UND = {"Colombia": "cantidad", "Ecuador": "unidades", "Costa Rica": None}


def norm(s):
    return re.sub(r"\s+", " ", str(s or "").upper().replace(".", " ").replace(",", " ")).strip()


def marca_canonica(s):
    """Unifica variantes de escritura: 'WHIRLPOOL ) ( PCE)' -> WHIRLPOOL, 'THOR KITCHEN' -> THOR."""
    m = re.sub(r"[^A-Z0-9 ]", " ", norm(s))
    m = re.sub(r"\b(PCE|PCS|UND|UNIDADES|SIN MARCA|S M|N A)\b", " ", m)
    m = re.sub(r"\s+", " ", m).strip()
    if not m:
        return "SIN MARCA"
    for k, v in REGLAS["competidores_foco"].items():
        if not k.startswith("_") and any(re.search(r"\b" + re.escape(norm(a)) + r"\b", m) for a in v["alias"]):
            return k
    for p in REGLAS["marcas_propias"]:
        if re.search(r"\b" + p + r"\b", m):
            return p
    return m


def cargar(carpeta):
    qs = {}
    for f in sorted(carpeta.glob("q*.json")):
        j = json.loads(f.read_text(encoding="utf-8"))
        qs[j["id"]] = j
    return qs


def filas(q):
    if not q or q["status"] != 200:
        return []
    return q["respuesta"].get("data") or []


def num(x):
    try:
        return round(float(x or 0), 2)
    except Exception:
        return 0.0


def etiqueta_importador(pais, ident, nombre):
    """cliente / propio / foco / otro — por id fiscal (sin dígito de verificación) o nombre."""
    ident = str(ident or "").lstrip("0")
    cli = REGLAS["anillos"]["2_clientes"]["ids"].get(pais, {})
    for n, i in cli.items():
        if i.lstrip("0") == ident or norm(n) in norm(nombre):
            return "Cliente"
    for n, i in REGLAS["grupo_propio_ids"].get(pais, {}).items():
        if i.lstrip("0") == ident:
            return "Grupo VICOMER"
    nn = norm(nombre)
    for mk, v in REGLAS["competidores_foco"].items():
        if mk.startswith("_"):
            continue
        if any(norm(a) in nn for a in v["alias"]):
            return "Competidor foco"
    return "Otro"


def build(fecha):
    carpeta = HERE / "data" / fecha
    out = carpeta / "out"
    out.mkdir(exist_ok=True)
    qs = cargar(carpeta)
    grupos = {k: v for k, v in REGLAS["partidas_hs"].items() if not k.startswith("_")}
    foco = [k for k in REGLAS["competidores_foco"] if not k.startswith("_")]
    propias = REGLAS["marcas_propias"]
    periodos = {}
    calidad = []
    for qid, q in qs.items():
        r = q["query"]["dateRange"]
        periodos[(q["pais"], q["periodo"])] = f'{r["start"]} a {r["end"]}'
        if q["status"] != 200:
            calidad.append({"consulta": qid, "estado": f'HTTP {q["status"]}',
                            "detalle": str(q["respuesta"].get("code") or q["respuesta"].get("error"))[:120]})

    # 1) Mercado por categoría ------------------------------------------------
    marcas, importadores, totales = [], [], []
    for qid, q in qs.items():
        p = qid.split("|")
        if p[1] != "mkt":
            continue
        pais, cat, eje, per = p[0], p[2], p[3], p[4]
        if q["status"] == 200 and eje == "imp":
            t = {x["field"]: x["value"] for x in q["respuesta"].get("totals", [])}
            totales.append({"pais": pais, "periodo": per, "categoria": cat,
                            "fob_usd": num(t.get(FOB[pais])), "registros": int(t.get("count") or 0),
                            "importadores": int(q["respuesta"].get("totalRows") or 0)})
        for d in filas(q):
            base = {"pais": pais, "periodo": per, "categoria": cat,
                    "fob_usd": num(d.get(FOB[pais])), "registros": int(d.get("count") or 0)}
            if UND[pais]:
                base["unidades"] = num(d.get(UND[pais]))
            if eje == "marca":
                m = marca_canonica(d.get("label"))
                base["marca"] = m
                base["tipo"] = ("Marca propia" if m in propias else
                                "Competidor foco" if any(norm(a) == m or norm(a) in m
                                                         for k in foco for a in REGLAS["competidores_foco"][k]["alias"])
                                else "Otra")
                marcas.append(base)
            else:
                base["importador"] = str(d.get("label") or "").strip()
                base["id_fiscal"] = str(d.get("key") or "").lstrip("0")
                base["tipo"] = etiqueta_importador(pais, base["id_fiscal"], base["importador"])
                importadores.append(base)

    # 2) Marcas foco y propias ---------------------------------------------------
    mes, modelos, foco_imp, foco_prov = [], [], [], []
    for qid, q in qs.items():
        p = qid.split("|")
        if p[1] != "brand":
            continue
        pais, mk, eje, per = p[0], p[2], p[3], p[4]
        tipo = "Marca propia" if mk in propias else "Competidor foco"
        for d in filas(q):
            row = {"pais": pais, "marca": mk, "tipo": tipo, "fob_usd": num(d.get(FOB[pais])),
                   "registros": int(d.get("count") or 0)}
            if UND[pais]:
                row["unidades"] = num(d.get(UND[pais]))
            lab = str(d.get("label") or "").strip()
            if eje == "mes":
                row.update(mes=lab[:7], periodo=per)
                mes.append(row)
            elif eje == "modelo":
                row["modelo"] = lab or "SIN MODELO"
                u = row.get("unidades") or 0
                row["fob_unitario"] = round(row["fob_usd"] / u, 2) if u else None
                modelos.append(row)
            elif eje == "imp":
                row.update(importador=lab, id_fiscal=str(d.get("key") or "").lstrip("0"))
                row["tipo_importador"] = etiqueta_importador(pais, row["id_fiscal"], lab)
                foco_imp.append(row)
            elif eje == "prov":
                row["proveedor"] = lab
                foco_prov.append(row)

    # 3) Clientes clave ------------------------------------------------------------
    clientes = []
    for qid, q in qs.items():
        p = qid.split("|")
        if p[1] != "cli":
            continue
        pais, cli, per = p[0], p[2], p[4]
        for d in filas(q):
            m = marca_canonica(d.get("label"))
            row = {"pais": pais, "cliente": cli, "periodo": per, "marca": m, "fob_usd": num(d.get(FOB[pais])),
                   "registros": int(d.get("count") or 0)}
            if UND[pais]:
                row["unidades"] = num(d.get(UND[pais]))
            row["marca_tipo"] = ("Marca propia" if m in propias else
                                 "Competidor foco" if any(norm(a) in m for k in foco
                                                          for a in REGLAS["competidores_foco"][k]["alias"]) else "Otra")
            clientes.append(row)

    # 4) Alertas ------------------------------------------------------------------
    A = REGLAS["alertas"]
    alertas = []

    def alerta(sev, tipo, pais, sujeto, texto, valor=None):
        alertas.append({"severidad": sev, "tipo": tipo, "pais": pais, "sujeto": sujeto,
                        "detalle": texto, "valor_usd": valor})

    # 4a) Cliente que importa directo en nuestras categorías
    por_cli = defaultdict(lambda: {"Y1": 0.0, "Y0": 0.0, "foco": 0.0, "marcas": defaultdict(float)})
    for r in clientes:
        k = (r["pais"], r["cliente"])
        por_cli[k][r["periodo"]] += r["fob_usd"]
        if r["periodo"] == "Y1":
            por_cli[k]["marcas"][r["marca"]] += r["fob_usd"]
            if r["marca_tipo"] == "Competidor foco":
                por_cli[k]["foco"] += r["fob_usd"]
    for (pais, cli), v in por_cli.items():
        if v["Y1"] <= 0:
            continue
        top = sorted(v["marcas"].items(), key=lambda x: -x[1])[:3]
        txt = (f"Importó USD {v['Y1']:,.0f} FOB directo en nuestras categorías (12m; año previo USD {v['Y0']:,.0f}). "
               f"Marcas principales: " + ", ".join(f"{m} ({x:,.0f})" for m, x in top))
        if v["foco"] > 0:
            txt += f". De eso, USD {v['foco']:,.0f} en marcas foco (Midea/Teka/KitchenAid/Whirlpool)."
        alerta("Crítica", "Cliente importa directo", pais, cli, txt, round(v["Y1"], 2))

    # 4b) Nuevos entrantes y aceleración por categoría (importadores)
    idx = defaultdict(dict)
    for r in importadores:
        idx[(r["pais"], r["categoria"], r["id_fiscal"] or r["importador"])][r["periodo"]] = r
    tot = {(t["pais"], t["categoria"], t["periodo"]): t["fob_usd"] for t in totales}
    crec = A["aceleracion"]["crecimiento_trimestre_yoy"]
    pp_min = A["aceleracion"].get("ganancia_participacion_pp", 1.0)
    part_min = A["nuevo_entrante"].get("participacion_min_pct", 0.5)
    tiene_y0 = {(r["pais"], r["categoria"]) for r in importadores if r["periodo"] == "Y0"}
    for (pais, cat, _), v in idx.items():
        y1, y0 = v.get("Y1"), v.get("Y0")
        t1, t0 = tot.get((pais, cat, "Y1")), tot.get((pais, cat, "Y0"))
        if not y1 or not t1 or not t0 or (pais, cat) not in tiene_y0 or y1["tipo"] == "Grupo VICOMER":
            continue
        if any(x in norm(y1["importador"]) for x in A.get("excluir_importadores", {}).get("patrones", [])):
            continue
        s1 = y1["fob_usd"] / t1 * 100
        s0 = (y0["fob_usd"] / t0 * 100) if y0 else 0.0
        if not y0 and s1 >= part_min:
            alerta("Alta", "Nuevo entrante", pais, y1["importador"],
                   f"{cat}: sin importaciones el año previo (o fuera del top 100); 12m: USD {y1['fob_usd']:,.0f} FOB "
                   f"= {s1:.1f}% del mercado.", y1["fob_usd"])
        elif y0 and s1 - s0 >= pp_min and y1["fob_usd"] >= y0["fob_usd"] * (1 + crec):
            alerta("Alta", "Gana participación", pais, y1["importador"],
                   f"{cat}: {s0:.1f}% → {s1:.1f}% del mercado (USD {y0['fob_usd']:,.0f} → {y1['fob_usd']:,.0f} FOB, "
                   f"+{(y1['fob_usd'] / y0['fob_usd'] - 1) * 100:,.0f}%; mercado "
                   f"{(t1 / t0 - 1) * 100:+.0f}%).", y1["fob_usd"])

    # 4c) Marcas foco: crecimiento interanual por país
    tot_mes = defaultdict(lambda: {"Y1": 0.0, "Y0": 0.0})
    for r in mes:
        tot_mes[(r["pais"], r["marca"])][r["periodo"]] += r["fob_usd"]
    for (pais, mk), v in tot_mes.items():
        if mk in propias or not v["Y0"]:
            continue
        g = v["Y1"] / v["Y0"] - 1
        if g >= crec:
            alerta("Alta", "Marca foco acelera", pais, mk,
                   f"FOB 12m USD {v['Y1']:,.0f} vs USD {v['Y0']:,.0f} el año previo (+{g * 100:,.0f}%).", v["Y1"])

    # 4d) Proveedores propios vendiendo a competidores
    for prov in REGLAS["anillos"]["3_proveedores"]["lista"]:
        for r in foco_prov:
            if r["marca"] in propias:  # nuestra propia compra (p. ej. Hyxion -> THOR via VINTRAL)
                continue
            if norm(prov) in norm(r["proveedor"]):
                alerta("Crítica", "Proveedor propio vende a competidor", r["pais"], r["proveedor"],
                       f"Embarca {r['marca']} por USD {r['fob_usd']:,.0f} FOB (12m).", r["fob_usd"])

    # 4e) Stock pre-temporada: mes con > 2x el promedio de la marca
    mult = A["stock_pre_temporada"]["multiplo_promedio"]
    serie = defaultdict(list)
    for r in mes:
        if r["periodo"] == "Y1":
            serie[(r["pais"], r["marca"])].append(r)
    for (pais, mk), rs in serie.items():
        if mk in propias or len(rs) < 4:
            continue
        prom = sum(r["fob_usd"] for r in rs) / 12
        ult = sorted(rs, key=lambda r: r["mes"])[-3:]
        for r in ult:
            if prom and r["fob_usd"] >= prom * mult:
                alerta("Media", "Pico de importación", pais, mk,
                       f"{r['mes']}: USD {r['fob_usd']:,.0f} FOB, {r['fob_usd'] / prom:,.1f}× su promedio mensual.",
                       r["fob_usd"])

    orden = {"Crítica": 0, "Alta": 1, "Media": 2}
    alertas.sort(key=lambda a: (orden[a["severidad"]], -(a["valor_usd"] or 0)))

    meta = [{"pais": p, "periodo": per, "rango": rng} for (p, per), rng in sorted(periodos.items())]

    salidas = {
        "mercado_totales": totales, "mercado_marcas": marcas, "mercado_importadores": importadores, "foco_mensual": mes,
        "foco_modelos": modelos, "foco_importadores": foco_imp, "foco_proveedores": foco_prov,
        "clientes_importan": clientes, "alertas": alertas, "periodos": meta, "calidad": calidad,
    }
    for k, v in salidas.items():
        for i, x in enumerate(v):  # clave única por fila (tablas del tablero)
            x["clave"] = f"{k[:3]}{i:05d}"
        print(f"{k:22s} {len(v):5d} filas")
    paquete = {"generado": fecha, "fuente": "Cobus InfoAduana 4.0 (FOB declarado, USD)", **salidas}
    f = out / f"radar_{fecha}.json"
    f.write_text(json.dumps(paquete, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"-> {f.relative_to(HERE.parent)} ({f.stat().st_size:,} bytes)")
    return f


if __name__ == "__main__":
    build(sys.argv[1])

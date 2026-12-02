#!/usr/bin/env python3
"""dp_fob_drive.py · Convierte la lectura de precios FOB de Drive (data/dp/fob_drive.json: PI, facturas
comerciales, OC y costeos) en la referencia que usa el asistente: Planificacion/parametros/fob_referencia.json.

Regla: por SKU y proveedor gana el documento DE PROVEEDOR más reciente (PI, factura comercial, OC). Un costeo
solo se usa si no hay documento de proveedor, y queda marcado. No se promedia ni se estima nada.
Uso: python3 Planificacion/dp_fob_drive.py
"""
import json, re, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "dp" / "fob_drive.json"
DST = ROOT / "Planificacion" / "parametros" / "fob_referencia.json"
norm = lambda s: re.sub(r"[\s\-_\.]", "", (s or "").upper())
# código del documento → código de Odoo (mismos alias que dp_modelo / dp_transito)
ALIAS = {"HRG4808U": "HRG4808ULP", "HRG4808LP": "HRG4808ULP", "IG500": "IG500P", "SK500P": "IG500P",
         "IG35P": "IG35", "SK35C": "IG35", "TRG3601LP": "TRG3601", "TRG3601LPTM": "TRG3601",
         "HRT4806ULP": "HRT4806UM1", "HRT3618ULP": "HRT3618UM1", "HRT3606ULP": "HRT3618UM1", "TMO30": "TMO30H",
         "M970": "H9", "MINIBW": "IGMINI", "IGMINIBW": "IGMINI"}
PARTNER = {"HYXION": 525, "HICON": 6613, "SNOOKER": 6694, "CHUANGLI": 6694, "NINGBO HAWK": 6695, "HAWK": 6695}
DOC_PROV = {"PI", "factura comercial", "OC"}


def main():
    d = json.loads(SRC.read_text())
    best = {}
    for p in d["precios"]:
        part = PARTNER.get((p.get("proveedor") or "").upper())
        if not part or not p.get("fob_usd") or p.get("tipo") not in DOC_PROV | {"costeo"}: continue
        k = norm(ALIAS.get(norm(p["sku"]), norm(p["sku"])))
        k = norm(ALIAS.get(k, k))
        rank = (p["tipo"] in DOC_PROV, p.get("fecha_doc") or "")
        key = "%s|%d" % (k, part)
        if key not in best or rank > best[key]["_rank"]:
            best[key] = {"sku": k, "partner_id": part, "fob_usd": float(p["fob_usd"]), "fecha_doc": p.get("fecha_doc"),
                         "documento": p["documento"] + ("" if p["tipo"] in DOC_PROV else " · costeo, confirmar con PI"),
                         "tipo": p["tipo"], "sku_doc": p.get("sku_doc"), "drive_id": p.get("drive_id"), "_rank": rank}
    for v in best.values(): v.pop("_rank")
    out = {"_nota": "FOB USD por SKU|proveedor leído de Drive (solo lectura). Documento de proveedor más reciente; costeo solo como respaldo y marcado.",
           "generado": datetime.date.today().isoformat(), "notas_lectura": d.get("notas", []), "por_sku": dict(sorted(best.items()))}
    DST.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(len(best), "precios SKU|proveedor →", DST)


if __name__ == "__main__":
    main()

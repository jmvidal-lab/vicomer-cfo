#!/usr/bin/env python3
"""dp_perseo.py · Descarga el histórico completo de Perseo (Ecuador, may-2021 → jul-2026, con detalle
por ítem) a data/dp/perseo_fact_full.json.gz. Perseo quedó congelado en la migración (2026-08-01): el
archivo solo cambia si alguien corrige un documento viejo. Solo lectura."""
import os, json, gzip, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
key = os.environ.get("PERSEO_API_KEY") or (Path.home() / ".perseo_apikey").read_text().strip()
req = urllib.request.Request("https://perseo-data-c1.app/api/facturas_consulta",
                             data=json.dumps({"api_key": key, "dias": 2400, "generarpdf": False}).encode(),
                             headers={"Content-Type": "application/json"}, method="POST")
d = json.loads(urllib.request.urlopen(req, timeout=1200).read())
f = d.get("facturas") or []
if not f: raise SystemExit("Perseo no devolvió documentos")
out = ROOT / "data" / "dp" / "perseo_fact_full.json.gz"; out.parent.mkdir(parents=True, exist_ok=True)
json.dump(d, gzip.open(out, "wt"))
print("Perseo:", len(f), "documentos", min(x["emision"] for x in f), "→", max(x["emision"] for x in f))

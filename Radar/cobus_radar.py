#!/usr/bin/env python3
"""Radar de importaciones — cliente de Cobus (InfoAduana 4.0).

Usa la misma API JSON que el portal ia40.cobusecuador.ec (no lee HTML).
Reglas de convivencia con Cobus (ver radar_reglas.json -> cobus):
  * pausa minima de 20 s entre llamadas, persistida entre procesos;
  * una sola sesion: reutiliza el token mientras sea valido;
  * si Cobus responde SECURITY_BLOCK_* o 429, se DETIENE (no reintenta).

Credenciales: COBUS_USER / COBUS_PASSWORD del environment. Nunca se imprimen.

Uso (fase 0, descubrimiento):
  python3 Radar/cobus_radar.py whoami
  python3 Radar/cobus_radar.py countries
  python3 Radar/cobus_radar.py raw GET user/plans
"""
import json, os, sys, time
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
REGLAS = json.loads((HERE / "radar_reglas.json").read_text(encoding="utf-8"))
API = REGLAS["cobus"]["api"]
PAUSA = max(20, int(REGLAS["cobus"]["pausa_segundos"]))
STATE = Path(os.environ.get("RADAR_STATE_DIR", Path.home() / ".cobus_radar"))
STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
TOKEN_F, LAST_F = STATE / "token.json", STATE / "last_call.txt"
OUT = HERE / "data"

HEADERS = {
    "Origin": "https://ia40.cobusecuador.ec",
    "Referer": "https://ia40.cobusecuador.ec/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "es",
    "X-Tool-Request": "IA",
}


class CobusBloqueo(RuntimeError):
    pass


def _pausa():
    try:
        last = float(LAST_F.read_text())
    except Exception:
        last = 0.0
    falta = PAUSA - (time.time() - last)
    if falta > 0:
        time.sleep(falta)
    LAST_F.write_text(str(time.time()))


def _token():
    try:
        return json.loads(TOKEN_F.read_text())["token"]
    except Exception:
        return None


def _call(method, path, body=None, auth=True):
    _pausa()
    h = dict(HEADERS)
    if auth and _token():
        h["Authorization"] = f"Bearer {_token()}"
    r = requests.request(method, API + path, json=body, headers=h, timeout=120)
    code = ""
    try:
        code = (r.json() or {}).get("code", "") if r.headers.get("content-type", "").startswith("application/json") else ""
    except Exception:
        pass
    if r.status_code == 429 or str(code).startswith("SECURITY_BLOCK_"):
        raise CobusBloqueo(f"Cobus bloqueo la consulta ({r.status_code} {code}). Se detiene sin reintentar.")
    return r


def login():
    u, p = os.environ.get("COBUS_USER"), os.environ.get("COBUS_PASSWORD")
    if not (u and p):
        sys.exit("ERROR: faltan COBUS_USER / COBUS_PASSWORD en el environment.")
    r = _call("POST", "user/login", {"login": u, "password": p}, auth=False)
    if r.status_code != 200:
        sys.exit(f"ERROR login Cobus: HTTP {r.status_code} {r.text[:200]}")
    j = r.json()
    tok = j.get("token") or (j.get("data") or {}).get("token")
    if not tok:
        sys.exit(f"ERROR login Cobus: respuesta sin token (claves: {list(j)[:10]})")
    TOKEN_F.write_text(json.dumps({"token": tok}))
    TOKEN_F.chmod(0o600)


def api(method, path, body=None):
    """Llamada autenticada; si el token expiro, un solo re-login."""
    if not _token():
        login()
    r = _call(method, path, body)
    if r.status_code == 401:
        login()
        r = _call(method, path, body)
    return r


def _guardar(nombre, r):
    OUT.mkdir(exist_ok=True)
    f = OUT / nombre
    f.write_text(r.text, encoding="utf-8")
    print(f"HTTP {r.status_code} -> {f.relative_to(HERE.parent)} ({len(r.text):,} bytes)")


# ------------------------------------------------------------------ extracción
# Configuración por país de la base "DETALLADA IMPORTACIONES" de Cobus.
PAISES = {
    "Colombia": {"c": "COL", "i": "COLDET", "o": "COLDETIMP", "imp": "importador_nit",
                 "marca": "marcas", "modelo": "modelos", "prov": "proveedor_nombre",
                 "stats": ["count", "fob_dolars", "cif_dolars", "cantidad", "kgs_neto"],
                 "id": lambda x: x.split("-")[0].zfill(13)},
    "Ecuador": {"c": "ECU", "i": "ECUDET", "o": "ECUDETIMP", "imp": "importador_ruc",
                "marca": "marca", "modelo": "modelo", "prov": "embarcador",
                "stats": ["count", "valor_fob", "valor_cif", "unidades", "valor_kgs_neto"],
                "id": lambda x: x},
    "Costa Rica": {"c": "COS", "i": "COSDET", "o": "COSDETIMP", "imp": "importador_ruc",
                   "marca": "marca", "modelo": "modelo", "prov": "proveedor",
                   "stats": ["count", "valor_fob", "valor_cif", "despachos"],
                   "id": lambda x: x},
}


def _periodos(fin):
    """Y1 = 12 meses cerrados que terminan en `fin` (YYYY-MM-DD, fin de mes); Y0 = los 12 previos."""
    y, m = int(fin[:4]), int(fin[5:7])
    def ini(y, m):  # primer día 11 meses antes
        m2 = m - 11
        return (y - 1, m2 + 12) if m2 <= 0 else (y, m2)
    y1s = ini(y, m)
    y0e = (y1s[0] - 1, 12) if y1s[1] == 1 else (y1s[0], y1s[1] - 1)
    y0s = ini(*y0e)
    import calendar
    f = lambda t: f"{t[0]:04d}-{t[1]:02d}"
    return {"Y1": (f(y1s) + "-01", fin),
            "Y0": (f(y0s) + "-01", f(y0e) + "-%02d" % calendar.monthrange(*y0e)[1])}


def _fines():
    """Último mes cerrado disponible en Cobus por país (lee config/countries guardado)."""
    import calendar
    f = OUT / "cobus_countries.json"
    if not f.exists():
        _guardar("cobus_countries.json", api("GET", "config/countries"))
    j = json.loads(f.read_text(encoding="utf-8"))
    fines = {}
    for pais, P in PAISES.items():
        op = [o for c in j if c["codi"] == P["c"] for it in c["informationTypes"]
              for o in it["operationTypes"] if o["codi"] == P["o"]][0]
        y, m, d = map(int, op["dates"]["end"].split("-"))
        if d < calendar.monthrange(y, m)[1]:  # mes incompleto -> mes anterior
            y, m = (y - 1, 12) if m == 1 else (y, m - 1)
        fines[pais] = f"{y:04d}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}"
    return fines


def plan(fin_por_pais):
    """Lista de consultas (id, pais, periodo, cuerpo). El id es estable: permite retomar."""
    R = REGLAS
    grupos = {k: v["codigos"] for k, v in R["partidas_hs"].items() if not k.startswith("_")}
    todas = sorted({c for v in grupos.values() for c in v})
    foco = [k for k in R["competidores_foco"] if not k.startswith("_")]
    propias = R["marcas_propias"]
    qs = []

    def q(qid, pais, per, filtros, ranking, like=(), gap=None):
        P = PAISES[pais]
        a, b = _periodos(fin_por_pais[pais])[per]
        body = {"countryCodi": P["c"], "informationTypeCodi": P["i"], "operationTypeCodi": P["o"],
                "dateRange": {"start": a, "end": b},
                "filters": [{"field": f, "values": v} for f, v in filtros],
                "filterOverwrites": {"operator": {f: "like" for f in like}},
                "ranking": ranking, "stats": P["stats"],
                "pager": {"start": 0, "limit": 100}, "order": "", "orderType": ""}
        if gap:
            body["gap"] = gap
        qs.append((qid, pais, per, body))

    for pais in fin_por_pais:
        P = PAISES[pais]
        pa = P["imp"]
        # 1) Mercado por categoría: marcas e importadores, dos años (Colombia/Ecuador)
        for g, cods in grupos.items():
            for per in (("Y1", "Y0") if pais != "Costa Rica" else ("Y1",)):
                if pais != "Costa Rica":
                    q(f"{pais}|mkt|{g}|marca|{per}", pais, per, [("posicion_arancelaria", cods)], P["marca"])
                q(f"{pais}|mkt|{g}|imp|{per}", pais, per, [("posicion_arancelaria", cods)], pa)
        # 2) Marcas foco y propias: detalle
        marcas = foco + propias if pais == "Colombia" else (foco + propias if pais == "Ecuador" else [])
        for mk in marcas:
            alias = (R["competidores_foco"].get(mk, {}).get("alias") or [mk])[0]
            f = [("posicion_arancelaria", todas), (P["marca"], [alias])]
            like = (P["marca"],)
            q(f"{pais}|brand|{mk}|imp|Y1", pais, "Y1", f, pa, like)
            q(f"{pais}|brand|{mk}|mes|Y1", pais, "Y1", f, "fecha", like, "MONTH")
            if pais == "Colombia":
                q(f"{pais}|brand|{mk}|modelo|Y1", pais, "Y1", f, P["modelo"], like)
                q(f"{pais}|brand|{mk}|prov|Y1", pais, "Y1", f, P["prov"], like)
                q(f"{pais}|brand|{mk}|mes|Y0", pais, "Y0", f, "fecha", like, "MONTH")
        # 3) Clientes clave: ¿importan directo? ¿qué marcas?
        for nombre, ident in R["anillos"]["2_clientes"]["ids"].get(pais, {}).items():
            f = [(pa, [P["id"](ident)]), ("posicion_arancelaria", todas)]
            q(f"{pais}|cli|{nombre}|marca|Y1", pais, "Y1", f, P["marca"])
            q(f"{pais}|cli|{nombre}|marca|Y0", pais, "Y0", f, P["marca"])
    return qs


def extraer(fin_por_pais, carpeta):
    carpeta.mkdir(parents=True, exist_ok=True)
    qs = plan(fin_por_pais)
    idx_f = carpeta / "_indice.json"
    idx = json.loads(idx_f.read_text()) if idx_f.exists() else {}
    pend = [x for x in qs if x[0] not in idx]
    print(f"{len(qs)} consultas en el plan, {len(pend)} pendientes (~{len(pend) * PAUSA // 60} min)", flush=True)
    for n, (qid, pais, per, body) in enumerate(pend, 1):
        r = api("POST", "data/ranking", body)
        usados = {int(f.stem[1:]) for f in carpeta.glob("q[0-9]*.json")}
        fname = f"q{(max(usados) + 1) if usados else 0:03d}.json"
        try:
            j = r.json()
        except Exception:
            j = {"error": r.text[:300]}
        (carpeta / fname).write_text(json.dumps({"id": qid, "pais": pais, "periodo": per, "query": body,
                                                  "status": r.status_code, "respuesta": j}, ensure_ascii=False))
        idx[qid] = {"archivo": fname, "status": r.status_code, "filas": len(j.get("data", []) or [])}
        idx_f.write_text(json.dumps(idx, ensure_ascii=False, indent=1))
        msg = j.get("code", "") if r.status_code != 200 else f"{idx[qid]['filas']} filas"
        print(f"[{n}/{len(pend)}] {qid}: HTTP {r.status_code} {msg}", flush=True)
        if r.status_code != 200 and "LIMIT" in str(j.get("code", "")).upper():
            raise CobusBloqueo(f"Cobus reporta limite de consultas ({j.get('code')}). Se detiene.")


def main(argv):
    if not argv:
        print(__doc__)
        return
    cmd = argv[0]
    if cmd == "whoami":
        _guardar("cobus_whoami.json", api("GET", "user/whoami"))
    elif cmd == "countries":
        _guardar("cobus_countries.json", api("GET", "config/countries"))
    elif cmd == "plan":
        for qid, *_ in plan(_fines()):
            print(qid)
    elif cmd == "extraer":
        fecha = argv[1] if len(argv) > 1 else time.strftime("%Y-%m-%d")
        extraer(_fines(), OUT / fecha)
    elif cmd == "raw":
        method, path = argv[1], argv[2]
        body = json.loads(argv[3]) if len(argv) > 3 else None
        _guardar("cobus_raw_" + path.replace("/", "_") + ".json", api(method, path, body))
    else:
        sys.exit(f"Comando desconocido: {cmd}")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except CobusBloqueo as e:
        sys.exit(str(e))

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


def main(argv):
    if not argv:
        print(__doc__)
        return
    cmd = argv[0]
    if cmd == "whoami":
        _guardar("cobus_whoami.json", api("GET", "user/whoami"))
    elif cmd == "countries":
        _guardar("cobus_countries.json", api("GET", "config/countries"))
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

# Radar de importaciones de la competencia

Tablero: artefacto **"Radar de Importaciones"** — https://claude.ai/artifact/Wpuqo6vPPeCwuiqCkbgdvZ (tipo Data).

## Flujo
1. `python3 Radar/cobus_radar.py extraer <fecha>` — ~135 consultas a Cobus, 20 s entre cada una (~1,5 h).
   Retoma donde quedó (`Radar/data/<fecha>/_indice.json`). Se detiene solo ante bloqueo o límite.
2. `python3 Radar/radar_build.py <fecha>` — arma `Radar/data/<fecha>/out/radar_<fecha>.json` (un paquete con
   todas las tablas y las alertas).
3. Subir el paquete como asset del artefacto y apuntar los 11 datasets (`datasets/*`) a la nueva `/_blob/<id>`,
   con `updated: {at, by}`. La página (`Radar/tablero/index.html`, copia en `files/index.html` del artefacto) no cambia.

## Qué mide
- Mercado por categoría (6 grupos de partidas en `radar_reglas.json`): marcas e importadores, 12 meses vs año previo.
- Marcas foco (Midea, Teka, KitchenAid, Whirlpool) y propias (THOR, IGLACE, HIHEAT): mes a mes, importadores;
  en Colombia también referencias y proveedores.
- Clientes clave (de Odoo + Perseo): qué importan directo.
- Alertas: cliente importa directo, proveedor propio vende a competidor (críticas); gana participación, nuevo entrante,
  marca foco acelera (altas); picos recientes (medias).

## Advertencias
- FOB declarado = piso del precio real. Usar para tendencias y participaciones.
- La 8418 incluye refrigeración industrial.
- Cuenta Cobus de Flexipac: uso acordado por el GG; cada login cierra la sesión del navegador del titular.

# Planificación de Demanda — Grupo VICOMER

Asistente quincenal de compras: artefacto **"Planificación de Demanda VICOMER"**
(https://claude.ai/artifact/XWfQhARhVXdEbwSk7eR7Wj). Responde en español neutro.

## Qué hace

Cruza stock real de Odoo, OC abiertas, histórico de ventas (Perseo EC may-2021 → jul-2026 + Odoo),
el registro de "Control de Importaciones" y los lead times medidos en Drive (VICOMER LOGISTICA), y
calcula por SKU y país: pronóstico, clase ABC-XYZ, stock de seguridad, punto de pedido, cantidad
sugerida, fecha límite de la OC, rebalanceo EC↔CO y calidad del inventario.

## Corrida (nube o Mac)

```bash
source cloud/setup.sh
python3 Planificacion/dp_odoo.py      # Odoo SOLO LECTURA → data/dp/odoo_dp.json
python3 Planificacion/dp_perseo.py    # Perseo completo → data/dp/perseo_fact_full.json.gz
# registro de importaciones y contenido cargado en el asistente (con la herramienta ArtifactData):
#   list impos      de https://claude.ai/artifact/KbkUpvHxjBMzfcBMyBHiGr  out_dir=data/dp
#   list contenido  de https://claude.ai/artifact/XWfQhARhVXdEbwSk7eR7Wj  out_dir=data/dp
python3 Planificacion/dp_modelo.py    # → data/dp/plan.json
python3 Planificacion/dp_resumen.py   # → data/dp/resumen.html / resumen.txt (correo)
```

Publicar: Artifact `publish` con `url` del asistente, `file_path=Planificacion/artefacto/index.html`
y `files={"plan.json": "data/dp/plan.json"}`. No pasar `capabilities` (se conservan db + user).

## Reglas

- **Odoo es solo lectura.** Los scripts usan `search_read`/`read`; nada más.
- Ecuador: Perseo hasta 2026-07-31, Odoo desde 2026-08-01. Nunca los dos para un mes.
- NC de Perseo: solo las que reversan ≥ 98 % de la factura reingresan unidades.
- Intercompañía (VICOMER/VINTRAL/3-102-940094) fuera de la demanda.
- Repuestos (`-F-C/E/M-`), servicios, obsequios y cargos no se planifican.
- Venta de proyecto (un mes > 50 % del año) se reemplaza por la mediana de los otros meses, solo en el pronóstico.
- ABC 80/95 sobre venta 12 m; XYZ por CV con ≥ 3 meses de venta (misma regla que el módulo del tablero EEFF).
- Lead time: pedido→bodega medido (Hyxion n=5: mediana 89, p90 100); si no hay, producción del grupo +
  embarque→levante del proveedor. Colombia +10 d (supuesto declarado). Insumos en
  `parametros/drive_snapshot.json` (leído de Drive el 2026-11-30); si se actualiza en Drive, regenerarlo.
- Dos políticas en pantalla: estadística (LT + 15 d + SS) y plan Thor (8 meses). No mezclarlas.
- El tránsito sin detalle por SKU no se inventa: se lista como "sin contenido" hasta que Logística lo cargue.

## Base de datos del asistente

- `decisiones/{PAIS}_{SKU}`: estado (pendiente / colocada / transferencia / descartada), uds, quincena.
- `contenido/{IMPO}_{SKU}`: unidades por SKU de importaciones abiertas que Odoo no conoce aún.

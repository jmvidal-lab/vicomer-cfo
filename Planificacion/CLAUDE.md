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
# tránsito por SKU con ETA: Artifact read de https://claude.ai/artifact/HJKUab4WSACkLztJ9vp47U
#   (Control de Importaciones Vicomer, compartido) → guarda el HTML; luego:
python3 Planificacion/dp_transito.py extraer <ruta_del_html_guardado>   # → data/dp/control_impo_compartido.json
python3 Planificacion/dp_transito.py ver                                 # revisar líneas SKU/uds/ETA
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
- **Stock = solo producto tipo A.** Ecuador: únicamente `TURI/Existencias` (`UBIC_A` en dp_modelo.py;
  instrucción del GG 2026-12-01). Tipo A2/B/C/O, consignación/despacho y obsequios no cubren demanda;
  se muestran aparte como "fuera de tipo A".
- Repuestos (`-F-C/E/M-`), servicios, obsequios y cargos no se planifican.
- Venta de proyecto (un mes > 50 % del año) se reemplaza por la mediana de los otros meses, solo en el pronóstico.
- ABC 80/95 sobre venta 12 m; XYZ por CV con ≥ 3 meses de venta (misma regla que el módulo del tablero EEFF).
- Lead time: pedido→bodega medido (Hyxion n=5: mediana 89, p90 100); si no hay, producción del grupo +
  embarque→levante del proveedor. Colombia +10 d (supuesto declarado). Insumos en
  `parametros/drive_snapshot.json` (leído de Drive el 2026-11-30); si se actualiza en Drive, regenerarlo.
- Dos políticas en pantalla: estadística (LT + 15 d + SS) y plan Thor (8 meses). No mezclarlas.
- Tránsito: (1) OC abiertas de Odoo, (2) Control compartido: primero sus líneas estructuradas (`prod`,
  por proveedor factura > PI final > PI > OC); si no hay, el texto (certificado de origen > PI final > OC >
  descripción). Lo "entregado sin recepción en Odoo" también cuenta; ETA de la operación, o zarpe + 45 d, o la fecha de llegada de la OC), (3) carga manual en
  el asistente. Lo que Odoo ya tiene con las mismas unidades no se duplica. Reparto por país sin definir
  no suma. Inconsistencias entre registros (IMPO duplicada, IMPO que no existe en el registro) se muestran.
- El tránsito sin detalle por SKU no se inventa: se lista como "sin contenido" hasta que Logística lo cargue.

## Base de datos del asistente

- `decisiones/{PAIS}_{SKU}`: estado (pendiente / colocada / transferencia / descartada), uds, quincena.
- `contenido/{IMPO}_{SKU}`: unidades por SKU de importaciones abiertas que Odoo no conoce aún.

## Órdenes de compra sugeridas → Odoo (borrador)

- `dp_propuestas.py` arma una orden por proveedor y país (EC, CO) con lo que vence esta quincena y la
  próxima. Proveedor = el de la última OC no intercompañía de ese producto; precio = última PI (OC en
  borrador/enviada) en USD, o la última confirmada marcada "verificar". Sin precio: la página exige
  escribirlo o quitar la línea. No se estima FOB con un factor único.
- Precio FOB (dp_propuestas.precio_fob), siempre del mismo proveedor: OC viva (borrador/enviada) > factura de
  proveedor USD en Odoo > Drive (`parametros/fob_referencia.json`, generado con `dp_fob_drive.py` desde la lectura
  de PI/facturas/OC; costeo solo como respaldo y marcado) > OC confirmada marcada "verificar".
- Proveedor por SKU confirmado por el GG: `parametros/proveedor_sku.json` (manda sobre el historial de OC).
- Plantilla de cabecera copiada campo a campo de las OC de ese proveedor en esa compañía (recepción,
  comprador, moneda, incoterm, condiciones en notas); régimen fiscal = el de las importaciones de la
  compañía (Foreign regime en VICOMER), con aviso si el proveedor tenía otro.
- Aprobar (solo editores; regla `ordenes` write=admin) guarda `ordenes/{PAIS}-{partner}-{quincena}` y
  dispara la tarea "Crear OC en borrador" (`trig_01Y7kyZKx47nEk2XaDweYtvb`, también 8:47 y 14:47 L–V).
- La tarea corre `DP_CREAR_OC=1 python3 Planificacion/dp_crear_oc.py` y escribe en el documento
  `estado=creada`, `odoo_po`, `odoo_id` o `estado=error`.
- Líneas agregadas a mano: productos del catálogo de Odoo (`catalogo_compra` en plan.json, precio = último FOB
  de ese mismo proveedor) o productos sin ficha, que viajan como `line_note` (código, uds, FOB en texto) porque
  la excepción de escritura no autoriza crear productos. Las notas no suman al total de la OC en Odoo.
- Prueba en seco: guarda un documento en `data/dp/ordenes/` y corre el script sin `DP_CREAR_OC`.

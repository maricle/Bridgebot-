# Spec — Bot de ventas: atender, cotizar y derivar

Estado: **definida, lista para implementar** · Rama: `clever` · 2026-12-01

## Objetivo

Que BridgeBot (WhatsApp + Instagram) atienda consultas de productos y pedidos nuevos
hasta **dejar armado el presupuesto en Odoo** para que el equipo contacte al cliente y
cobre, y que **pase a una persona** los casos que no puede resolver.

Todo lo que sigue es motor genérico (configurable por cliente). Lo único propio de
Clever va en `knowledge/` y en la configuración.

## 1. Flujos que atiende el bot

| Flujo | Ejemplo | Qué hace el bot | Cómo termina |
|---|---|---|---|
| Consulta de producto | "¿cuánto sale la placa de MDF blanco?" | Responde con precio y datos **de Odoo** | Ofrece armar el pedido |
| Pedido de catálogo | "quiero 6 placas de MDF crudo" | Junta los datos mínimos y confirma el pedido con el cliente | **Presupuesto en Odoo** (§3) |
| Pedido a medida | corte CNC, laqueado, muebles a medida | Junta los datos básicos del área | **Derivación a operador** (§4) |
| Estado de pedido | "¿cómo va mi pedido?" | Lo que ya hace hoy (tareas + última orden) | — |
| No puede resolver | queja, pide una persona, pregunta fuera del conocimiento | No inventa | **Derivación a operador** (§4) |

## 2. Precios desde Odoo

Reemplaza a `knowledge/precios.md` como fuente de precios.

- **Sync:** nueva tabla local `productos_odoo`, sincronizada desde `product.product`
  (con variantes) cada 30 min, igual que los clientes, más un botón "Sincronizar productos" en el dashboard.
  Campos: `odoo_id`, nombre, código interno, precio de venta, unidad, categoría, descripción de venta.
- **Qué productos:** solo los vendibles y activos de las **categorías definidas en el knowledge**,
  en `areas.json` → `"categorias_odoo": ["MDF", "Muebles", ...]`. Incluye subcategorías y se
  edita desde el panel como el resto del knowledge. Insumos y Consumibles quedan afuera porque no se listan.
  Sin la clave `categorias_odoo`, el bot no ve ningún producto (no se expone el catálogo entero por error).
- **Uso en el prompt:** cuando el mensaje pide precio o nombra un producto, se buscan los
  productos que coinciden (nombre/código) y se inyectan en el prompt **con el precio exacto de Odoo**.
- **IVA:** el bot informa siempre el **precio final con IVA incluido**. Se calcula con los impuestos
  del producto en Odoo (hoy "IVA Ventas" 21%, no incluido), redondeado a pesos.
- **Lista de precios:** siempre **Default**, salvo que el cliente sea especial. Se considera especial
  al cliente que ya existe en Odoo (se identifica por teléfono) y tiene asignada otra lista
  (campo "Lista de precios" del contacto, `property_product_pricelist`). En ese caso se cotiza con su lista.
  Las reglas de cada lista (`product.pricelist.item`: precio fijo o % de descuento, por producto o
  categoría) se sincronizan junto con los productos y se aplican localmente.
  Si una regla es de un tipo que no se soporta (por ejemplo, fórmulas sobre otra lista), se usa Default y queda en el log.
- **Regla dura:** el bot **nunca** da un precio que no salga de esa lista. Si el producto no
  está o tiene precio 0, **deriva** (§4).
- `precios.md` queda solo para reglas comerciales (flete gratis desde 5 placas, etc.).

## 3. Cierre: presupuesto en Odoo

"Cerrar la venta" = dejar el presupuesto creado para que un vendedor contacte al cliente y cobre.

1. Con los productos y cantidades claros, el bot **resume el pedido con el total** y pide confirmación.
2. Con la confirmación explícita, el bot:
   - busca el cliente en Odoo por teléfono (`res.partner`) y, si no existe, lo crea con nombre y teléfono;
   - crea una **cotización `sale.order` en borrador** con las líneas (producto, cantidad, precio de Odoo)
     y la conversación en el chatter;
   - usa la lista de precios que corresponde (§2), así el total coincide con lo que le dijo el bot;
   - asigna al vendedor (`ODOO_VENDEDOR_ID`, Adrian Almiron) y le crea una **actividad "Contactar para cobrar"**;
   - deja la orden como "última orden" del cliente (los mensajes siguientes van al chatter).
3. Le dice al cliente el número de presupuesto y que lo contactan para coordinar el pago.
4. Si el pedido mezcla catálogo con algo a medida: presupuesto con lo de catálogo **y** derivación por lo a medida.

Reemplaza al lead (`crm.lead`) en este flujo. El lead se sigue usando solo para derivaciones (§4).

## 4. Derivación a operador

### Cuándo deriva

- **Pedidos a medida**: las áreas marcadas en `areas.json` con `"derivar": true`
  (en Clever: `corte_cnc`, `laqueado`, muebles a medida). El bot junta primero los datos
  básicos del área (pieza, medidas, cantidad, archivo) y después deriva.
- El cliente **pide hablar con una persona**.
- **Reclamo** o cliente molesto.
- El bot **no tiene la información** para responder (no inventa).
- Dos respuestas seguidas sin avanzar (el cliente repite o no entiende).

### Cómo

- Claude marca la derivación con un marcador interno en su respuesta (`[DERIVAR: motivo]`),
  igual que hoy con `NO_RESPONDER`. El marcador nunca llega al cliente.
- Al derivar:
  1. Se **pausa el bot** para ese chat (usa el `pausado` que ya existe).
  2. Se registra en la nueva tabla `derivaciones`: chat, canal, motivo, resumen generado por Claude, fecha,
     estado (`pendiente` / `en_atencion` / `resuelta`) y quién la tomó.
  3. Se crea un **lead en Odoo** con el resumen, la transcripción y los archivos (lo que ya hace `crear_lead`).
  4. **Aviso al operador: solo en el dashboard** (pestaña Derivados con contador). Sin WhatsApp ni
     actividad en Odoo por ahora.
  5. El bot le avisa al cliente que lo atiende una persona. Si es fuera del horario de atención,
     le dice cuándo lo van a contactar. El horario lo toma del knowledge (§5), no de una variable.

### Nueva pestaña "Derivados" en el dashboard

- Lista de chats derivados **pendientes** primero, con: cliente, canal, motivo, resumen,
  tiempo de espera y un contador en el menú.
- Al abrir uno, se va al chat en Conversaciones (que ya permite responder por WA/IG).
- Acciones: **Tomar** (`en_atencion`, queda quién), **Resolver y devolver al bot**
  (`resuelta` + despausa) y **Resolver sin devolver** (queda pausado).
- Filtros: estado y motivo.

## 5. Conocimiento de Clever (`knowledge/`)

- `agente.md`: rol de vendedor; objetivo = presupuesto o derivación; reglas: un dato por vez,
  nunca inventar precios, cuándo derivar.
- `areas.json`: marcar `derivar: true` en las áreas a medida; ajustar los datos a juntar en cada una;
  agregar `categorias_odoo` con las categorías de producto que ve el bot.
- `precios.md`: queda solo con reglas comerciales (fletes, mínimos, formas de pago).
- `conocimiento.md`: productos, materiales, tiempos de entrega, zonas de envío y una sección fija
  **`## Horario de atención`**, que es la referencia para el bot (dentro o fuera de horario al derivar).

## 6. Configuración nueva

| Variable | Para qué |
|---|---|
| `ODOO_VENDEDOR_ID` | Usuario de Odoo al que se asignan presupuestos y actividades |

Las categorías visibles y el horario **no** van en variables: van en el knowledge (§2 y §5),
editables desde el panel.

## 7. Fuera de alcance (por ahora)

- Avisos de derivación por WhatsApp o actividad en Odoo (por ahora solo dashboard).
- Cobro dentro del chat (link de pago) y confirmación automática de la orden.
- Cotización automática de trabajos a medida.
- Stock en tiempo real.

## Lo que hay hoy en el Odoo de Clever (relevado 2026-12-01, solo lectura)

- **268 productos vendibles**, de los cuales **65 tienen precio 0** y 17 son variantes.
  Son demasiados para meterlos enteros en el prompt, así que se buscan por coincidencia (§2).
- Categorías principales: MDF (23 + subcategorías), Pintura (mate, brillante, fondos, incoloros, metales: ~57),
  Servicios / Laqueado y pintura (11), Insumos Varios (10), Muebles (8), Herrajes, Consumibles.
- **Impuesto:** "IVA Ventas" 21%, **no incluido** en el precio (`price_include = False`).
  Ejemplo: MDF Crudo 18mm figura a $76.500 + IVA.
- **Listas de precios:** Default, Cliente frecuente, mendio.
- **Usuario interno:** solo Adrian Almiron (id 2), que sería el vendedor por defecto.
- El precio del MDF Crudo en Odoo ($76.500) no coincide con el de `precios.md` ($78.099).

## Decisiones (2026-12-01)

1. Derivaciones: solo se ven en el dashboard.
2. Precio informado: final con IVA incluido.
3. Lista Default, salvo cliente especial (contacto de Odoo con otra lista asignada).
4. Categorías visibles configurables en el knowledge; sin Insumos ni Consumibles. Precio 0 → deriva.
5. Vendedor: Adrian Almiron.
6. Horario de atención: en el knowledge (`conocimiento.md`).

## Plan de implementación

1. **Derivación + pestaña Derivados**: tabla `derivaciones`, marcador `[DERIVAR]`, pausa, lead, UI.
   Se puede usar aunque todavía no estén los precios de Odoo.
2. **Catálogo y precios desde Odoo**: sync de productos, listas e impuestos; búsqueda e inyección
   en el prompt; precio final con IVA; filtro por `categorias_odoo`.
3. **Presupuesto en Odoo**: partner, `sale.order` en borrador con la lista que corresponde, actividad para Adrian.
4. **Knowledge de Clever**: `agente.md`, `areas.json`, `conocimiento.md` (horario) y `precios.md`.
5. **Prueba con `MODO_DEV`** y después apagar `AUTO_RESPUESTA` en el panel.

Cada parte lleva tests y se deploya por separado.

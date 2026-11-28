# BridgeBot — Flujo de la aplicación

## Arquitectura general

```
WhatsApp / Instagram
        ↓
   Meta Webhooks
        ↓
   FastAPI (main.py)
        ↓
   Claude AI (ai.py)
        ↓
   Turso DB + Odoo CRM
```

BridgeBot recibe mensajes de WhatsApp e Instagram via webhooks de Meta, los procesa con Claude AI y crea leads en Odoo CRM.

---

## Canales y endpoints

| Endpoint | Método | Función |
|---|---|---|
| `/webhook` | GET | Verificación del webhook (Instagram + WA combinado) |
| `/webhook` | POST | Recibe mensajes de Instagram y WhatsApp Business Account |
| `/webhook/whatsapp` | GET/POST | Endpoint dedicado para WhatsApp |
| `/health` | GET | Estado de la app + chequeo del token de WhatsApp |
| `/test-claude` | GET | Verifica conectividad con Claude AI |
| `/test-odoo` | GET | Verifica conectividad con Odoo CRM |
| `/actualizar-precios` | GET | Fuerza recarga de precios desde la fuente configurada |
| `/dashboard` | GET | Dashboard HTML de conversaciones |
| `/analytics` | GET | Métricas: mensajes, leads, usuarios activos |
| `/leads` | GET | Lista de leads capturados |
| `/usuarios` | GET | Lista de usuarios que escribieron |
| `/conversacion/{id}` | GET | Historial de conversación de un usuario |
| `/usuario/{id}` | DELETE | Resetea un usuario (borra historial y saludo) |

---

## Flujo completo de un mensaje entrante

### 1. Recepción del webhook

`main.py` recibe el payload de Meta y lo despacha según el `object`:
- `"instagram"` → `procesar_instagram()`
- `"whatsapp_business_account"` → `procesar_whatsapp()`

Ambas funciones se ejecutan como **tareas asíncronas** (no bloquean el 200 OK a Meta).

---

### 2. Procesamiento WhatsApp

```
Mensaje entra
    ↓
¿Es archivo (imagen, doc, audio)?
    → Guardar en DB + responder "¡Recibimos el archivo!" → FIN
    ↓
¿Texto vacío o usuario en EXCLUIR_BOT?
    → Ignorar → FIN
    ↓
¿MODO_DEV activo?
    → Procesa normalmente pero NO envía WA real ni crea leads en Odoo
    ↓
¿Conversación cerrada (cerrada=1)?
    → Resetear cerrada + enviar saludo de retorno "¡Hola [nombre]! ¿Te ayudo con tu pedido de hoy?"
    → FIN (sin Claude)
    ↓
¿Es usuario nuevo?
    → Buscar teléfono en Odoo sync DB
        → Si existe: saludo personalizado "¡Hola [nombre]!" + guardar nombre/email en DB
        → Si no existe: saludo genérico (SALUDO_BIENVENIDA)
    ↓
Llamar a generar_respuesta() → enviar respuesta
```

---

### 3. Procesamiento Instagram

Mismo flujo que WhatsApp con estas diferencias:
- No busca en Odoo sync (no se conoce el teléfono al inicio)
- El saludo genérico siempre se envía si es usuario nuevo
- El teléfono **debe** obtenerse durante la conversación
- El `sender_id` es el ID de Instagram, no el teléfono

---

### 4. Generación de respuesta (`ai.py` → `generar_respuesta`)

```
1. Obtener canonical_id (por si el usuario está vinculado cross-channel)
2. Cargar historial (últimos 10 mensajes)
3. Cargar datos del cliente (nombre, teléfono, email)
4. Si WA y no hay nombre → buscar en clientes Odoo sync por teléfono
5. Construir system prompt:
   - Instrucciones del agente (agente.md)
   - Información de la empresa (conocimiento.md + 01_reglas_comerciales.md)
   - Canal actual (WHATSAPP / INSTAGRAM)
   - Identidad del negocio (nombre, asistente, dirección, sucursales, alias)
   - Flujo específico de cada área detectada (knowledge/areas.json)
   - Precios si el mensaje los pide (lazy-load)
   - Link a WA_NUMERO_SOPORTE si está configurado
   - Datos conocidos del cliente (si existen)
6. Llamar a Claude Haiku (con prompt caching)
7. Guardar mensaje en historial
8. Lanzar _intentar_crear_lead() en background
9. Si la respuesta contiene "ya registré tu consulta" → cerrar_conversacion()
10. Retornar respuesta
```

---

### 5. Detección de flujo y precios (lazy-load)

El system prompt se construye dinámicamente según el mensaje:

| Condición | Se agrega al prompt |
|---|---|
| Keywords de precio (precio, cuánto, vale...) | Lista de precios completa |
| Keywords de un área de `areas.json` | `instrucciones` del área + su archivo de flujo (`archivo_id`) si tiene |
| Varias áreas detectadas | Todas, sin repetir archivos |

---

### 6. Creación del lead (`_intentar_crear_lead`)

Se ejecuta en background después de cada respuesta.

```
1. Cargar datos del cliente (nombre, teléfono conocidos)
2. Para WA: guardar el número como teléfono si aún no está
3. Llamar a Claude con EXTRACCION_PROMPT para analizar la conversación
4. Claude devuelve JSON: { tiene_lead, nombre, telefono, email, descripcion, destino }
5. Si tiene_lead=false o ya hay lead activo (últimas 2hs) → no hacer nada
6. Si MODO_DEV → loguear y no crear nada en Odoo
7. Resolver destino Odoo según el área detectada (`ODOO_DESTINO_<CLAVE>`)
8. crear_lead() en Odoo CRM con nombre, teléfono, email, descripción, transcripción HTML
9. Guardar lead en DB local
10. Guardar/actualizar datos del cliente (nombre, teléfono, email)
11. Si hay email → actualizar_partner() en Odoo (res.partner.email)
```

---

### 7. Cierre de conversación y retorno del cliente

**Cierre:**
- Se activa cuando el bot envía una respuesta que contiene `"ya registré tu consulta"`
- Se setea `cerrada=1` en la tabla `usuarios`
- El bot deja de responder hasta que el cliente vuelva a escribir

**Retorno:**
- Cliente escribe → `conversacion_cerrada()` devuelve True
- Se resetea `cerrada=0`
- Se envía saludo personalizado "¡Hola [nombre]! ¿Te ayudo con tu pedido de hoy?"
- El bot retorna sin procesar el mensaje con Claude
- El siguiente mensaje del cliente inicia una conversación nueva

---

## Base de datos (Turso / SQLite)

| Tabla | Contenido |
|---|---|
| `usuarios` | ig_user_id, canal, saludado, cerrada, nombre, telefono, email, canonical_id |
| `historial` | mensajes de la conversación (rol + contenido) |
| `leads` | leads creados con resumen y odoo_lead_id |
| `archivos` | archivos recibidos (media_id o URL) |
| `clientes_odoo` | sync nocturno de res.partner de Odoo (odoo_id, nombre, telefono, email) |

---

## Sync nocturno de clientes Odoo

Al arrancar la app y cada 24hs:
1. Autenticar en Odoo via JSON-RPC
2. Traer todos los `res.partner` activos con teléfono (`active=True`, `phone!=False`)
3. Upsert masivo en tabla `clientes_odoo`

Esto permite **identificar clientes de WhatsApp por teléfono** antes de que escriban su nombre.

---

## Routing multi-company (genérico)

Cualquier negocio con más de una empresa/responsable en Odoo puede definir tantos
destinos como necesite con variables `ODOO_DESTINO_<CLAVE>="company_id:user_id"`.
Cada área de `knowledge/areas.json` referencia una clave vía su campo opcional
`"odoo_destino"`. Ejemplo (config real de un negocio, no committeada):

| Variable | Destino | Área que la referencia (`areas.json`) |
|---|---|---|
| `ODOO_DESTINO_MAYORISTA=4:8` | Company 4 / Usuario 8 | área con `"odoo_destino": "mayorista"` |
| `ODOO_DESTINO_MINORISTA=5:10` | Company 5 / Usuario 10 | área con `"odoo_destino": "minorista"` |

El destino se resuelve determinísticamente detectando las áreas mencionadas en la
conversación (`config.detectar_areas`) y mapeándolas a su `odoo_destino`
(`config.resolver_destino_odoo`). Si ningún área matchea o no tiene `odoo_destino`,
se usa `ODOO_DESTINO_DEFAULT` si existe, o la empresa/usuario por defecto de Odoo.

---

## Datos del negocio (configuración, no código)

El código no contiene datos de ningún cliente: la misma app se despliega para
varias empresas (una rama + un servicio de Railway por empresa). Todo lo
específico de cada negocio es configuración — env var como valor inicial,
editable después desde `/dashboard` → Configuración:

| Dato | Variable | Uso |
|---|---|---|
| Nombre del negocio | `NOMBRE_NEGOCIO` | Dashboard, prompt, mensajes a clientes |
| Nombre del asistente | `BOT_NOMBRE` | Prompt y transcripción del lead |
| Dirección principal | `DIRECCION_NEGOCIO` | Prompt, avisos de retiro |
| Datos para transferencias | `ALIAS_TRANSFERENCIA` | Prompt, mensajes con datos de pago |
| Sucursales | `SUCURSALES` (JSON) | Prompt y webhooks `/odoo/webhook/trabajo-listo-<id>` |

Formato de `SUCURSALES`:

```json
[
  {"id": "centro", "nombre": "Local Centro", "direccion": "Calle 123",
   "alias": "*centro.mp* - Titular", "plantilla_wa": "trabajo_listo_centro", "idioma": "es_AR"}
]
```

Solo `id` es obligatorio. `alias` vacío → se usa `ALIAS_TRANSFERENCIA`.
`plantilla_wa` vacía → el aviso se manda como texto libre (solo funciona dentro
de la ventana de 24 hs de WhatsApp).

Los datos propios de la integración con Odoo de cada negocio también son
configuración: `WA_PLANTILLA_ORDEN_CONFIRMADA` (plantilla de Meta para orden
confirmada; vacía = texto libre) y `ODOO_CAMPO_SALDO` (campo de `sale.order`
con el saldo pendiente; vacío = `amount_total`).

## Knowledge files (por rama/cliente)

```
knowledge/
├── agente.md                 # Instrucciones del bot (comportamiento)
├── conocimiento.md           # Info de la empresa
├── 01_reglas_comerciales.md  # Reglas, condiciones, plazos (siempre cargado)
├── areas.json                # Áreas del negocio: keywords, instrucciones, flujos
├── 0X_flujo_*.md             # Opcional — flujos largos referenciados desde areas.json
└── precios.md                # Lista de precios (lazy)
```

El contenido de `knowledge/` de cada cliente vive solo en su rama y nunca se
mergea a `main` ni a la rama de otro cliente.

---

## Variables de entorno clave

| Variable | Descripción |
|---|---|
| `ANTHROPIC_API_KEY` | API key de Claude (Anthropic) |
| `META_VERIFY_TOKEN` | Token de verificación del webhook de Meta |
| `META_APP_SECRET` | Secret para verificar firma de Instagram |
| `IG_ACCESS_TOKEN` | Token de acceso de Instagram |
| `WA_ACCESS_TOKEN` | Token de acceso de WhatsApp Business |
| `WA_PHONE_ID` | ID del número de WhatsApp registrado |
| `WA_NUMERO_SOPORTE` | Número para derivar seguimiento de pedidos (formato: 549XXXXXXXXX) |
| `SALUDO_BIENVENIDA` | Mensaje de bienvenida para nuevos usuarios |
| `AUTO_RESPUESTA` | Si `true`, solo envía el saludo sin Claude (modo pausa) |
| `EXCLUIR_BOT` | User IDs separados por coma donde el bot no responde |
| `MODO_DEV` | Si `true`, simula envíos WA y creación de leads (sin impacto real) |
| `ODOO_URL` | URL de la instancia Odoo |
| `ODOO_API_KEY` | API key de Odoo |
| `ODOO_DB` | Nombre de la base de datos Odoo |
| `ODOO_LOGIN` | Email del usuario Odoo |
| `ODOO_DESTINO_<CLAVE>` | Opcional — solo para negocios con más de una empresa en Odoo. `company_id:user_id` por cada `odoo_destino` usado en `areas.json`. Si el negocio tiene una sola empresa, no hace falta definir ninguna. |
| `BOT_NOMBRE` | Nombre del bot mostrado en la transcripción del lead en Odoo (default: "Asistente") |
| `ODOO_NOTIFICAR_USUARIOS` | IDs de usuarios Odoo a notificar al crear lead (ej: `3,7`) |
| `DATABASE_URL` | PostgreSQL (Railway la inyecta desde el servicio Postgres del proyecto) |

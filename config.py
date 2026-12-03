import os

from dotenv import load_dotenv

load_dotenv()

# ─── META / INSTAGRAM ────────────────────────────────────────────────────────
def _require(key: str) -> str:
    val = os.environ.get(key, "")
    if not val:
        import logging
        logging.getLogger(__name__).critical("Variable de entorno requerida no configurada: %s", key)
    return val

VERIFY_TOKEN    = _require("META_VERIFY_TOKEN")
APP_SECRET      = _require("META_APP_SECRET")
IG_ACCESS_TOKEN = _require("IG_ACCESS_TOKEN")
IG_ACCOUNT_ID   = os.environ.get("IG_ACCOUNT_ID", "")

# ─── WHATSAPP ─────────────────────────────────────────────────────────────────
WA_ACCESS_TOKEN    = os.environ.get("WA_ACCESS_TOKEN", "")
WA_PHONE_ID        = os.environ.get("WA_PHONE_ID", "")
WA_NUMERO_SOPORTE  = os.environ.get("WA_NUMERO_SOPORTE", "")  # número para derivar seguimiento de pedidos

# ─── ANTHROPIC / CLAUDE ───────────────────────────────────────────────────────
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
AUTO_RESPUESTA = os.environ.get("AUTO_RESPUESTA", "false").lower() == "true"
EXCLUIR_BOT    = {u.strip() for u in os.environ.get("EXCLUIR_BOT", "").split(",") if u.strip()}

# Pausa global del bot conversacional (IG/WA): el mensaje del cliente se sigue
# guardando en el historial, pero no se manda ninguna respuesta (ni saludo, ni
# Claude, ni confirmación de archivo) ni se analiza para crear leads. No afecta
# a los webhooks de Odoo (routers/webhooks_odoo.py) — esos siguen enviando
# normalmente (ej. avisos de trabajo listo).
BOT_PAUSADO = os.environ.get("BOT_PAUSADO", "false").lower() == "true"

# ─── MODO DEV ─────────────────────────────────────────────────────────────────
# Bloquea efectos externos reales (envío de WhatsApp y creación de leads en Odoo)
# para poder probar el flujo de conversación sin impactar producción.
MODO_DEV = os.environ.get("MODO_DEV", "false").lower() == "true"

SALUDO = os.environ.get("SALUDO_BIENVENIDA", "¡Hola! 👋 ¿En qué te puedo ayudar hoy?")
BOT_NOMBRE = os.environ.get("BOT_NOMBRE", "Asistente")

# ─── DATOS DEL NEGOCIO ────────────────────────────────────────────────────────
# Todo lo específico de cada empresa vive acá (env var como default, editable
# desde /dashboard → Configuración). El código no debe tener datos de ningún
# cliente: la misma app se despliega para varias empresas.
NOMBRE_NEGOCIO   = os.environ.get("NOMBRE_NEGOCIO", "BridgeBot")
DASHBOARD_COLOR  = os.environ.get("DASHBOARD_COLOR", "#4f46e5")

# Zona horaria del negocio: la base guarda en UTC, los reportes por día y las
# horas que se muestran se pasan a esta zona.
ZONA_HORARIA = os.environ.get("ZONA_HORARIA", "America/Argentina/Buenos_Aires")

# Dirección principal (retiro de pedidos). Si el negocio tiene varias, usar SUCURSALES.
DIRECCION_NEGOCIO = os.environ.get("DIRECCION_NEGOCIO", "")

# Datos de cobro informados al cliente (ej. "*empresa.mp* - Juan Pérez").
ALIAS_TRANSFERENCIA = os.environ.get("ALIAS_TRANSFERENCIA", "")


def _parsear_sucursales(texto: str) -> list[dict]:
    """SUCURSALES es un JSON con una lista de puntos de retiro/atención:
    [{"id": "centro", "nombre": "Local Centro", "direccion": "...",
      "alias": "...", "plantilla_wa": "trabajo_listo", "idioma": "es_AR"}]
    Solo "id" es obligatorio. "alias" vacío → se usa ALIAS_TRANSFERENCIA.
    "plantilla_wa" vacía → el aviso de trabajo listo sale como texto libre."""
    import json
    import logging
    if not (texto or "").strip():
        return []
    try:
        datos = json.loads(texto)
    except json.JSONDecodeError as e:
        logging.getLogger(__name__).error("SUCURSALES no es un JSON válido: %s", e)
        return []
    if not isinstance(datos, list):
        return []
    return [s for s in datos if isinstance(s, dict) and str(s.get("id") or "").strip()]


SUCURSALES = _parsear_sucursales(os.environ.get("SUCURSALES", ""))


def obtener_sucursal(sucursal_id: str) -> dict | None:
    sid = (sucursal_id or "").strip().lower()
    return next((s for s in SUCURSALES if str(s["id"]).strip().lower() == sid), None)


def _seccion_identidad() -> str:
    """Datos del negocio configurados, para el system prompt — así el bot los
    conoce sin repetirlos en cada knowledge/*.md."""
    lineas = []
    if BOT_NOMBRE:
        lineas.append(f"- Tu nombre (asistente): {BOT_NOMBRE}")
    if NOMBRE_NEGOCIO and NOMBRE_NEGOCIO != "BridgeBot":
        lineas.append(f"- Negocio: {NOMBRE_NEGOCIO}")
    if DIRECCION_NEGOCIO:
        lineas.append(f"- Dirección: {DIRECCION_NEGOCIO}")
    for s in SUCURSALES:
        partes = [s.get("nombre") or s["id"]]
        if s.get("direccion"):
            partes.append(s["direccion"])
        lineas.append(f"- Sucursal: {' — '.join(partes)}")
    if ALIAS_TRANSFERENCIA:
        lineas.append(f"- Datos para transferencias: {ALIAS_TRANSFERENCIA}")
    return "\n".join(lineas)

# ─── PANEL DE CONFIGURACIÓN (overrides guardados en DB) ───────────────────────
# Variables editables desde /dashboard sin pasar por Railway. El valor de arriba
# (env var) es el default; si hay un override guardado desde el panel, gana ese.
KNOWLEDGE_ARCHIVOS = ["agente.md", "conocimiento.md", "01_reglas_comerciales.md", "areas.json", "precios.md"]


async def recargar_configuracion():
    """Vuelve a leer los overrides de configuracion (tabla `configuracion`, claves
    `config:*`) y actualiza las variables en memoria. Se llama al arrancar y cada
    vez que se guarda algo desde el panel — nunca desde el hot path por mensaje."""
    global SALUDO, ALIAS_TRANSFERENCIA, AUTO_RESPUESTA, NOMBRE_NEGOCIO, DASHBOARD_COLOR
    global BOT_NOMBRE, DIRECCION_NEGOCIO, SUCURSALES
    global DERIVAR_AL_CONFIRMAR, MSG_DERIVACION_PEDIDO
    from db import obtener_config_todas
    overrides = await obtener_config_todas()

    if "config:SALUDO_BIENVENIDA" in overrides:
        SALUDO = overrides["config:SALUDO_BIENVENIDA"]
    if "config:ALIAS_TRANSFERENCIA" in overrides:
        ALIAS_TRANSFERENCIA = overrides["config:ALIAS_TRANSFERENCIA"]
    if "config:AUTO_RESPUESTA" in overrides:
        AUTO_RESPUESTA = overrides["config:AUTO_RESPUESTA"].lower() == "true"
    if "config:NOMBRE_NEGOCIO" in overrides:
        NOMBRE_NEGOCIO = overrides["config:NOMBRE_NEGOCIO"]
    if "config:DASHBOARD_COLOR" in overrides:
        DASHBOARD_COLOR = overrides["config:DASHBOARD_COLOR"]
    if "config:BOT_NOMBRE" in overrides:
        BOT_NOMBRE = overrides["config:BOT_NOMBRE"]
    if "config:DIRECCION_NEGOCIO" in overrides:
        DIRECCION_NEGOCIO = overrides["config:DIRECCION_NEGOCIO"]
    if "config:SUCURSALES" in overrides:
        SUCURSALES = _parsear_sucursales(overrides["config:SUCURSALES"])
    if "config:DERIVAR_AL_CONFIRMAR" in overrides:
        DERIVAR_AL_CONFIRMAR = overrides["config:DERIVAR_AL_CONFIRMAR"].lower() == "true"
    if "config:MSG_DERIVACION_PEDIDO" in overrides:
        MSG_DERIVACION_PEDIDO = overrides["config:MSG_DERIVACION_PEDIDO"]


async def recargar_conocimiento():
    """Vuelve a armar agente.md/conocimiento.md/areas.json a partir de overrides
    guardados desde el panel (tabla `configuracion`, claves `knowledge:*`), con
    fallback a los archivos en disco de siempre. No incluye precios.md — ese lo
    maneja precios.py directamente."""
    global _agente, _conocimiento, _AREAS_CONFIG, _ARCHIVOS, _AREAS, _FLUJO_CACHE
    from db import obtener_config

    agente_ov = await obtener_config("knowledge:agente.md")
    _agente = agente_ov if agente_ov is not None else _leer_archivo("agente.md")

    conocimiento_ov = await obtener_config("knowledge:conocimiento.md")
    conocimiento_base = conocimiento_ov if conocimiento_ov is not None else _leer_archivo("conocimiento.md")
    reglas_ov = await obtener_config("knowledge:01_reglas_comerciales.md")
    reglas = reglas_ov if reglas_ov is not None else _leer_archivo("01_reglas_comerciales.md")
    _conocimiento = "\n\n---\n\n".join(p for p in [conocimiento_base, reglas] if p)

    areas_ov = await obtener_config("knowledge:areas.json")
    if areas_ov is not None:
        import json
        try:
            _AREAS_CONFIG = json.loads(areas_ov)
        except json.JSONDecodeError:
            pass  # deja la version anterior si el JSON guardado quedo invalido
    else:
        _AREAS_CONFIG = _leer_areas()
    _ARCHIVOS = {a["id"]: a for a in _AREAS_CONFIG.get("archivos", [])}
    _AREAS    = {a["id"]: a for a in _AREAS_CONFIG.get("areas", [])}
    _FLUJO_CACHE = {}


async def obtener_knowledge_efectivo() -> dict[str, str]:
    """{archivo: contenido} actual de cada archivo gestionable desde el panel
    (override de DB si existe, sino el archivo en disco)."""
    from db import obtener_config
    from precios import obtener as obtener_precios
    resultado = {}
    for nombre in KNOWLEDGE_ARCHIVOS:
        if nombre == "precios.md":
            resultado[nombre] = obtener_precios()
            continue
        override = await obtener_config(f"knowledge:{nombre}")
        resultado[nombre] = override if override is not None else _leer_archivo(nombre)
    return resultado

def _leer_archivo(nombre: str) -> str:
    base_dir = os.path.dirname(os.path.abspath(__file__))
    try:
        with open(os.path.join(base_dir, "knowledge", nombre), encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""


def _leer_conocimiento_base() -> str:
    """Carga conocimiento.md + 01_* (reglas generales, siempre presentes)."""
    import glob
    base_dir = os.path.dirname(os.path.abspath(__file__))
    knowledge_dir = os.path.join(base_dir, "knowledge")
    partes = [_leer_archivo("conocimiento.md")]
    for filepath in sorted(glob.glob(os.path.join(knowledge_dir, "01_*.md"))):
        contenido = _leer_archivo(os.path.basename(filepath))
        if contenido:
            partes.append(contenido)
    return "\n\n---\n\n".join(p for p in partes if p)


_agente              = _leer_archivo("agente.md")
_conocimiento        = _leer_conocimiento_base()


def _leer_areas() -> dict:
    """Carga knowledge/areas.json — manifest de áreas/rubros del negocio.
    Opcional: si no existe (ej. negocios sin flujos por área), queda vacío."""
    import json
    base_dir = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(base_dir, "knowledge", "areas.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


_AREAS_CONFIG  = _leer_areas()
_ARCHIVOS      = {a["id"]: a for a in _AREAS_CONFIG.get("archivos", [])}
_AREAS         = {a["id"]: a for a in _AREAS_CONFIG.get("areas", [])}
_FLUJO_CACHE: dict[str, str] = {}


def _contenido_flujo(archivo_id: str) -> str:
    if archivo_id not in _FLUJO_CACHE:
        meta = _ARCHIVOS.get(archivo_id, {})
        _FLUJO_CACHE[archivo_id] = _leer_archivo(meta["archivo"]) if meta.get("archivo") else ""
    return _FLUJO_CACHE[archivo_id]


def _tabla_areas_markdown() -> str:
    areas = _AREAS_CONFIG.get("areas", [])
    if not areas:
        return ""
    filas = "\n".join(f"| {', '.join(a['keywords'])} | **{a['nombre']}** |" for a in areas)
    return (
        "Si el cliente menciona alguna de estas palabras o conceptos, identificá el área "
        "correspondiente antes de seguir preguntando:\n\n"
        f"| Si menciona... | Área |\n|---|---|\n{filas}"
    )


PALABRAS_PRECIO = {
    "precio", "precios", "presupuesto", "costo", "costos",
    "cuanto", "cuánto", "vale", "sale", "tarifa", "valor",
    "cotizacion", "cotización", "plata", "pesos", "cobran", "cobras",
}


def areas_categorias() -> dict[str, list[str]]:
    """Devuelve {nombre_area: keywords} de todas las áreas de knowledge/areas.json.
    Útil para agrupar consultas por rubro (ej. analytics) sin listas hardcodeadas."""
    return {a["nombre"]: a.get("keywords", []) for a in _AREAS.values()}


def detectar_areas(mensaje: str) -> list[str]:
    """Devuelve los ids de área cuyas keywords aparecen en el mensaje."""
    texto = mensaje.lower()
    return [
        area_id for area_id, area in _AREAS.items()
        if any(kw in texto for kw in area.get("keywords", []))
    ]


def area_bloquea_precios(areas_detectadas: list[str]) -> bool:
    """True si alguna de las áreas detectadas está marcada sin_precio (trabajos a medida)."""
    return any(_AREAS.get(area_id, {}).get("sin_precio") for area_id in areas_detectadas)


def resolver_destino_odoo(areas_detectadas: list[str]) -> str:
    """Devuelve el destino Odoo (clave de ODOO_DESTINOS) de la primera área detectada
    que tenga 'odoo_destino' configurado en areas.json. Si ninguna aplica, "default"."""
    for area_id in areas_detectadas:
        destino = _AREAS.get(area_id, {}).get("odoo_destino")
        if destino:
            return destino
    return "default"


_PROMPT_BASE = os.environ.get("BOT_SYSTEM_PROMPT", "")


def get_system_prompt(con_precios: bool = False, canal: str = "instagram",
                      areas_detectadas: list[str] | None = None) -> str:
    from precios import obtener as obtener_precios
    base = _PROMPT_BASE or _agente
    base += f"\n\n## Canal actual: {canal.upper()}"
    identidad = _seccion_identidad()
    if identidad:
        base += f"\n\n## Identidad del negocio\n{identidad}"
    if _conocimiento:
        base += f"\n\n## Información de la empresa:\n{_conocimiento}"
    if WA_NUMERO_SOPORTE:
        base += f"\n\n## Seguimiento de pedidos en curso:\nEnlace directo al equipo de producción: https://wa.me/{WA_NUMERO_SOPORTE}"

    tabla_areas = _tabla_areas_markdown()
    if tabla_areas:
        base += f"\n\n## Áreas y flujos del negocio\n{tabla_areas}"

    archivos_incluidos: set[str] = set()
    for area_id in areas_detectadas or []:
        area = _AREAS.get(area_id)
        if not area:
            continue
        if area.get("instrucciones"):
            base += f"\n\n## {area['nombre']} — instrucciones:\n{area['instrucciones']}"
        archivo_id = area.get("archivo_id")
        if archivo_id and archivo_id not in archivos_incluidos:
            archivos_incluidos.add(archivo_id)
            contenido = _contenido_flujo(archivo_id)
            if contenido:
                nombre = _ARCHIVOS.get(archivo_id, {}).get("nombre", archivo_id)
                base += f"\n\n## Flujo de atención — {nombre}:\n{contenido}"

    if con_precios:
        precios = obtener_precios()
        if precios:
            base += f"\n\n## Lista de precios:\n{precios}"
    return base

# ─── ODOO CRM ─────────────────────────────────────────────────────────────────
ODOO_URL     = os.environ.get("ODOO_URL", "").rstrip("/")

# Gestión de pedidos propia de BridgeBot (sin Odoo): los pedidos confirmados por
# el cliente se guardan en la tabla `pedidos` y se gestionan desde /dashboard.
# Por defecto se activa cuando no hay Odoo configurado.
PEDIDOS_LOCALES = os.environ.get("PEDIDOS_LOCALES", "false" if ODOO_URL else "true").lower() == "true"

# Derivación del chat a una persona cuando el cliente confirma el pedido: el bot
# se pausa en ese chat (el operador arma el pedido y atiende desde el dashboard) y
# vuelve solo cuando el pedido queda listo / en camino, se entrega o se cancela —
# o antes, con "Devolver al bot". Editable desde el panel.
DERIVAR_AL_CONFIRMAR = os.environ.get("DERIVAR_AL_CONFIRMAR", "true").lower() == "true"
MSG_DERIVACION_PEDIDO = os.environ.get(
    "MSG_DERIVACION_PEDIDO",
    "Desde ahora te atiende una persona de la sucursal por este mismo chat 🙌",
)

# Avisos al cliente cuando la sucursal cambia el estado del pedido desde el panel.
# Placeholders: {nombre}, {nro}, {total}. Vacío = no se avisa en ese estado.
MSG_PEDIDO_CONFIRMADO = os.environ.get(
    "MSG_PEDIDO_CONFIRMADO",
    "¡Hola {nombre}! Tu pedido *#{nro}* fue confirmado ✅ Total: *{total}*. Te avisamos cuando esté listo.",
)
MSG_PEDIDO_LISTO_RETIRO = os.environ.get(
    "MSG_PEDIDO_LISTO_RETIRO",
    "¡Hola {nombre}! Tu pedido *#{nro}* ya está listo para retirar 🍦 ¡Te esperamos!",
)
MSG_PEDIDO_EN_CAMINO = os.environ.get(
    "MSG_PEDIDO_EN_CAMINO",
    "¡Hola {nombre}! Tu pedido *#{nro}* ya salió y está en camino 🛵",
)
ODOO_API_KEY = os.environ.get("ODOO_API_KEY", "")
ODOO_DB      = os.environ.get("ODOO_DB", "")
ODOO_LOGIN   = os.environ.get("ODOO_LOGIN", "")

# Routing multi-company genérico: cualquier negocio con más de una empresa/responsable
# en Odoo puede definir env vars ODOO_DESTINO_<CLAVE>="company_id:user_id" (ej.
# ODOO_DESTINO_VENTAS="5:10") y referenciar <clave> desde el campo "odoo_destino" de
# cada área en knowledge/areas.json. Si no hay ninguna definida, se usa la empresa/
# usuario por defecto (ver _resolver_destino en odoo_crm.py).
ODOO_DESTINOS = {
    k[len("ODOO_DESTINO_"):].lower(): v
    for k, v in os.environ.items()
    if k.startswith("ODOO_DESTINO_") and v
}

# Campo de sale.order con el saldo pendiente que se informa en "trabajo listo"
# (suele ser un campo custom, ej. de Studio). Vacío → se informa amount_total.
ODOO_CAMPO_SALDO = os.environ.get("ODOO_CAMPO_SALDO", "").strip()

# Usuarios adicionales a notificar al crear un lead (IDs separados por coma, ej. "3,7")
ODOO_NOTIFICAR_USUARIOS = [
    int(u.strip()) for u in os.environ.get("ODOO_NOTIFICAR_USUARIOS", "").split(",")
    if u.strip().isdigit()
]

# ─── BASE DE DATOS ────────────────────────────────────────────────────────────
# Local: docker-compose.yml. Producción (Railway): la inyecta el plugin de Postgres.
DATABASE_URL = os.environ.get("DATABASE_URL", "")

# ─── API EXTERNA ──────────────────────────────────────────────────────────────
# Clave para endpoints que llaman servicios externos (ej: Odoo)
BRIDGE_API_KEY = os.environ.get("BRIDGE_API_KEY", "")

# Mensajes WA para notificaciones desde Odoo. Placeholders:
#   {nombre} {nro_orden} {monto} {empresa} {direccion} {alias} {datos_pago}
# {datos_pago} = "Alias : <alias>\nEnviar comprobante ... por favor.\n\n" si hay
# alias configurado, o vacío si no — así el mensaje no queda con un alias en blanco.
# Si se usa una plantilla de Meta (WA_PLANTILLA_ORDEN_CONFIRMADA / "plantilla_wa"
# de la sucursal), este texto es solo el que queda registrado en el historial y el
# chatter: debe reflejar el body aprobado en Meta.
WA_MSG_ORDEN_CONFIRMADA = os.environ.get(
    "WA_MSG_ORDEN_CONFIRMADA",
    "Hola {nombre},\n\n"
    "Te enviamos el presupuesto solicitado, *{nro_orden}* de *{empresa}*, por un total de *{monto}*.\n\n"
    "{datos_pago}"
    "Gracias."
)
WA_MSG_TRABAJO_LISTO = os.environ.get(
    "WA_MSG_TRABAJO_LISTO",
    "Hola {nombre} 👋 Tu pedido *#{nro_orden}* ya está listo. "
    "¡Podés pasar a retirarlo cuando quieras!"
)
WA_MSG_TRABAJO_LISTO_SUCURSAL = os.environ.get(
    "WA_MSG_TRABAJO_LISTO_SUCURSAL",
    "Hola {nombre},\n\n"
    "Tu trabajo *{nro_orden}* ya está listo, podés pasar a retirarlo por {direccion}.\n\n"
    "Saldo de *{monto}*.\n\n"
    "{datos_pago}"
    "Gracias."
)

# Plantilla de Meta para "orden confirmada" (necesaria fuera de la ventana de 24hs).
# Vacía → se envía WA_MSG_ORDEN_CONFIRMADA como texto libre. Parámetros que recibe,
# en orden: nombre, nro_orden, empresa, símbolo de moneda, monto.
WA_PLANTILLA_ORDEN_CONFIRMADA = os.environ.get("WA_PLANTILLA_ORDEN_CONFIRMADA", "")
WA_PLANTILLA_IDIOMA = os.environ.get("WA_PLANTILLA_IDIOMA", "es_AR")


def datos_pago(alias: str, texto_comprobante: str = "Enviar comprobante por favor.") -> str:
    return f"Alias :   {alias}\n{texto_comprobante}\n\n" if alias else ""

# ─── TELEGRAM (bot interno del equipo) ────────────────────────────────────────
# Bot de uso interno (no atiende clientes): el comando /tarea crea un
# project.task personal en Odoo. Un bot de Telegram distinto por cliente/rama,
# cada uno con su propio token y configuración.
#
# Quién puede usarlo se valida por Odoo, no por una lista fija de chats: cada
# usuario comparte su teléfono (botón nativo de Telegram) + su correo de Odoo
# una sola vez (ver routers/webhooks_telegram.py), y se valida que ese correo
# sea un res.users real cuyo teléfono/móvil coincida (odoo_crm.validar_usuario).
# Las tareas creadas, en cambio, siempre quedan asignadas al mismo usuario fijo
# (TELEGRAM_ODOO_USER_ID) sin importar quién las pidió.
TELEGRAM_BOT_TOKEN      = os.environ.get("TELEGRAM_BOT_TOKEN", "")
# Secreto que Telegram devuelve en el header X-Telegram-Bot-Api-Secret-Token en
# cada update (se configura al registrar el webhook, ver /telegram/set-webhook).
TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
# Proyecto y usuario de Odoo donde se crean las tareas de /tarea.
TELEGRAM_ODOO_PROJECT_ID = os.environ.get("TELEGRAM_ODOO_PROJECT_ID", "")
TELEGRAM_ODOO_USER_ID    = os.environ.get("TELEGRAM_ODOO_USER_ID", "")

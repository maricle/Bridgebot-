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
IG_ACCOUNT_ID   = os.environ.get("IG_ACCOUNT_ID", "17841456843060136")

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

# ─── DASHBOARD ────────────────────────────────────────────────────────────────
NOMBRE_NEGOCIO   = os.environ.get("NOMBRE_NEGOCIO", "BridgeBot")
DASHBOARD_COLOR  = os.environ.get("DASHBOARD_COLOR", "#4f46e5")

# ─── PANEL DE CONFIGURACIÓN (overrides guardados en DB) ───────────────────────
# Variables editables desde /dashboard sin pasar por Railway. El valor de arriba
# (env var) es el default; si hay un override guardado desde el panel, gana ese.
KNOWLEDGE_ARCHIVOS = ["agente.md", "conocimiento.md", "01_reglas_comerciales.md", "areas.json", "precios.md"]

# Credenciales de Meta editables desde Configuración → WhatsApp / Instagram / Webhooks.
# Se guardan en `configuracion` como `canal:<CLAVE>`; si no hay nada guardado se usa
# la variable de entorno. clave del panel → (variable de este módulo, es secreta)
CANALES_CLAVES = {
    "WA_ACCESS_TOKEN":   ("WA_ACCESS_TOKEN", True),
    "WA_PHONE_ID":       ("WA_PHONE_ID", False),
    "IG_ACCESS_TOKEN":   ("IG_ACCESS_TOKEN", True),
    "IG_ACCOUNT_ID":     ("IG_ACCOUNT_ID", False),
    "META_APP_SECRET":   ("APP_SECRET", True),
    "META_VERIFY_TOKEN": ("VERIFY_TOKEN", False),
}
_CANALES_ENV = {clave: globals()[var] for clave, (var, _) in CANALES_CLAVES.items()}
CANALES_ORIGEN = {clave: "env" for clave in CANALES_CLAVES}  # "panel" | "env"


async def recargar_configuracion():
    """Vuelve a leer los overrides de configuracion (tabla `configuracion`, claves
    `config:*`) y actualiza las variables en memoria. Se llama al arrancar y cada
    vez que se guarda algo desde el panel — nunca desde el hot path por mensaje."""
    global SALUDO, ALIAS_TRANSFERENCIA, AUTO_RESPUESTA, NOMBRE_NEGOCIO, DASHBOARD_COLOR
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

    for clave, (variable, _) in CANALES_CLAVES.items():
        valor = overrides.get(f"canal:{clave}")
        if valor:
            globals()[variable] = valor
            CANALES_ORIGEN[clave] = "panel"
        else:
            globals()[variable] = _CANALES_ENV[clave]
            CANALES_ORIGEN[clave] = "env"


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


def _contiene_keyword(texto: str, keyword: str) -> bool:
    """Match por palabra completa, aceptando el plural: "placa" matchea "placas"
    pero no "placard"; "led" no matchea "Ledesma" ni "tela" a "Estela"."""
    import re
    return re.search(rf"(?<!\w){re.escape(keyword.lower())}(?:s|es)?(?!\w)", texto) is not None


def detectar_areas(mensaje: str) -> list[str]:
    """Devuelve los ids de área cuyas keywords aparecen en el mensaje."""
    texto = mensaje.lower()
    return [
        area_id for area_id, area in _AREAS.items()
        if any(_contiene_keyword(texto, kw) for kw in area.get("keywords", []))
    ]


def area_incluye_precios(areas_detectadas: list[str]) -> bool:
    """True si alguna área detectada está marcada "incluir_precios": el bot vende
    con precio de lista y tiene que poder informarlo sin que el cliente pregunte."""
    return any(_AREAS.get(area_id, {}).get("incluir_precios") for area_id in areas_detectadas)


def area_bloquea_precios(areas_detectadas: list[str]) -> bool:
    """True si alguna de las áreas detectadas está marcada sin_precio (trabajos a medida)."""
    return any(_AREAS.get(area_id, {}).get("sin_precio") for area_id in areas_detectadas)


def areas_a_derivar() -> list[dict]:
    """Áreas marcadas con "derivar": true en areas.json (pedidos a medida que
    atiende una persona: el bot junta los datos básicos y deriva)."""
    return [a for a in _AREAS.values() if a.get("derivar")]


# ─── DERIVACIÓN A OPERADOR ─────────────────────────────────────────────────────
# Claude marca la derivación con [DERIVAR: motivo] al final de su respuesta; ai.py
# lo quita antes de mandarle el mensaje al cliente (ver ai._extraer_derivacion).
MOTIVOS_DERIVACION = {
    "a_medida":        "Pedido a medida",
    "pide_persona":    "Pidió hablar con una persona",
    "reclamo":         "Reclamo",
    "sin_informacion": "El bot no tenía la información",
    "no_avanza":       "La conversación no avanzaba",
    "otro":            "Otro",
}

ZONA_HORARIA = os.environ.get("ZONA_HORARIA", "America/Argentina/Buenos_Aires")

_DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def _ahora_texto() -> str:
    import datetime
    from zoneinfo import ZoneInfo
    ahora = datetime.datetime.now(ZoneInfo(ZONA_HORARIA))
    return f"{_DIAS[ahora.weekday()]} {ahora:%d/%m/%Y %H:%M}"


def _seccion_derivacion() -> str:
    """Instrucciones genéricas de derivación — van siempre al final del prompt."""
    areas = areas_a_derivar()
    linea_areas = ""
    if areas:
        nombres = ", ".join(a["nombre"] for a in areas)
        linea_areas = (
            f"\n- Es un pedido a medida ({nombres}): primero juntá los datos que piden las "
            "instrucciones de esa área (de a uno; si el cliente no tiene alguno, seguí igual) y después derivá."
        )
    motivos = ", ".join(m for m in MOTIVOS_DERIVACION if m != "otro")
    return (
        "\n\n## Derivación a una persona del equipo\n"
        "Cuando corresponda pasar la conversación a una persona, escribí tu mensaje para el cliente "
        "y terminá la respuesta con el marcador `[DERIVAR: motivo]` en una línea aparte. "
        f"El cliente no ve el marcador. Motivos válidos: {motivos}.\n"
        "Derivá cuando:"
        f"{linea_areas}"
        "\n- El cliente pide hablar con una persona."
        "\n- Es un reclamo o el cliente está molesto."
        "\n- No tenés la información para responder. Nunca inventes datos ni precios."
        "\n- Llevás dos respuestas sin que la conversación avance (el cliente repite o no se entiende)."
        "\nEn el mensaje avisale que una persona del equipo sigue la conversación por este mismo chat. "
        "Si la información de la empresa tiene un horario de atención y ahora es fuera de ese horario, "
        "decile cuándo lo van a contactar según ese horario. No prometas tiempos que no estén en la información."
        f"\nFecha y hora actual: {_ahora_texto()}."
    )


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

    # Con catálogo de Odoo configurado la lista va siempre (el bot tiene que saber qué
    # productos existen aunque no pregunten el precio); precios.md queda para reglas.
    import catalogo
    lista_odoo = catalogo.texto_lista()
    if lista_odoo or con_precios:
        precios = obtener_precios()
        partes = [t for t in (lista_odoo, precios) if t]
        if partes:
            base += "\n\n## Lista de precios:\n" + "\n\n".join(partes)
    base += _seccion_derivacion()
    return base

# ─── ODOO CRM ─────────────────────────────────────────────────────────────────
ODOO_URL     = os.environ.get("ODOO_URL", "").rstrip("/")
ODOO_API_KEY = os.environ.get("ODOO_API_KEY", "")
ODOO_DB      = os.environ.get("ODOO_DB", "")
ODOO_LOGIN   = os.environ.get("ODOO_LOGIN", "")

# Routing multi-company genérico: cualquier negocio con más de una empresa/responsable
# en Odoo puede definir env vars ODOO_DESTINO_<CLAVE>="company_id:user_id" (ej.
# ODOO_DESTINO_OFICINA="5:10") y referenciar <clave> desde el campo "odoo_destino" de
# cada área en knowledge/areas.json. Si no hay ninguna definida, se usa la empresa/
# usuario por defecto (ver _resolver_destino en odoo_crm.py).
ODOO_DESTINOS = {
    k[len("ODOO_DESTINO_"):].lower(): v
    for k, v in os.environ.items()
    if k.startswith("ODOO_DESTINO_") and v
}

# Usuarios adicionales a notificar al crear un lead (IDs separados por coma, ej. "3,7")
ODOO_NOTIFICAR_USUARIOS = [
    int(u.strip()) for u in os.environ.get("ODOO_NOTIFICAR_USUARIOS", "").split(",")
    if u.strip().isdigit()
]

# Usuarios de Odoo que reciben una tarea (actividad To-Do) y una notificación en
# la bandeja de entrada cada vez que el bot deriva una conversación (IDs de
# res.users separados por coma, ej. "10"). Vacío = no se avisa a nadie extra.
ODOO_DERIVACION_USUARIOS = [
    int(u.strip()) for u in os.environ.get("ODOO_DERIVACION_USUARIOS", "").split(",")
    if u.strip().isdigit()
]

# ─── BASE DE DATOS ────────────────────────────────────────────────────────────
# Local: docker-compose.yml. Producción (Railway): la inyecta el plugin de Postgres.
DATABASE_URL = os.environ.get("DATABASE_URL", "")

# ─── API EXTERNA ──────────────────────────────────────────────────────────────
# Clave para endpoints que llaman servicios externos (ej: Odoo)
BRIDGE_API_KEY = os.environ.get("BRIDGE_API_KEY", "")

# Alias de transferencia bancaria informado en el mensaje de orden confirmada
ALIAS_TRANSFERENCIA = os.environ.get("ALIAS_TRANSFERENCIA", "")

# Plantillas de mensajes WA para notificaciones desde Odoo
# Placeholders disponibles: {nombre}, {nro_orden}, {monto}, {empresa} (los últimos dos solo en orden confirmada)
# orden confirmada se envía como plantilla de Meta ("presupuesto_2") — este texto es
# solo el que queda registrado en el historial/chatter, debe reflejar el body aprobado.
WA_MSG_ORDEN_CONFIRMADA = os.environ.get(
    "WA_MSG_ORDEN_CONFIRMADA",
    "Hola {nombre},\n\n"
    "Te enviamos el presupuesto solicitado, *{nro_orden}* de *{empresa}*, por un total de *{monto}*.\n\n"
    "Alias :  *Gideas.oficina* - Clelia Fernández (oficina)\n\n"
    "Enviar comprobante de la seña por favor.\n\n"
    "Gracias."
)
WA_MSG_TRABAJO_LISTO = os.environ.get(
    "WA_MSG_TRABAJO_LISTO",
    "Hola {nombre} 👋 Tu pedido *#{nro_orden}* ya está listo. "
    "¡Podés pasar a retirarlo cuando quieras!"
)

# Nombres de las plantillas de Meta para "trabajo listo" según sucursal —
# ajustar por env var si el nombre real aprobado difiere del default.
WA_PLANTILLA_TRABAJO_LISTO_TALLER = os.environ.get("WA_PLANTILLA_TRABAJO_LISTO_TALLER", "trabajo_listo_taller")
WA_PLANTILLA_TRABAJO_LISTO_OFICINA = os.environ.get("WA_PLANTILLA_TRABAJO_LISTO_OFICINA", "trabajo_listo")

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

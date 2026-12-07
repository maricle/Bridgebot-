import base64
import contextlib
import logging
import re
from typing import Any

import httpx

from config import (BOT_NOMBRE, MODO_DEV, ODOO_API_KEY, ODOO_DB, ODOO_DESTINOS,
                    ODOO_LOGIN, ODOO_NOTIFICAR_USUARIOS, ODOO_URL,
                    TELEGRAM_ODOO_PROJECT_ID, TELEGRAM_ODOO_USER_ID)
from utils import solo_digitos, sufijo_telefono

log = logging.getLogger(__name__)

JSONRPC_URL = f"{ODOO_URL}/jsonrpc" if ODOO_URL else ""


async def _autenticar(client: httpx.AsyncClient) -> int | None:
    """Retorna el uid numérico del usuario autenticado."""
    try:
        resp = await client.post(
            JSONRPC_URL,
            json={
                "jsonrpc": "2.0",
                "method": "call",
                "id": 1,
                "params": {
                    "service": "common",
                    "method": "authenticate",
                    "args": [ODOO_DB, ODOO_LOGIN, ODOO_API_KEY, {}],
                },
            },
            timeout=15,
        )
        data = resp.json()
        uid = data.get("result")
        if not uid:
            log.error("Odoo auth fallida: %s", data.get("error"))
            return None
        return uid
    except Exception as e:
        log.error("Error autenticando en Odoo: %s", e)
        return None


async def _execute_kw(client: httpx.AsyncClient, uid: int, model: str,
                      method: str, args: list, kwargs: dict | None = None,
                      timeout: float = 15) -> Any:
    kwargs = kwargs or {}
    resp = await client.post(
        JSONRPC_URL,
        json={
            "jsonrpc": "2.0",
            "method": "call",
            "id": 2,
            "params": {
                "service": "object",
                "method": "execute_kw",
                "args": [ODOO_DB, uid, ODOO_API_KEY, model, method, args, kwargs],
            },
        },
        timeout=timeout,
    )
    data = resp.json()
    if "error" in data:
        raise Exception(f"Odoo RPC error: {data['error']}")
    return data["result"]


class _OdooNoDisponible(Exception):
    """Odoo no está configurado (falta URL/API key/login) o la autenticación falló."""


@contextlib.asynccontextmanager
async def _sesion():
    """Abre un cliente httpx autenticado contra Odoo.

    Levanta _OdooNoDisponible si falta configuración o si falla la
    autenticación — el caller la captura junto con Exception general para
    loggear el motivo específico y devolver su valor por defecto."""
    if not ODOO_URL or not ODOO_API_KEY or not ODOO_LOGIN:
        raise _OdooNoDisponible("Odoo no configurado")
    async with httpx.AsyncClient() as client:
        uid = await _autenticar(client)
        if not uid:
            raise _OdooNoDisponible("Autenticación fallida")
        yield client, uid


_URL_RE = re.compile(r'https?://[^\s<>"\']+')


def _extraer_links(historial: list) -> list[str]:
    vistos: set[str] = set()
    links: list[str] = []
    for m in historial:
        if m.get("role") != "user":
            continue
        for url in _URL_RE.findall(m.get("content", "")):
            if url not in vistos:
                vistos.add(url)
                links.append(url)
    return links


def _transcripcion_html(historial: list) -> str:
    if not historial:
        return ""
    import html as _html
    partes = ["<hr/><p><b>TRANSCRIPCIÓN DEL CHAT</b></p>"]
    for m in historial:
        label = "<b>Cliente:</b>" if m["role"] == "user" else f"<b>{BOT_NOMBRE}:</b>"
        texto = _html.escape(m["content"]).replace("\n", "<br/>")
        partes.append(f"<p>{label} {texto}</p>")
    return "".join(partes)



async def _adjuntar_archivo(client: httpx.AsyncClient, uid: int, lead_id: int,
                             arch: dict, canal: str):
    """Descarga el archivo de Meta y lo adjunta al lead en Odoo."""
    try:
        content = None
        filename = f"adjunto_{arch.get('media_id') or 'ig'}"

        _TIPO_EXT = {"image": "jpg", "video": "mp4", "audio": "m4a",
                     "document": "pdf", "sticker": "webp"}

        if canal == "whatsapp" and arch.get("media_id"):
            from config import WA_ACCESS_TOKEN
            meta = await client.get(
                f"https://graph.facebook.com/v19.0/{arch['media_id']}",
                headers={"Authorization": f"Bearer {WA_ACCESS_TOKEN}"},
                timeout=15,
            )
            if meta.status_code == 200:
                download_url = meta.json().get("url", "")
                mime = meta.json().get("mime_type", "application/octet-stream")
                ext = mime.split("/")[-1].split(";")[0]
                filename = f"{filename}.{ext}"
                dl = await client.get(download_url, headers={"Authorization": f"Bearer {WA_ACCESS_TOKEN}"}, timeout=30)
                if dl.status_code == 200:
                    content = dl.content

        elif arch.get("url"):
            from config import IG_ACCESS_TOKEN
            dl = await client.get(arch["url"], headers={"Authorization": f"Bearer {IG_ACCESS_TOKEN}"}, timeout=30)
            if dl.status_code == 200:
                content = dl.content
                tipo = arch.get("tipo", "file")
                ext = _TIPO_EXT.get(tipo, tipo)
                filename = f"{filename}.{ext}"

        if content:
            await _execute_kw(client, uid, "ir.attachment", "create", [{
                "name": filename,
                "datas": base64.b64encode(content).decode(),
                "res_model": "crm.lead",
                "res_id": lead_id,
            }])
            log.info("Archivo adjuntado al lead %s: %s", lead_id, filename)
    except Exception as e:
        log.error("Error adjuntando archivo al lead %s: %s", lead_id, e)


_PAGINA_TAREAS = 1000
_MAX_TAREAS = 50000  # techo de seguridad


async def sincronizar_tareas() -> list[dict]:
    """
    Trae project.task de Odoo desde el 2026-01-01 con órdenes confirmadas.
    El nro de orden se extrae del nombre con el patrón '2026-09374 - CLIENTE'.

    Ruta para obtener el cliente real:
      project.task → sale_order_id → sale.order.partner_id → res.partner
    (el partner_id del task suele estar vacío o ser un contacto secundario)
    """
    try:
        async with _sesion() as (client, uid):
            # Paso 1a: tareas con orden de venta desde 2026 (sin filtrar por estado aún)
            # Paginado: con un solo search_read de limit 1000 quedaban afuera las
            # tareas más allá de las primeras 1000 y el bot no encontraba esos pedidos.
            tasks_raw = []
            while True:
                pagina = await _execute_kw(
                    client, uid, "project.task", "search_read",
                    [[["sale_order_id", "!=", False],
                      ["create_date", ">=", "2026-01-01"]]],
                    {"fields": ["id", "name", "stage_id", "sale_order_id"],
                     "order": "id desc", "limit": _PAGINA_TAREAS, "offset": len(tasks_raw)},
                ) or []
                tasks_raw.extend(pagina)
                if len(pagina) < _PAGINA_TAREAS or len(tasks_raw) >= _MAX_TAREAS:
                    break
            if not tasks_raw:
                log.info("sincronizar_tareas: sin tareas en Odoo desde 2026-01-01")
                return []

            log.info("sincronizar_tareas: %d tareas encontradas antes de filtrar estado", len(tasks_raw))

            # Paso 1b: traer sale.orders y filtrar solo confirmadas (sale/done) en Python
            sale_order_ids = list({
                t["sale_order_id"][0]
                for t in tasks_raw
                if isinstance(t.get("sale_order_id"), list)
            })
            so_data = await _execute_kw(
                client, uid, "sale.order", "search_read",
                [[["id", "in", sale_order_ids]]],
                {"fields": ["id", "partner_id", "state"]},
            )
            sale_orders: dict[int, dict] = {
                so["id"]: so for so in so_data
                if so.get("state") in ("sale", "done")
            }
            log.info("sincronizar_tareas: %d órdenes confirmadas (de %d con tarea)", len(sale_orders), len(sale_order_ids))

            # Solo mantener tareas con órdenes confirmadas
            tasks_raw = [
                t for t in tasks_raw
                if isinstance(t.get("sale_order_id"), list)
                and t["sale_order_id"][0] in sale_orders
            ]
            if not tasks_raw:
                log.info("sincronizar_tareas: sin tareas con órdenes confirmadas")
                return []

            # Paso 2: verificar que las sale.orders traen partner_id
            so_sin_partner = [so["id"] for so in sale_orders.values() if not isinstance(so.get("partner_id"), list)]
            if so_sin_partner:
                log.warning("sincronizar_tareas: %d órdenes sin partner_id: %s", len(so_sin_partner), so_sin_partner[:5])

            # Paso 3: traer teléfono, nombre y documento del partner
            partner_ids = list({
                so["partner_id"][0]
                for so in sale_orders.values()
                if isinstance(so.get("partner_id"), list)
            })
            log.info("sincronizar_tareas: buscando %d partners únicos", len(partner_ids))

            partner_data = await _execute_kw(
                client, uid, "res.partner", "search_read",
                [[["id", "in", partner_ids]]],
                {"fields": ["id", "name", "phone", "vat"]},
            )
            partners: dict[int, dict] = {p["id"]: p for p in partner_data}

            # Log de muestra para verificar datos del partner
            muestra = [
                {"id": p["id"], "name": p.get("name"), "phone": p.get("phone")}
                for p in partner_data[:3]
            ]
            log.info("sincronizar_tareas: muestra de partners obtenidos: %s", muestra)

        tareas = []
        for t in tasks_raw:
            sale_ref    = t.get("sale_order_id")
            so_id       = sale_ref[0] if isinstance(sale_ref, list) else 0
            sale_name   = sale_ref[1] if isinstance(sale_ref, list) else ""
            so          = sale_orders.get(so_id, {})
            p_ref       = so.get("partner_id")
            partner     = partners.get(p_ref[0] if isinstance(p_ref, list) else 0, {})

            telefono = solo_digitos(partner.get("phone") or "")
            stage_name = t["stage_id"][1] if isinstance(t.get("stage_id"), list) else ""

            m = re.match(r"^\d{4}-(\d+)", t["name"])
            nro_orden = m.group(1) if m else ""

            tareas.append({
                "odoo_id":         t["id"],
                "task_name":       t["name"],
                "nro_orden":       nro_orden,
                "stage":           stage_name,
                "partner_name":    partner.get("name") or "",
                "telefono":        telefono,
                "documento":       partner.get("vat") or "",
                "sale_order_name": sale_name,
            })

        sin_tel = sum(1 for t in tareas if not t["telefono"])
        log.info("Odoo sync tareas: %d obtenidas, %d sin teléfono", len(tareas), sin_tel)
        return tareas
    except _OdooNoDisponible:
        return []
    except Exception as e:
        log.error("Error sincronizando tareas de Odoo: %s", e)
        return []


async def sincronizar_clientes() -> list[dict]:
    """Trae todos los res.partner con teléfono de Odoo para sync nocturno."""
    try:
        async with _sesion() as (client, uid):
            partners = await _execute_kw(
                client, uid, "res.partner", "search_read",
                [[["phone", "!=", False], ["active", "=", True]]],
                {"fields": ["id", "name", "phone", "email"], "limit": 5000},
            )
        clientes = []
        for p in partners:
            digitos = solo_digitos(p.get("phone") or "")
            if len(digitos) >= 7:
                clientes.append({
                    "odoo_id":  p["id"],
                    "nombre":   p.get("name") or "",
                    "telefono": digitos,
                    "email":    p.get("email") or "",
                })
        log.info("Odoo sync: %d partners con teléfono", len(clientes))
        return clientes
    except _OdooNoDisponible:
        return []
    except Exception as e:
        log.error("Error sincronizando clientes de Odoo: %s", e)
        return []


async def buscar_orden_por_id(order_id: int) -> dict | None:
    """Busca una sale.order por id via JSON-RPC.

    Se usa cuando el webhook de "trabajo listo" no manda el número de orden
    en el payload — el selector de campos del Webhook nativo de Odoo es
    limitado y a veces solo deja elegir Cliente y URL de acceso."""
    try:
        async with _sesion() as (client, uid):
            ordenes = await _execute_kw(
                client, uid, "sale.order", "search_read",
                [[["id", "=", order_id]]],
                {"fields": ["id", "name", "amount_total", "access_url", "partner_id", "x_studio_saldo"], "limit": 1},
            )
            return ordenes[0] if ordenes else None
    except _OdooNoDisponible:
        return None
    except Exception as e:
        log.error("Error buscando orden %s en Odoo: %s", order_id, e)
        return None


async def registrar_nota(model: str, record_id: int, mensaje: str) -> bool:
    """Registra un mensaje en el chatter (historial) de un registro de Odoo."""
    if MODO_DEV:
        log.info("MODO_DEV activo — nota NO registrada en Odoo (simulada): %s#%s", model, record_id)
        return True
    try:
        async with _sesion() as (client, uid):
            await _execute_kw(
                client, uid, model, "message_post",
                [[record_id]], {"body": mensaje},
            )
        log.info("Nota registrada en Odoo %s#%s", model, record_id)
        return True
    except _OdooNoDisponible:
        return False
    except Exception as e:
        log.error("Error registrando nota en Odoo (%s#%s): %s", model, record_id, e)
        return False


async def _resolver_cliente_odoo(user_id: str) -> tuple[dict, str, dict | None]:
    """Resuelve los datos locales (nombre/teléfono/canal) de un user_id de
    BridgeBot y su contraparte sincronizada en Odoo (tabla clientes_odoo).
    El cliente es None si no hay teléfono o todavía no está sincronizado."""
    from db import buscar_cliente_odoo_por_telefono, obtener_datos_cliente
    datos = await obtener_datos_cliente(user_id)
    telefono = datos.get("telefono") or solo_digitos(user_id)
    cliente = await buscar_cliente_odoo_por_telefono(telefono) if telefono else None
    return datos, telefono, cliente


async def _registrar_nota_cliente_y_orden(user_id: str, odoo_id: int, mensaje: str) -> None:
    """Publica la nota en el chatter del contacto y, si el cliente tiene una
    orden activa (última orden notificada por un webhook de Odoo), también en
    el chatter de esa orden — así lo que pasa después de "orden confirmada" o
    "trabajo listo" (ej. el cliente manda el comprobante) queda visible ahí."""
    await registrar_nota("res.partner", odoo_id, mensaje)
    from db import obtener_ultima_orden
    order_id = await obtener_ultima_orden(user_id)
    if order_id:
        await registrar_nota_orden(order_id, mensaje)


async def registrar_mensaje_historial(user_id: str, rol: str, contenido: str) -> None:
    """Refleja un mensaje (entrante o saliente) como nota en el chatter del contacto
    en Odoo, si ese cliente ya está sincronizado (tabla clientes_odoo).

    Se dispara en background desde db.guardar_mensaje() para cada mensaje que
    BridgeBot recibe o manda — nunca debe bloquear ni propagar excepciones."""
    try:
        datos, telefono, cliente = await _resolver_cliente_odoo(user_id)
        if not cliente:
            return
        canal = datos.get("canal") or ("whatsapp" if telefono == solo_digitos(user_id) else "")
        canal_nombre = "WhatsApp" if canal == "whatsapp" else "Instagram" if canal == "instagram" else (canal or "Mensaje").capitalize()
        flecha = f"{canal_nombre} ->" if rol == "user" else f"{canal_nombre} <-"
        await _registrar_nota_cliente_y_orden(user_id, cliente["odoo_id"], f"{flecha} {contenido}")
    except Exception as e:
        log.error("Error registrando mensaje en historial de Odoo (user=%s): %s", user_id, e)


async def notificar_comprobante_pago(user_id: str, datos: dict) -> None:
    """Publica en el chatter del contacto en Odoo que se recibió un comprobante
    de pago, con los datos que Claude extrajo del PDF. No hace nada si el
    cliente no está sincronizado en Odoo (tabla clientes_odoo)."""
    try:
        _, _, cliente = await _resolver_cliente_odoo(user_id)
        if not cliente:
            return

        lineas = ["💰 Comprobante de pago recibido por WhatsApp"]
        etiquetas = [
            ("monto", "Monto"), ("fecha", "Fecha"), ("destino", "Destino"),
            ("operacion", "Operación"), ("banco", "Banco"),
        ]
        for clave, etiqueta in etiquetas:
            if datos.get(clave):
                lineas.append(f"{etiqueta}: {datos[clave]}")

        await _registrar_nota_cliente_y_orden(user_id, cliente["odoo_id"], "\n".join(lineas))
    except Exception as e:
        log.error("Error notificando comprobante de pago a Odoo (user=%s): %s", user_id, e)


async def notificar_documento_recibido(user_id: str) -> None:
    """Publica en el chatter del contacto en Odoo que se recibió un documento
    por WhatsApp que no se pudo identificar como comprobante de pago (no es
    PDF con texto, o Claude determinó que no lo es). No hace nada si el
    cliente no está sincronizado en Odoo (tabla clientes_odoo)."""
    try:
        _, _, cliente = await _resolver_cliente_odoo(user_id)
        if not cliente:
            return
        await _registrar_nota_cliente_y_orden(user_id, cliente["odoo_id"], "📄 WhatsApp -> Se recibió un documento")
    except Exception as e:
        log.error("Error notificando documento recibido a Odoo (user=%s): %s", user_id, e)


async def registrar_nota_interna(model: str, record_id: int, mensaje: str) -> bool:
    """Registra una nota interna (mail.mt_note) en el chatter de un registro."""
    if MODO_DEV:
        log.info("MODO_DEV activo — nota NO registrada en Odoo (simulada): %s#%s", model, record_id)
        return True
    try:
        async with _sesion() as (client, uid):
            await _execute_kw(
                client, uid, model, "message_post",
                [[record_id]],
                {"body": mensaje, "message_type": "comment", "subtype_xmlid": "mail.mt_note"},
            )
        log.info("Nota registrada en Odoo %s#%s", model, record_id)
        return True
    except _OdooNoDisponible:
        return False
    except Exception as e:
        log.error("Error registrando nota en Odoo (%s#%s): %s", model, record_id, e)
        return False


async def registrar_nota_orden(order_id: int, mensaje: str) -> bool:
    """Registra una nota interna (mail.mt_note) en el chatter de una sale.order."""
    return await registrar_nota_interna("sale.order", order_id, mensaje)


# ─── Preview de archivos CorelDRAW en tareas (Grupo Ideas) ────────────────────

CAMPO_ARCHIVO_TAREA = "x_studio_archivo"
CAMPO_FILENAME_TAREA = "x_studio_archivo_filename"
CAMPO_PREVIEW_TAREA = "x_studio_preview"


async def info_archivo_tarea(task_id: int) -> tuple[str, int | None]:
    """(nombre_archivo, tamaño_en_bytes) de x_studio_archivo SIN descargar el
    binario. El tamaño sale de ir.attachment; None si no se puede saber.
    Lanza si falla la lectura de la tarea."""
    async with _sesion() as (client, uid):
        tareas = await _execute_kw(
            client, uid, "project.task", "read",
            [[task_id]], {"fields": [CAMPO_FILENAME_TAREA]},
        )
        filename = (tareas[0].get(CAMPO_FILENAME_TAREA) or "") if tareas else ""
        tamanio = None
        try:
            adjuntos = await _execute_kw(
                client, uid, "ir.attachment", "search_read",
                [[["res_model", "=", "project.task"], ["res_id", "=", task_id],
                  ["res_field", "=", CAMPO_ARCHIVO_TAREA]]],
                {"fields": ["file_size"], "limit": 1},
            )
            tamanio = int(adjuntos[0]["file_size"]) if adjuntos else None
        except Exception as e:
            log.warning("No se pudo consultar el tamaño del archivo de la tarea %s: %s", task_id, e)
    return filename, tamanio


async def leer_archivo_tarea(task_id: int) -> tuple[str, str]:
    """Devuelve (archivo_base64, nombre_archivo) de una project.task.
    ("", "") si la tarea no tiene archivo. Lanza si falla el RPC."""
    async with _sesion() as (client, uid):
        tareas = await _execute_kw(
            client, uid, "project.task", "read",
            [[task_id]], {"fields": [CAMPO_ARCHIVO_TAREA, CAMPO_FILENAME_TAREA]},
            timeout=180,
        )
    if not tareas:
        return "", ""
    tarea = tareas[0]
    return tarea.get(CAMPO_ARCHIVO_TAREA) or "", tarea.get(CAMPO_FILENAME_TAREA) or ""


async def guardar_preview_tarea(task_id: int, png_b64: str) -> bool:
    """Escribe la miniatura PNG (base64) en x_studio_preview de la tarea."""
    if MODO_DEV:
        log.info("MODO_DEV activo — preview NO guardada en Odoo (simulada): project.task#%s (%d bytes b64)",
                 task_id, len(png_b64))
        return True
    try:
        async with _sesion() as (client, uid):
            await _execute_kw(
                client, uid, "project.task", "write",
                [[task_id], {CAMPO_PREVIEW_TAREA: png_b64}], timeout=60,
            )
        log.info("Preview CDR guardada en project.task#%s", task_id)
        return True
    except _OdooNoDisponible:
        return False
    except Exception as e:
        log.error("Error guardando preview en project.task#%s: %s", task_id, e)
        return False


# ─── Archivos grandes en Google Drive (Grupo Ideas) ───────────────────────────

CAMPO_ARCHIVO_GRANDE_TAREA = "x_studio_archivo_grande"


async def nombre_tarea(task_id: int) -> str | None:
    """display_name de la tarea, o None si no existe. Lanza si falla el RPC."""
    async with _sesion() as (client, uid):
        tareas = await _execute_kw(client, uid, "project.task", "read",
                                   [[task_id]], {"fields": ["display_name"]})
    return tareas[0]["display_name"] if tareas else None


async def guardar_archivo_grande_tarea(task_id: int, url: str, nombre: str, tamanio_mb: float,
                                       dias_retencion: int) -> bool:
    """Deja el link de Drive en la tarea y una nota en el chatter."""
    nota = (f"Archivo grande subido a Google Drive: {nombre} ({tamanio_mb:.0f} MB).\n{url}\n"
            f"Se borra automáticamente de Drive a los {dias_retencion} días.")
    if MODO_DEV:
        log.info("MODO_DEV activo — link de archivo grande NO guardado en project.task#%s: %s", task_id, url)
        return True
    try:
        async with _sesion() as (client, uid):
            await _execute_kw(client, uid, "project.task", "write",
                              [[task_id], {CAMPO_ARCHIVO_GRANDE_TAREA: url}])
    except Exception as e:
        log.error("Error guardando el link de archivo grande en project.task#%s: %s", task_id, e)
        return False
    await registrar_nota_interna("project.task", task_id, nota)
    return True


async def quitar_archivo_grande_tarea(task_id: int, url: str, nombre: str) -> bool:
    """Al borrar el archivo de Drive por vencido: saca el link de la tarea (solo
    si sigue siendo ese mismo archivo) y deja constancia en el chatter."""
    if MODO_DEV:
        return True
    try:
        async with _sesion() as (client, uid):
            tareas = await _execute_kw(client, uid, "project.task", "read",
                                       [[task_id]], {"fields": [CAMPO_ARCHIVO_GRANDE_TAREA]})
            if tareas and (tareas[0].get(CAMPO_ARCHIVO_GRANDE_TAREA) or "") == url:
                await _execute_kw(client, uid, "project.task", "write",
                                  [[task_id], {CAMPO_ARCHIVO_GRANDE_TAREA: False}])
    except Exception as e:
        log.error("Error quitando el link de archivo grande de project.task#%s: %s", task_id, e)
        return False
    await registrar_nota_interna("project.task", task_id,
                                 f"El archivo grande {nombre} se borró de Google Drive por antigüedad.")
    return True


async def buscar_tareas_sin_preview(limit: int = 50) -> list[int]:
    """Ids de tareas con archivo cargado y sin preview. Solo ids: el binario
    se lee después de a una tarea."""
    async with _sesion() as (client, uid):
        return await _execute_kw(
            client, uid, "project.task", "search",
            [[[CAMPO_ARCHIVO_TAREA, "!=", False], [CAMPO_PREVIEW_TAREA, "=", False]]],
            {"limit": limit, "order": "id desc"}, timeout=60,
        )


async def _leer_telefonos_partner(client, uid, partner_id: int) -> list[dict]:
    """Lee phone (y mobile si existe) de un res.partner. Odoo 19 eliminó el
    campo mobile — pedirlo tira "Invalid field 'mobile'", así que se reintenta
    solo con phone."""
    dominio = [[["id", "=", partner_id]]]
    try:
        return await _execute_kw(
            client, uid, "res.partner", "search_read",
            dominio, {"fields": ["phone", "mobile"], "limit": 1},
        )
    except Exception as e:
        if "mobile" not in str(e):
            raise
        return await _execute_kw(
            client, uid, "res.partner", "search_read",
            dominio, {"fields": ["phone"], "limit": 1},
        )


async def obtener_telefono_partner(partner_id: int) -> str:
    """Busca el teléfono (phone o mobile) de un res.partner por RPC directo a Odoo.

    Se usa como último fallback cuando el webhook no trae el teléfono y el
    partner tampoco está (o está desactualizado) en la sync local."""
    try:
        async with _sesion() as (client, uid):
            partners = await _leer_telefonos_partner(client, uid, partner_id)
        if not partners:
            return ""
        telefono = partners[0].get("phone") or partners[0].get("mobile") or ""
        return solo_digitos(telefono)
    except _OdooNoDisponible:
        return ""
    except Exception as e:
        log.error("Error buscando teléfono de partner %s en Odoo: %s", partner_id, e)
        return ""


async def actualizar_partner(odoo_id: int, email: str = "") -> bool:
    """Actualiza email de un res.partner en Odoo."""
    if MODO_DEV:
        log.info("MODO_DEV activo — partner Odoo %s NO actualizado (simulado)", odoo_id)
        return False

    if not odoo_id or not email:
        return False
    try:
        async with _sesion() as (client, uid):
            await _execute_kw(client, uid, "res.partner", "write",
                              [[odoo_id], {"email": email}])
            log.info("Partner Odoo %s — email actualizado", odoo_id)
            return True
    except _OdooNoDisponible:
        return False
    except Exception as e:
        log.error("Error actualizando partner Odoo %s: %s", odoo_id, e)
        return False


def _resolver_destino(destino: str) -> tuple[int | None, int | None]:
    """Retorna (company_id, responsable_id) según el destino (área/servicio) configurado."""
    raw = ODOO_DESTINOS.get(destino) or ODOO_DESTINOS.get("default")
    if not raw:
        return None, 1
    partes = raw.split(":")
    company_id    = int(partes[0]) if len(partes) > 0 and partes[0].isdigit() else None
    responsable   = int(partes[1]) if len(partes) > 1 and partes[1].isdigit() else 1
    return company_id, responsable


async def crear_lead(nombre_cliente: str, telefono: str, descripcion: str,
                     canal: str = "instagram", user_id: str = "",
                     historial: list | None = None,
                     archivos: list | None = None,
                     destino: str = "default",
                     email: str = "",
                     requiere_diseno: bool = False,
                     partner_id: int | None = None) -> int | None:
    if MODO_DEV:
        log.info("MODO_DEV activo — lead NO creado en Odoo (simulado): %s / %s", nombre_cliente, telefono)
        return None

    company_id, responsable_id = _resolver_destino(destino)

    import html as _html
    titulo = f"[{canal.upper()}][{destino.upper()}] {nombre_cliente or 'Cliente sin nombre'}"
    links = _extraer_links(historial or [])
    links_html = ""
    if links:
        items = "".join(f'<li><a href="{_html.escape(u)}">{_html.escape(u)}</a></li>' for u in links)
        links_html = f"<hr/><p><b>━━━ LINKS ENVIADOS POR EL CLIENTE ━━━</b></p><ul>{items}</ul>"
    cuerpo = (
        f"<p><b>Canal:</b> {canal} &nbsp;|&nbsp; <b>Área:</b> {destino}</p>"
        f"<p><b>Teléfono:</b> {_html.escape(telefono or 'No proporcionado')}</p>"
        f"<p>{_html.escape(descripcion)}</p>"
        + links_html
        + _transcripcion_html(historial or [])
    )

    try:
        async with _sesion() as (client, uid):
            vals: dict = {
                "name": titulo,
                "partner_name": nombre_cliente or "Sin nombre",
                "phone": telefono or "",
                "email_from": email or "",
                "description": cuerpo,
                "user_id": responsable_id,
            }
            if company_id:
                vals["company_id"] = company_id
            if partner_id:
                vals["partner_id"] = partner_id

            lead_id = await _execute_kw(client, uid, "crm.lead", "create", [vals])
            log.info("Lead creado en Odoo CRM: id=%s canal=%s destino=%s", lead_id, canal, destino)

            # Agregar etiqueta "Diseño" si el cliente pidió diseño
            if requiere_diseno:
                try:
                    tag_ids = await _execute_kw(
                        client, uid, "crm.tag", "search", [[["name", "=", "Diseño"]]]
                    )
                    tag_id = tag_ids[0] if tag_ids else await _execute_kw(
                        client, uid, "crm.tag", "create", [{"name": "Diseño"}]
                    )
                    await _execute_kw(client, uid, "crm.lead", "write",
                                      [[lead_id], {"tag_ids": [(4, tag_id)]}])
                    log.info("Etiqueta Diseño agregada al lead %s", lead_id)
                except Exception as e:
                    log.warning("No se pudo agregar etiqueta Diseño: %s", e)

            # Suscribir usuarios adicionales al lead
            if ODOO_NOTIFICAR_USUARIOS:
                try:
                    partner_ids = await _execute_kw(
                        client, uid, "res.users", "read",
                        [ODOO_NOTIFICAR_USUARIOS], {"fields": ["partner_id"]},
                    )
                    pids = [p["partner_id"][0] for p in partner_ids if p.get("partner_id")]
                    if pids:
                        await _execute_kw(client, uid, "crm.lead", "message_subscribe",
                                          [[lead_id]], {"partner_ids": pids})
                except Exception as e:
                    log.warning("No se pudieron suscribir usuarios adicionales: %s", e)

            for arch in (archivos or []):
                await _adjuntar_archivo(client, uid, lead_id, arch, canal)

            return lead_id

    except _OdooNoDisponible:
        log.warning("Odoo CRM no disponible — lead no creado")
        return None
    except Exception as e:
        log.error("Error creando lead en Odoo: %s", e)
        return None


async def avisar_derivacion(lead_id: int, titulo: str, detalle: str) -> bool:
    """Avisa en Odoo que el bot derivó una conversación: a cada usuario de
    ODOO_DERIVACION_USUARIOS le crea una actividad To-Do en el lead (vence hoy) y
    le manda una notificación a la bandeja de entrada con un mensaje en el lead.
    Nunca lanza: si falla, el lead ya está creado y solo se registra el error."""
    import datetime
    import html as _html
    import os
    from zoneinfo import ZoneInfo

    import config as cfg
    usuarios = cfg.ODOO_DERIVACION_USUARIOS
    if not usuarios or not lead_id:
        return False
    if MODO_DEV:
        log.info("MODO_DEV activo — aviso de derivación NO enviado (lead %s, usuarios %s)", lead_id, usuarios)
        return False

    zona = os.environ.get("ZONA_HORARIA", "America/Argentina/Buenos_Aires")
    hoy = datetime.datetime.now(ZoneInfo(zona)).date().isoformat()
    nota = "<br/>".join(_html.escape(linea) for linea in detalle.splitlines() if linea.strip())
    ok = True
    try:
        async with _sesion() as (client, uid):
            modelo = await _execute_kw(client, uid, "ir.model", "search",
                                       [[["model", "=", "crm.lead"]]], {"limit": 1})
            # Sin tipo explícito Odoo usa el primero de la lista ("Email"): pedir To-Do.
            todo = await _execute_kw(client, uid, "ir.model.data", "search_read",
                                     [[["module", "=", "mail"], ["name", "=", "mail_activity_data_todo"]]],
                                     {"fields": ["res_id"], "limit": 1})
            for usuario in usuarios:
                try:
                    vals = {
                        "res_model_id": modelo[0],
                        "res_id": lead_id,
                        "user_id": usuario,
                        "summary": titulo[:250],
                        "note": nota,
                        "date_deadline": hoy,
                    }
                    if todo:
                        vals["activity_type_id"] = todo[0]["res_id"]
                    await _execute_kw(client, uid, "mail.activity", "create", [vals])
                except Exception as e:
                    ok = False
                    log.warning("No se pudo crear la actividad de derivación (lead %s, usuario %s): %s",
                                lead_id, usuario, e)
            try:
                filas = await _execute_kw(client, uid, "res.users", "read",
                                          [usuarios], {"fields": ["partner_id"]})
                partners = [f["partner_id"][0] for f in filas if f.get("partner_id")]
                await _execute_kw(client, uid, "crm.lead", "message_post", [[lead_id]], {
                    "body": f"{titulo}\n{detalle}",
                    "partner_ids": partners,
                    "message_type": "comment",
                    "subtype_xmlid": "mail.mt_comment",
                })
            except Exception as e:
                ok = False
                log.warning("No se pudo notificar la derivación en el lead %s: %s", lead_id, e)
    except _OdooNoDisponible:
        log.warning("Odoo no disponible — aviso de derivación no enviado (lead %s)", lead_id)
        return False
    except Exception as e:
        log.error("Error avisando la derivación en Odoo (lead %s): %s", lead_id, e)
        return False
    if ok:
        log.info("Derivación avisada en Odoo — lead %s, usuarios %s", lead_id, usuarios)
    return ok


async def crear_tarea_personal(descripcion: str, solicitante: str = "") -> int | None:
    """Crea un project.task en el proyecto/usuario fijados por
    TELEGRAM_ODOO_PROJECT_ID/TELEGRAM_ODOO_USER_ID — usado por el comando
    /tarea del bot interno de Telegram (ver routers/webhooks_telegram.py).

    La tarea SIEMPRE queda asignada al usuario fijo de Odoo, sin importar
    quién la pidió por Telegram — el teléfono/correo de quien escribe solo
    autoriza el uso del bot (ver validar_usuario), no determina el
    responsable de la tarea. `solicitante`, si se pasa, sólo queda anotado
    en la descripción para trazabilidad."""
    if MODO_DEV:
        log.info("MODO_DEV activo — tarea NO creada en Odoo (simulada): %s", descripcion)
        return None
    if not TELEGRAM_ODOO_PROJECT_ID:
        log.warning("TELEGRAM_ODOO_PROJECT_ID no configurado — tarea no creada")
        return None
    try:
        async with _sesion() as (client, uid):
            vals: dict = {"name": descripcion, "project_id": int(TELEGRAM_ODOO_PROJECT_ID)}
            if TELEGRAM_ODOO_USER_ID:
                # project.task (Odoo 14+) usa user_ids (m2m) para los asignados.
                vals["user_ids"] = [(6, 0, [int(TELEGRAM_ODOO_USER_ID)])]
            if solicitante:
                vals["description"] = f"Pedido por {solicitante} vía Telegram."
            task_id = await _execute_kw(client, uid, "project.task", "create", [vals])
            log.info("Tarea personal creada en Odoo: id=%s desc=%s", task_id, descripcion[:60])
            return task_id
    except _OdooNoDisponible:
        return None
    except Exception as e:
        log.error("Error creando tarea personal en Odoo: %s", e)
        return None


async def validar_usuario(email: str, telefono: str) -> dict | None:
    """Valida que `email` sea el login de un res.users real en Odoo y que su
    teléfono/móvil coincida con `telefono` (últimos 10 dígitos) — se usa para
    autorizar el alta de un chat de Telegram al bot interno. Solo lee, no
    crea ni modifica nada en Odoo. None si no valida por cualquier motivo."""
    email = (email or "").strip().lower()
    if not email or not telefono:
        return None
    try:
        async with _sesion() as (client, uid):
            usuarios = await _execute_kw(
                client, uid, "res.users", "search_read",
                [[["login", "=ilike", email]]],
                {"fields": ["id", "name", "partner_id"], "limit": 1},
            )
            if not usuarios:
                return None
            partner_ref = usuarios[0].get("partner_id")
            partner_id = partner_ref[0] if isinstance(partner_ref, (list, tuple)) and partner_ref else None
            if not partner_id:
                return None
            partners = await _leer_telefonos_partner(client, uid, partner_id)
            if not partners:
                return None
            sufijo = sufijo_telefono(telefono)
            telefonos_partner = {
                sufijo_telefono(partners[0].get("phone") or ""),
                sufijo_telefono(partners[0].get("mobile") or ""),
            }
            if not sufijo or sufijo not in telefonos_partner:
                return None
            return {"odoo_user_id": usuarios[0]["id"], "nombre": usuarios[0].get("name") or email}
    except _OdooNoDisponible:
        return None
    except Exception as e:
        log.error("Error validando usuario de Telegram (%s): %s", email, e)
        return None


# ─── CATÁLOGO (productos con precio que ve el bot) ────────────────────────────

_CODIGO_EN_NOMBRE = re.compile(r"^\s*\[[^\]]*\]\s*")


async def _ids_categorias(client, uid, modelo: str, nombres: list[str]) -> list[int]:
    """Ids de las categorías (web: product.public.category, internas: product.category)
    cuyo nombre o ruta completa ("Padre / Hija") coincide, sin distinguir mayúsculas."""
    if not nombres:
        return []
    cats = await _execute_kw(client, uid, modelo, "search_read",
                             [[]], {"fields": ["id", "name", "display_name"]})
    buscados = {n.strip().lower() for n in nombres}
    return [c["id"] for c in cats
            if (c.get("name") or "").lower() in buscados or (c.get("display_name") or "").lower() in buscados]


def _iva_de_impuestos(taxes: list[dict], iva_defecto: float) -> float:
    """% de IVA a sumar al precio de lista. Un producto compartido entre empresas
    trae el IVA de cada una (ej. Taller e Oficina): se toma el de una sola empresa,
    no la suma de todas."""
    if not taxes:
        return iva_defecto
    if any(t.get("price_include") for t in taxes):
        return 0.0  # el precio de lista ya incluye el impuesto
    por_empresa: dict = {}
    for t in taxes:
        if t.get("amount_type") == "percent":
            empresa = (t.get("company_id") or [0])[0] if isinstance(t.get("company_id"), list) else t.get("company_id")
            por_empresa[empresa] = por_empresa.get(empresa, 0.0) + float(t["amount"])
    return max(por_empresa.values()) if por_empresa else iva_defecto


async def leer_catalogo(cfg: dict) -> list[dict] | None:
    """Productos vendibles con precio según la configuración "catalogo_odoo" del
    knowledge. Devuelve [{id, nombre, codigo, precio (sin IVA), iva (%), categoria}]
    o None si Odoo no responde.

    Filtros: "categorias_web"/"excluir_categorias_web" (categorías de la tienda web)
    y "categorias"/"excluir_categorias" (categorías internas de producto de Odoo,
    incluyen sus subcategorías)."""
    iva_defecto = float(cfg.get("iva_por_defecto", 21) or 0)
    precio_minimo = float(cfg.get("precio_minimo", 100) or 0)
    try:
        async with _sesion() as (client, uid):
            dominio: list = [["sale_ok", "=", True]]
            if cfg.get("solo_publicados", True):
                dominio.append(["is_published", "=", True])
            for clave, modelo, campo in (("categorias_web", "product.public.category", "public_categ_ids"),
                                         ("categorias", "product.category", "categ_id")):
                if cfg.get(clave):
                    incluir = await _ids_categorias(client, uid, modelo, cfg[clave])
                    if not incluir:
                        log.warning("Catálogo: ninguna categoría coincide con %s=%s", clave, cfg[clave])
                        return []
                    dominio.append([campo, "child_of", incluir])
                excluir = await _ids_categorias(client, uid, modelo, cfg.get(f"excluir_{clave}") or [])
                if excluir:
                    dominio.append("!")
                    dominio.append([campo, "child_of", excluir])

            filas = await _execute_kw(client, uid, "product.product", "search_read", [dominio], {
                "fields": ["id", "display_name", "default_code", "lst_price", "taxes_id",
                           "public_categ_ids", "categ_id"],
                "limit": 2000,
            })
            impuestos = {t["id"]: t for t in await _execute_kw(
                client, uid, "account.tax", "search_read", [[["type_tax_use", "=", "sale"]]],
                {"fields": ["id", "amount", "amount_type", "price_include", "company_id"]},
            )}
            cats = {c["id"]: c["name"] for c in await _execute_kw(
                client, uid, "product.public.category", "search_read", [[]], {"fields": ["id", "name"]},
            )}
    except _OdooNoDisponible:
        log.warning("Odoo no disponible — catálogo no actualizado")
        return None
    except Exception as e:
        log.error("Error leyendo el catálogo de Odoo: %s", e)
        return None

    productos = []
    for f in filas:
        precio = float(f.get("lst_price") or 0)
        if precio < precio_minimo:
            continue
        taxes = [impuestos[t] for t in f.get("taxes_id") or [] if t in impuestos]
        categorias = [cats[c] for c in f.get("public_categ_ids") or [] if c in cats]
        categ_interna = f.get("categ_id")[1] if isinstance(f.get("categ_id"), list) else ""
        productos.append({
            "id": f["id"],
            "nombre": _CODIGO_EN_NOMBRE.sub("", f.get("display_name") or "").strip(),
            "codigo": f.get("default_code") or "",
            "precio": precio,
            "iva": _iva_de_impuestos(taxes, iva_defecto),
            "categoria": categorias[0] if categorias else (categ_interna or "Otros"),
        })
    return productos

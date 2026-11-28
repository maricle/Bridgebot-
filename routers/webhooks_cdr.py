"""Vista previa de archivos CorelDRAW y PDF en tareas de Odoo — exclusivo Grupo Ideas.

Una automatización de Odoo (project.task, "Al actualizar" x_studio_archivo)
llama a /odoo/webhook/cdr-preview. El bot lee el archivo por RPC, extrae la
miniatura embebida en el .cdr (o renderiza la 1ª página del PDF) y la guarda como PNG en x_studio_preview.

Igual que los demás webhooks de Odoo: siempre responde 200 (Odoo reintenta si
no) y los errores quedan como nota interna en el chatter de la tarea."""

import asyncio
import base64
import binascii
import logging

from fastapi import APIRouter, BackgroundTasks, Request

import cdr_preview
import odoo_crm
from auth import verificar_api_key

log = logging.getLogger(__name__)
router = APIRouter()

MODELO = "project.task"
NOTA_SIN_MINIATURA = "No se pudo generar la vista previa del archivo .cdr (el archivo no incluye miniatura)."
NOTA_ERROR = "No se pudo generar la vista previa del archivo .cdr (el archivo está dañado o no se pudo leer)."
NOTA_ERROR_PDF = ("No se pudo generar la vista previa del archivo PDF "
                  "(el archivo está dañado, protegido con contraseña o no tiene páginas).")

# Estados extra del procesamiento (además de los de cdr_preview)
SIN_ARCHIVO = "sin_archivo"
ERROR_ODOO = "error_odoo"


def _resolver_task_id(payload: dict) -> int | None:
    valor = payload.get("_id") or payload.get("id")
    try:
        return int(valor) if valor is not None and not isinstance(valor, bool) else None
    except (TypeError, ValueError):
        return None


async def procesar_tarea(task_id: int) -> str:
    """Genera y guarda la preview de una tarea. Devuelve el estado final.
    Nunca lanza: un archivo corrupto o un error de Odoo no puede tirar el servicio."""
    try:
        filename, tamanio = await odoo_crm.info_archivo_tarea(task_id)
        if filename and not filename.lower().endswith(cdr_preview.EXTENSIONES_SOPORTADAS):
            log.info("CDR preview: tarea %s — %r no es .cdr ni .pdf, se ignora", task_id, filename)
            return cdr_preview.NO_CDR
        if tamanio and tamanio > cdr_preview.MAX_BYTES_ARCHIVO:
            log.warning("CDR preview: tarea %s — archivo de %s bytes supera el límite, se ignora", task_id, tamanio)
            return cdr_preview.MUY_GRANDE

        archivo_b64, filename = await odoo_crm.leer_archivo_tarea(task_id)
        if not archivo_b64:
            log.info("CDR preview: tarea %s sin archivo", task_id)
            return SIN_ARCHIVO
        try:
            data = base64.b64decode(archivo_b64)
        except (binascii.Error, ValueError) as e:
            log.error("CDR preview: tarea %s — base64 inválido: %s", task_id, e)
            return ERROR_ODOO
        del archivo_b64

        # Pillow/zipfile son CPU-bound: fuera del event loop del bot
        resultado = await asyncio.to_thread(cdr_preview.generar_preview, data, filename)
        del data
    except Exception as e:
        log.error("CDR preview: error leyendo la tarea %s de Odoo: %s", task_id, e)
        return ERROR_ODOO

    log.info("CDR preview: tarea %s (%s) → %s %s", task_id, filename, resultado.estado, resultado.detalle)

    if resultado.estado == cdr_preview.OK:
        png_b64 = base64.b64encode(resultado.png).decode("ascii")
        return cdr_preview.OK if await odoo_crm.guardar_preview_tarea(task_id, png_b64) else ERROR_ODOO
    if resultado.formato == "pdf" and resultado.estado in (cdr_preview.SIN_MINIATURA, cdr_preview.ERROR):
        await odoo_crm.registrar_nota_interna(MODELO, task_id, NOTA_ERROR_PDF)
    elif resultado.estado == cdr_preview.SIN_MINIATURA:
        await odoo_crm.registrar_nota_interna(MODELO, task_id, NOTA_SIN_MINIATURA)
    elif resultado.estado == cdr_preview.ERROR:
        await odoo_crm.registrar_nota_interna(MODELO, task_id, NOTA_ERROR)
    return resultado.estado


@router.post("/odoo/webhook/cdr-preview")
async def webhook_cdr_preview(request: Request, background_tasks: BackgroundTasks):
    """Responde 200 de inmediato y genera la preview en background."""
    await verificar_api_key(request)
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    log.info("Odoo webhook cdr-preview payload: %s", payload)

    task_id = _resolver_task_id(payload if isinstance(payload, dict) else {})
    if not task_id:
        log.warning("Odoo webhook cdr-preview sin id de tarea")
        return {"ok": False, "detalle": "Sin id de tarea"}
    if payload.get("_model") and payload["_model"] != MODELO:
        log.warning("Odoo webhook cdr-preview con modelo inesperado: %s", payload["_model"])
        return {"ok": False, "detalle": f"Modelo no soportado: {payload['_model']}"}

    background_tasks.add_task(procesar_tarea, task_id)
    return {"ok": True, "tarea": task_id, "encolado": True}


@router.get("/odoo/cdr-preview/backfill")
async def backfill_cdr_preview(request: Request, limit: int = 50):
    """Procesa en secuencia las tareas con archivo cargado y sin preview."""
    await verificar_api_key(request)
    limit = max(1, min(limit, 500))
    try:
        ids = await odoo_crm.buscar_tareas_sin_preview(limit)
    except Exception as e:
        log.error("CDR backfill: error buscando tareas: %s", e)
        return {"ok": False, "detalle": f"Error buscando tareas en Odoo: {e}"}

    resumen = {"procesadas": 0, "ok": 0, "sin_miniatura": 0, "no_cdr": 0, "errores": 0, "detalle": {}}
    for task_id in ids:
        estado = await procesar_tarea(task_id)
        resumen["procesadas"] += 1
        resumen["detalle"][task_id] = estado
        if estado == cdr_preview.OK:
            resumen["ok"] += 1
        elif estado == cdr_preview.SIN_MINIATURA:
            resumen["sin_miniatura"] += 1
        elif estado in (cdr_preview.NO_CDR, SIN_ARCHIVO):
            resumen["no_cdr"] += 1
        else:
            resumen["errores"] += 1
    return resumen

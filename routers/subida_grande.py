"""Subida de archivos grandes de tareas a Google Drive — exclusivo Grupo Ideas.

Odoo no acepta archivos de cientos de MB en x_studio_archivo. Un botón de la
tarea ("Subir archivo grande") abre /subida-grande/<id_tarea>?key=...; esa
página sube el archivo directo del navegador a Google Drive y al terminar el bot
deja el link en x_studio_archivo_grande, una nota en el chatter y la miniatura
en x_studio_preview (leyendo solo la parte del archivo que la contiene).
Los archivos se borran de Drive a los SUBIDA_DIAS_RETENCION días."""

import asyncio
import hmac
import logging
import os
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

import cdr_preview
import gdrive
import odoo_crm
from auth import verificar_api_key

log = logging.getLogger(__name__)
router = APIRouter()

SUBIDA_KEY = os.environ.get("SUBIDA_KEY", "")
URL_PUBLICA = os.environ.get("URL_PUBLICA", "").rstrip("/")
MAX_BYTES_SUBIDA = int(os.environ.get("SUBIDA_MAX_MB", "5120") or 5120) * 1024 * 1024
_PAGINA = Path(__file__).resolve().parent.parent / "static" / "subida_grande.html"


def _verificar_subida_key(request: Request):
    """Key propia de la página de subida (va en la URL del botón de Odoo, así
    que la ven los usuarios de Odoo): solo permite subir archivos a tareas."""
    if not SUBIDA_KEY:
        raise HTTPException(status_code=503, detail="La subida de archivos grandes no está configurada (falta SUBIDA_KEY)")
    key = request.headers.get("X-Subida-Key", "") or request.query_params.get("key", "")
    if not hmac.compare_digest(key, SUBIDA_KEY):
        raise HTTPException(status_code=401, detail="Link de subida inválido")


def _url_base(request: Request) -> str:
    if URL_PUBLICA:
        return URL_PUBLICA
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return f"{proto}://{request.headers.get('host', request.url.netloc)}"


def _url_drive(file_id: str) -> str:
    return f"https://drive.google.com/file/d/{file_id}/view"


def _megas(bytes_: int) -> float:
    return bytes_ / (1024 * 1024)


# ─── Página y API de subida ───────────────────────────────────────────────────

@router.get("/subida-grande/{task_id}", response_class=HTMLResponse)
async def pagina_subida(task_id: int, request: Request):
    _verificar_subida_key(request)
    return HTMLResponse(_PAGINA.read_text(encoding="utf-8"))


@router.get("/subida-grande/{task_id}/info")
async def info_subida(task_id: int, request: Request):
    _verificar_subida_key(request)
    try:
        nombre = await odoo_crm.nombre_tarea(task_id)
    except Exception as e:
        log.error("Subida grande: no se pudo leer la tarea %s: %s", task_id, e)
        raise HTTPException(status_code=502, detail="No se pudo leer la tarea en Odoo")
    if nombre is None:
        raise HTTPException(status_code=404, detail="La tarea no existe")
    drive = await gdrive.estado()
    return {"tarea": nombre, "drive_conectado": drive["conectado"],
            "max_mb": int(_megas(MAX_BYTES_SUBIDA)), "dias_retencion": gdrive.DIAS_RETENCION}


@router.post("/subida-grande/{task_id}/sesion")
async def abrir_sesion_subida(task_id: int, request: Request):
    _verificar_subida_key(request)
    body = await request.json()
    nombre = str(body.get("nombre", "")).strip()[:250]
    tamanio = int(body.get("tamanio") or 0)
    if not nombre or tamanio <= 0:
        raise HTTPException(status_code=400, detail="Falta el archivo")
    if tamanio > MAX_BYTES_SUBIDA:
        raise HTTPException(status_code=400, detail=f"El archivo supera el máximo de {int(_megas(MAX_BYTES_SUBIDA))} MB")
    origen = request.headers.get("origin") or _url_base(request)
    try:
        url = await gdrive.crear_sesion_subida(nombre, str(body.get("mime", "")), tamanio, task_id, origen)
    except gdrive.DriveNoConfigurado as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        log.error("Subida grande: error abriendo la sesión de la tarea %s: %s", task_id, e)
        raise HTTPException(status_code=502, detail="Google Drive no respondió, probá de nuevo")
    log.info("Subida grande: tarea %s — %s (%.0f MB) iniciada", task_id, nombre, _megas(tamanio))
    return {"upload_url": url}


@router.post("/subida-grande/{task_id}/completar")
async def completar_subida(task_id: int, request: Request, background_tasks: BackgroundTasks):
    _verificar_subida_key(request)
    body = await request.json()
    file_id = str(body.get("file_id", "")).strip()
    if not file_id:
        raise HTTPException(status_code=400, detail="Falta file_id")
    try:
        archivo = await gdrive.obtener_archivo(file_id)
        # Solo se aceptan archivos que esta misma tarea subió a la carpeta del bot
        if (archivo.get("appProperties") or {}).get("task_id") != str(task_id) \
                or await gdrive.carpeta_id() not in (archivo.get("parents") or []):
            raise HTTPException(status_code=400, detail="El archivo no corresponde a esta tarea")
        await gdrive.compartir_con_link(file_id)
    except HTTPException:
        raise
    except Exception as e:
        log.error("Subida grande: error completando %s de la tarea %s: %s", file_id, task_id, e)
        raise HTTPException(status_code=502, detail="Google Drive no respondió, probá de nuevo")

    url = _url_drive(file_id)  # mismo formato que usa limpiar_vencidos para reconocerlo
    tamanio = int(archivo.get("size") or 0)
    if not await odoo_crm.guardar_archivo_grande_tarea(task_id, url, archivo["name"], _megas(tamanio),
                                                       gdrive.DIAS_RETENCION):
        raise HTTPException(status_code=502, detail="El archivo se subió pero no se pudo guardar el link en Odoo")
    log.info("Subida grande: tarea %s — %s guardado (%s)", task_id, archivo["name"], file_id)
    if archivo["name"].lower().endswith(cdr_preview.EXTENSIONES_SOPORTADAS):
        background_tasks.add_task(generar_miniatura, task_id, file_id, archivo["name"], tamanio)
    return {"ok": True, "url": url}


async def generar_miniatura(task_id: int, file_id: str, nombre: str, tamanio: int) -> str:
    """Miniatura del archivo de Drive leyendo solo los rangos necesarios. Nunca lanza."""
    from routers.webhooks_cdr import NOTA_ERROR, NOTA_ERROR_PDF, NOTA_SIN_MINIATURA
    try:
        token = await gdrive.access_token()

        def _trabajo():
            with gdrive.ArchivoRemoto(file_id, tamanio, token) as remoto:
                resultado = cdr_preview.generar_preview_archivo(remoto, tamanio, nombre)
                return resultado, remoto.bytes_bajados

        resultado, bajados = await asyncio.to_thread(_trabajo)
    except Exception as e:
        log.error("Subida grande: error generando la miniatura de la tarea %s: %s", task_id, e)
        return cdr_preview.ERROR
    log.info("Subida grande: miniatura tarea %s (%s) → %s, %.1f MB leídos de %.0f MB",
             task_id, nombre, resultado.estado, _megas(bajados), _megas(tamanio))
    if resultado.estado == cdr_preview.OK:
        import base64
        await odoo_crm.guardar_preview_tarea(task_id, base64.b64encode(resultado.png).decode("ascii"))
    elif resultado.formato == "pdf" and resultado.estado in (cdr_preview.SIN_MINIATURA, cdr_preview.ERROR):
        await odoo_crm.registrar_nota_interna("project.task", task_id, NOTA_ERROR_PDF)
    elif resultado.estado == cdr_preview.SIN_MINIATURA:
        await odoo_crm.registrar_nota_interna("project.task", task_id, NOTA_SIN_MINIATURA)
    elif resultado.estado == cdr_preview.ERROR:
        await odoo_crm.registrar_nota_interna("project.task", task_id, NOTA_ERROR)
    return resultado.estado


# ─── Limpieza de archivos vencidos ────────────────────────────────────────────

async def limpiar_vencidos() -> int:
    """Borra de Drive los archivos de más de DIAS_RETENCION días y saca el link
    de la tarea. Devuelve cuántos borró."""
    try:
        vencidos = await gdrive.archivos_vencidos()
    except gdrive.DriveNoConfigurado:
        return 0
    borrados = 0
    for f in vencidos:
        try:
            await gdrive.borrar_archivo(f["id"])
            borrados += 1
        except Exception as e:
            log.error("Subida grande: no se pudo borrar %s de Drive: %s", f["id"], e)
            continue
        task_id = (f.get("appProperties") or {}).get("task_id", "")
        if task_id.isdigit():
            url = _url_drive(f["id"])
            await odoo_crm.quitar_archivo_grande_tarea(int(task_id), url, f.get("name", ""))
    if borrados:
        log.info("Subida grande: %d archivo(s) vencido(s) borrados de Drive", borrados)
    return borrados


# ─── Conexión de la cuenta de Google (una vez) ────────────────────────────────

@router.get("/gdrive/autorizar")
async def gdrive_autorizar(request: Request):
    await verificar_api_key(request)
    if not gdrive.configurado():
        raise HTTPException(status_code=503, detail="Faltan GDRIVE_CLIENT_ID y GDRIVE_CLIENT_SECRET")
    return RedirectResponse(gdrive.url_autorizacion(f"{_url_base(request)}/gdrive/callback"))


@router.get("/gdrive/callback", response_class=HTMLResponse)
async def gdrive_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if error or not code:
        return HTMLResponse(f"<h3>No se conectó Google Drive: {error or 'sin código'}</h3>", status_code=400)
    if not gdrive.state_valido(state):
        return HTMLResponse("<h3>El link de autorización venció. Volvé a empezar.</h3>", status_code=400)
    try:
        email = await gdrive.completar_autorizacion(code, f"{_url_base(request)}/gdrive/callback")
        await gdrive.carpeta_id()
    except Exception as e:
        log.error("Google Drive: error en el callback de OAuth: %s", e)
        return HTMLResponse("<h3>No se pudo conectar Google Drive. Revisá los logs.</h3>", status_code=502)
    return HTMLResponse(f"<h3>Google Drive conectado con {email}. Ya podés cerrar esta ventana.</h3>")


@router.get("/gdrive/estado")
async def gdrive_estado(request: Request):
    await verificar_api_key(request)
    return await gdrive.estado()

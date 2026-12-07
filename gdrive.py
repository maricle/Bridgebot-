"""Google Drive para archivos grandes de tareas (los que Odoo no deja subir).

El navegador sube el archivo DIRECTO a Drive (subida reanudable), sin pasar por
el bot ni por Odoo: el bot solo abre la sesión de subida y, al terminar, deja el
link en la tarea. La cuenta de Google se conecta una vez desde
/gdrive/autorizar (OAuth, permiso `drive.file`: el bot solo ve los archivos que
él mismo creó). El refresh token y la carpeta quedan en la tabla configuracion."""

import hashlib
import hmac
import logging
import os
import time
from datetime import datetime, timedelta, timezone

import httpx

from config import BRIDGE_API_KEY

log = logging.getLogger(__name__)

CLIENT_ID = os.environ.get("GDRIVE_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("GDRIVE_CLIENT_SECRET", "")
NOMBRE_CARPETA = os.environ.get("GDRIVE_NOMBRE_CARPETA", "BridgeBot - Archivos grandes")
DIAS_RETENCION = int(os.environ.get("SUBIDA_DIAS_RETENCION", "90") or 90)

SCOPE = "https://www.googleapis.com/auth/drive.file"
_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_API = "https://www.googleapis.com/drive/v3"
_UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"

CLAVE_REFRESH = "gdrive:refresh_token"
CLAVE_CARPETA = "gdrive:carpeta_id"
CLAVE_CUENTA = "gdrive:cuenta"

_token: dict = {"valor": "", "vence": 0.0}


class DriveNoConfigurado(Exception):
    """Falta GDRIVE_CLIENT_ID/SECRET o todavía no se conectó la cuenta de Google."""


def configurado() -> bool:
    return bool(CLIENT_ID and CLIENT_SECRET)


# ─── OAuth ────────────────────────────────────────────────────────────────────

def _firmar(texto: str) -> str:
    return hmac.new((BRIDGE_API_KEY or "dev").encode(), texto.encode(), hashlib.sha256).hexdigest()[:32]


def url_autorizacion(redirect_uri: str) -> str:
    ts = str(int(time.time()))
    params = httpx.QueryParams({
        "client_id": CLIENT_ID, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": SCOPE + " https://www.googleapis.com/auth/userinfo.email",
        "access_type": "offline", "prompt": "consent", "state": f"{ts}.{_firmar(ts)}",
    })
    return f"{_AUTH_URL}?{params}"


def state_valido(state: str, max_edad: int = 1800) -> bool:
    ts, _, firma = (state or "").partition(".")
    if not ts.isdigit() or not hmac.compare_digest(firma, _firmar(ts)):
        return False
    return time.time() - int(ts) <= max_edad


async def completar_autorizacion(code: str, redirect_uri: str) -> str:
    """Canjea el code por tokens, guarda el refresh token y devuelve el email de la cuenta."""
    from db import guardar_config
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(_TOKEN_URL, data={
            "code": code, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
            "redirect_uri": redirect_uri, "grant_type": "authorization_code",
        })
        r.raise_for_status()
        tokens = r.json()
        if not tokens.get("refresh_token"):
            raise RuntimeError("Google no devolvió refresh token")
        info = await client.get("https://www.googleapis.com/oauth2/v3/userinfo",
                                headers={"Authorization": f"Bearer {tokens['access_token']}"})
        email = info.json().get("email", "") if info.status_code == 200 else ""
    await guardar_config(CLAVE_REFRESH, tokens["refresh_token"])
    await guardar_config(CLAVE_CUENTA, email)
    await guardar_config(CLAVE_CARPETA, "")  # la cuenta pudo cambiar: se vuelve a crear la carpeta
    _token.update(valor=tokens["access_token"], vence=time.time() + int(tokens.get("expires_in", 3600)) - 60)
    log.info("Google Drive conectado con la cuenta %s", email)
    return email


async def access_token() -> str:
    if _token["valor"] and time.time() < _token["vence"]:
        return _token["valor"]
    from db import obtener_config
    refresh = await obtener_config(CLAVE_REFRESH) if configurado() else None
    if not refresh:
        raise DriveNoConfigurado("Google Drive no está conectado")
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(_TOKEN_URL, data={
            "refresh_token": refresh, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
            "grant_type": "refresh_token",
        })
    if r.status_code != 200:
        log.error("Google Drive: no se pudo renovar el token: %s %s", r.status_code, r.text[:300])
        raise DriveNoConfigurado("La conexión con Google Drive venció: volver a conectar la cuenta")
    datos = r.json()
    _token.update(valor=datos["access_token"], vence=time.time() + int(datos.get("expires_in", 3600)) - 60)
    return _token["valor"]


async def _headers() -> dict:
    return {"Authorization": f"Bearer {await access_token()}"}


async def estado() -> dict:
    from db import obtener_config
    if not configurado():
        return {"configurado": False, "conectado": False}
    cuenta = await obtener_config(CLAVE_CUENTA) or ""
    try:
        await access_token()
        conectado = True
    except DriveNoConfigurado:
        conectado = False
    return {"configurado": True, "conectado": conectado, "cuenta": cuenta, "dias_retencion": DIAS_RETENCION}


# ─── Carpeta y archivos ───────────────────────────────────────────────────────

async def carpeta_id() -> str:
    """Id de la carpeta de archivos grandes; la crea la primera vez."""
    from db import guardar_config, obtener_config
    guardada = await obtener_config(CLAVE_CARPETA)
    if guardada:
        return guardada
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(f"{_API}/files", headers=await _headers(), params={"fields": "id"},
                              json={"name": NOMBRE_CARPETA, "mimeType": "application/vnd.google-apps.folder"})
        r.raise_for_status()
    nuevo = r.json()["id"]
    await guardar_config(CLAVE_CARPETA, nuevo)
    log.info("Google Drive: carpeta '%s' creada (%s)", NOMBRE_CARPETA, nuevo)
    return nuevo


async def crear_sesion_subida(nombre: str, mime: str, tamanio: int, task_id: int, origen: str) -> str:
    """Abre una subida reanudable y devuelve la URL a la que el navegador manda
    los bytes. `origen` (scheme://host de la página) hace que Google responda
    con CORS para ese origen."""
    metadata = {
        "name": nombre, "parents": [await carpeta_id()],
        "appProperties": {"task_id": str(task_id), "bridgebot": "archivo_grande"},
    }
    headers = {**await _headers(), "X-Upload-Content-Type": mime or "application/octet-stream",
               "X-Upload-Content-Length": str(tamanio), "Origin": origen}
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(_UPLOAD, params={"uploadType": "resumable", "fields": "id,name,size"},
                              headers=headers, json=metadata)
    if r.status_code != 200 or "location" not in r.headers:
        log.error("Google Drive: no se pudo abrir la subida: %s %s", r.status_code, r.text[:300])
        raise RuntimeError("Google Drive no aceptó la subida")
    return r.headers["location"]


async def obtener_archivo(file_id: str) -> dict:
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(f"{_API}/files/{file_id}", headers=await _headers(),
                             params={"fields": "id,name,size,mimeType,parents,appProperties,webViewLink,createdTime"})
    r.raise_for_status()
    return r.json()


async def compartir_con_link(file_id: str):
    """Cualquiera con el link puede ver/descargar (el link solo queda en la tarea de Odoo)."""
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(f"{_API}/files/{file_id}/permissions", headers=await _headers(),
                              json={"role": "reader", "type": "anyone"})
    r.raise_for_status()


async def borrar_archivo(file_id: str):
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.delete(f"{_API}/files/{file_id}", headers=await _headers())
    if r.status_code not in (204, 404):
        r.raise_for_status()


async def archivos_vencidos(dias: int = DIAS_RETENCION) -> list[dict]:
    """Archivos de la carpeta creados hace más de `dias` días."""
    limite = (datetime.now(timezone.utc) - timedelta(days=dias)).strftime("%Y-%m-%dT%H:%M:%S")
    q = f"'{await carpeta_id()}' in parents and createdTime < '{limite}' and trashed = false"
    vencidos, page = [], None
    async with httpx.AsyncClient(timeout=30) as client:
        while True:
            params = {"q": q, "fields": "nextPageToken,files(id,name,appProperties,createdTime)", "pageSize": 200}
            if page:
                params["pageToken"] = page
            r = await client.get(f"{_API}/files", headers=await _headers(), params=params)
            r.raise_for_status()
            datos = r.json()
            vencidos += datos.get("files", [])
            page = datos.get("nextPageToken")
            if not page:
                return vencidos


# ─── Lectura parcial (para la miniatura sin bajar el archivo entero) ─────────

class ArchivoRemoto:
    """Archivo de Drive como objeto de archivo de solo lectura con seek: cada
    lectura baja solo ese rango (HTTP Range), en bloques cacheados. Así zipfile
    y pdfium leen la miniatura de un .cdr/.pdf de 1 GB bajando unos pocos MB.
    Sincrónico: usar dentro de asyncio.to_thread."""

    BLOQUE = 1024 * 1024
    MAX_BLOQUES = 64  # tope de memoria: 64 MB de caché

    def __init__(self, file_id: str, tamanio: int, token: str, transport=None):
        self._url = f"{_API}/files/{file_id}?alt=media"
        self._tamanio = tamanio
        self._pos = 0
        self._cache: dict[int, bytes] = {}
        self._client = httpx.Client(timeout=60, headers={"Authorization": f"Bearer {token}"},
                                    follow_redirects=True, transport=transport)
        self.bytes_bajados = 0

    def _bloque(self, n: int) -> bytes:
        if n not in self._cache:
            inicio = n * self.BLOQUE
            fin = min(inicio + self.BLOQUE, self._tamanio) - 1
            r = self._client.get(self._url, headers={"Range": f"bytes={inicio}-{fin}"})
            r.raise_for_status()
            if len(self._cache) >= self.MAX_BLOQUES:
                self._cache.pop(next(iter(self._cache)))
            self._cache[n] = r.content
            self.bytes_bajados += len(r.content)
        return self._cache[n]

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            n = self._tamanio - self._pos
        n = min(n, self._tamanio - self._pos)
        partes = []
        while n > 0:
            bloque, desfase = divmod(self._pos, self.BLOQUE)
            dato = self._bloque(bloque)[desfase:desfase + n]
            if not dato:
                break
            partes.append(dato)
            self._pos += len(dato)
            n -= len(dato)
        return b"".join(partes)

    def readinto(self, buffer) -> int:
        dato = self.read(len(buffer))
        buffer[:len(dato)] = dato
        return len(dato)

    def seek(self, offset: int, whence: int = 0) -> int:
        base = {0: 0, 1: self._pos, 2: self._tamanio}[whence]
        self._pos = max(0, base + offset)
        return self._pos

    def tell(self) -> int:
        return self._pos

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def close(self):
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

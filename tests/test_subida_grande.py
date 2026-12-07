"""Tests de la subida de archivos grandes a Google Drive (gdrive.py + routers/subida_grande.py)."""

import io
import os
import struct
import zipfile
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image

import cdr_preview
import gdrive
from routers import subida_grande


# ─── Archivo remoto simulado (Drive con HTTP Range) ───────────────────────────

def _transport(data: bytes, pedidos: list):
    def responder(request: httpx.Request) -> httpx.Response:
        inicio, fin = request.headers["Range"].removeprefix("bytes=").split("-")
        pedidos.append((int(inicio), int(fin)))
        return httpx.Response(206, content=data[int(inicio):int(fin) + 1])
    return httpx.MockTransport(responder)


def _remoto(data: bytes, pedidos: list | None = None) -> gdrive.ArchivoRemoto:
    return gdrive.ArchivoRemoto("ID", len(data), "token", transport=_transport(data, [] if pedidos is None else pedidos))


def _bmp(color=(10, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (60, 30), color).save(buf, format="BMP")
    return buf.getvalue()


def _cdr_zip_grande(relleno_mb: int) -> bytes:
    """CDR X4+ con mucho contenido sin comprimir y la miniatura al final."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("content/riffData.cdr", os.urandom(relleno_mb * 1024 * 1024))
        zf.writestr("metadata/thumbnails/thumbnail.bmp", _bmp())
    return buf.getvalue()


def test_archivo_remoto_lee_rangos_y_seek():
    data = bytes(range(256)) * 20000  # ~5 MB
    with _remoto(data) as f:
        assert f.read(10) == data[:10]
        f.seek(-5, 2)
        assert f.read() == data[-5:]
        f.seek(gdrive.ArchivoRemoto.BLOQUE - 3)
        assert f.read(6) == data[gdrive.ArchivoRemoto.BLOQUE - 3:gdrive.ArchivoRemoto.BLOQUE + 3]
        assert f.tell() == gdrive.ArchivoRemoto.BLOQUE + 3


def test_miniatura_de_cdr_grande_sin_bajar_todo():
    data = _cdr_zip_grande(40)
    pedidos = []
    with _remoto(data, pedidos) as f:
        r = cdr_preview.generar_preview_archivo(f, len(data), "cartel.cdr")
        bajados = f.bytes_bajados
    assert r.estado == cdr_preview.OK
    img = Image.open(io.BytesIO(r.png))
    assert img.size == (60, 30)
    assert bajados < 5 * 1024 * 1024, f"bajó {bajados} bytes de {len(data)}"


def test_miniatura_de_pdf_por_partes():
    buf = io.BytesIO()
    Image.new("RGB", (400, 200), (255, 0, 0)).save(buf, format="PDF")
    data = buf.getvalue()
    with _remoto(data) as f:
        r = cdr_preview.generar_preview_archivo(f, len(data), "afiche.pdf")
    assert r.estado == cdr_preview.OK and r.formato == "pdf"
    img = Image.open(io.BytesIO(r.png))
    assert max(img.size) == cdr_preview.MAX_LADO_PREVIEW
    assert img.convert("RGB").getpixel((50, 50))[0] > 200


def test_miniatura_de_cdr_riff_por_partes():
    dib = _bmp()[14:]
    disp = b"DISP" + struct.pack("<I", len(dib)) + dib
    cuerpo = b"CDR9" + disp + b"x" * 3_000_000
    data = b"RIFF" + struct.pack("<I", len(cuerpo)) + cuerpo
    with _remoto(data) as f:
        r = cdr_preview.generar_preview_archivo(f, len(data), "viejo.cdr")
    assert r.estado == cdr_preview.OK


def test_archivo_no_soportado_y_sin_miniatura():
    with _remoto(b"hola mundo" * 100) as f:
        assert cdr_preview.generar_preview_archivo(f, 1000, "foto.psd").estado == cdr_preview.NO_CDR
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("content/riffData.cdr", b"x")
    data = buf.getvalue()
    with _remoto(data) as f:
        assert cdr_preview.generar_preview_archivo(f, len(data), "a.cdr").estado == cdr_preview.SIN_MINIATURA


# ─── OAuth state ──────────────────────────────────────────────────────────────

def test_state_firmado():
    url = gdrive.url_autorizacion("https://bot/gdrive/callback")
    state = httpx.URL(url).params["state"]
    assert gdrive.state_valido(state)
    assert not gdrive.state_valido(state + "x")
    assert not gdrive.state_valido("123.abc")


# ─── Endpoints ────────────────────────────────────────────────────────────────

class FakeRequest:
    def __init__(self, payload=None, key="clave-subida", headers=None):
        self._payload = payload or {}
        self.headers = {"X-Subida-Key": key, "origin": "https://bot", **(headers or {})}
        self.query_params = {}

    async def json(self):
        return self._payload


class FakeBackground:
    def __init__(self):
        self.tareas = []

    def add_task(self, fn, *args):
        self.tareas.append((fn, args))


@pytest.fixture
def con_key(monkeypatch):
    monkeypatch.setattr(subida_grande, "SUBIDA_KEY", "clave-subida")


async def test_sin_subida_key_configurada_responde_503(monkeypatch):
    monkeypatch.setattr(subida_grande, "SUBIDA_KEY", "")
    with pytest.raises(HTTPException) as e:
        await subida_grande.info_subida(5, FakeRequest())
    assert e.value.status_code == 503


async def test_key_incorrecta_responde_401(con_key):
    with pytest.raises(HTTPException) as e:
        await subida_grande.info_subida(5, FakeRequest(key="otra"))
    assert e.value.status_code == 401


async def test_sesion_rechaza_archivo_demasiado_grande(con_key, monkeypatch):
    monkeypatch.setattr(subida_grande, "MAX_BYTES_SUBIDA", 1000)
    with pytest.raises(HTTPException) as e:
        await subida_grande.abrir_sesion_subida(5, FakeRequest({"nombre": "a.cdr", "tamanio": 5000}))
    assert e.value.status_code == 400


async def test_sesion_devuelve_url_de_google(con_key):
    with patch("gdrive.crear_sesion_subida", new=AsyncMock(return_value="https://upload/abc")) as crear:
        r = await subida_grande.abrir_sesion_subida(
            5, FakeRequest({"nombre": "cartel.cdr", "tamanio": 300_000_000, "mime": ""}))
    assert r == {"upload_url": "https://upload/abc"}
    crear.assert_awaited_once_with("cartel.cdr", "", 300_000_000, 5, "https://bot")


def _archivo_drive(task_id="5", nombre="cartel.cdr"):
    return {"id": "F1", "name": nombre, "size": str(300 * 1024 * 1024), "parents": ["CARPETA"],
            "appProperties": {"task_id": task_id}}


async def test_completar_guarda_link_y_encola_miniatura(con_key):
    bg = FakeBackground()
    with patch("gdrive.obtener_archivo", new=AsyncMock(return_value=_archivo_drive())), \
         patch("gdrive.carpeta_id", new=AsyncMock(return_value="CARPETA")), \
         patch("gdrive.compartir_con_link", new=AsyncMock()) as compartir, \
         patch("odoo_crm.guardar_archivo_grande_tarea", new=AsyncMock(return_value=True)) as guardar:
        r = await subida_grande.completar_subida(5, FakeRequest({"file_id": "F1"}), bg)
    assert r["ok"] and r["url"] == "https://drive.google.com/file/d/F1/view"
    compartir.assert_awaited_once_with("F1")
    assert guardar.await_args.args[:3] == (5, "https://drive.google.com/file/d/F1/view", "cartel.cdr")
    assert bg.tareas == [(subida_grande.generar_miniatura, (5, "F1", "cartel.cdr", 300 * 1024 * 1024))]


async def test_completar_no_encola_miniatura_si_no_es_cdr_ni_pdf(con_key):
    bg = FakeBackground()
    with patch("gdrive.obtener_archivo", new=AsyncMock(return_value=_archivo_drive(nombre="foto.tif"))), \
         patch("gdrive.carpeta_id", new=AsyncMock(return_value="CARPETA")), \
         patch("gdrive.compartir_con_link", new=AsyncMock()), \
         patch("odoo_crm.guardar_archivo_grande_tarea", new=AsyncMock(return_value=True)):
        await subida_grande.completar_subida(5, FakeRequest({"file_id": "F1"}), bg)
    assert bg.tareas == []


async def test_completar_rechaza_archivo_de_otra_tarea(con_key):
    with patch("gdrive.obtener_archivo", new=AsyncMock(return_value=_archivo_drive(task_id="99"))), \
         patch("gdrive.carpeta_id", new=AsyncMock(return_value="CARPETA")), \
         patch("gdrive.compartir_con_link", new=AsyncMock()) as compartir, \
         patch("odoo_crm.guardar_archivo_grande_tarea", new=AsyncMock()) as guardar:
        with pytest.raises(HTTPException) as e:
            await subida_grande.completar_subida(5, FakeRequest({"file_id": "F1"}), FakeBackground())
    assert e.value.status_code == 400
    compartir.assert_not_awaited()
    guardar.assert_not_awaited()


async def test_limpiar_vencidos_borra_y_saca_link_de_la_tarea():
    vencidos = [{"id": "F1", "name": "viejo.cdr", "appProperties": {"task_id": "7"}},
                {"id": "F2", "name": "suelto.pdf", "appProperties": {}}]
    with patch("gdrive.archivos_vencidos", new=AsyncMock(return_value=vencidos)), \
         patch("gdrive.borrar_archivo", new=AsyncMock()) as borrar, \
         patch("odoo_crm.quitar_archivo_grande_tarea", new=AsyncMock(return_value=True)) as quitar:
        assert await subida_grande.limpiar_vencidos() == 2
    assert borrar.await_count == 2
    quitar.assert_awaited_once_with(7, "https://drive.google.com/file/d/F1/view", "viejo.cdr")


async def test_limpiar_vencidos_sin_drive_conectado_no_hace_nada():
    with patch("gdrive.archivos_vencidos", new=AsyncMock(side_effect=gdrive.DriveNoConfigurado("x"))):
        assert await subida_grande.limpiar_vencidos() == 0

"""Tests de cdr_preview.py (funciones puras) y del webhook /odoo/webhook/cdr-preview."""

import base64
import io
import struct
import zipfile
from unittest.mock import AsyncMock, patch

from PIL import Image

import cdr_preview
from routers import webhooks_cdr


# ─── Fixtures sintéticos ──────────────────────────────────────────────────────

def _bmp(ancho=40, alto=20, color=(200, 30, 30), modo="RGB") -> bytes:
    buf = io.BytesIO()
    Image.new(modo, (ancho, alto), color).save(buf, format="BMP")
    return buf.getvalue()


def _zip(entradas: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for nombre, contenido in entradas.items():
            zf.writestr(nombre, contenido)
    return buf.getvalue()


def _chunk(cid: bytes, cuerpo: bytes) -> bytes:
    return cid + struct.pack("<I", len(cuerpo)) + cuerpo + (b"\x00" if len(cuerpo) & 1 else b"")


def _riff_cdr(disp: bytes | None, anidado: bool = False, version: bytes = b"CDR9") -> bytes:
    cuerpo = version + _chunk(b"vrsn", b"\x84\x03")
    if disp is not None:
        disp_chunk = _chunk(b"DISP", disp)
        cuerpo += _chunk(b"LIST", b"doc " + _chunk(b"mcfg", b"x" * 7) + disp_chunk) if anidado else disp_chunk
    cuerpo += _chunk(b"LIST", b"page" + _chunk(b"flgs", b"\x00" * 4))
    return b"RIFF" + struct.pack("<I", len(cuerpo)) + cuerpo


def _abrir_png(png: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(png))
    img.load()
    assert img.format == "PNG"
    return img


# ─── cdr_preview: ZIP (X4+) ───────────────────────────────────────────────────

def test_zip_con_thumbnail_bmp_genera_png():
    data = _zip({"content/riffData.cdr": b"x" * 100, "metadata/thumbnails/thumbnail.bmp": _bmp()})
    r = cdr_preview.generar_preview(data, "logo.cdr")
    assert r.estado == cdr_preview.OK
    img = _abrir_png(r.png)
    assert img.size == (40, 20)
    assert img.getpixel((5, 5))[:3] == (200, 30, 30)


def test_zip_busca_thumbnail_case_insensitive_y_fallback():
    png = io.BytesIO()
    Image.new("RGB", (10, 10), (0, 0, 255)).save(png, format="PNG")
    data = _zip({"content/root.dat": b"x", "Previews/Thumbnail.PNG": png.getvalue()})
    assert cdr_preview.generar_preview(data, "a.CDR").estado == cdr_preview.OK

    data = _zip({"content/root.dat": b"x", "otra/carpeta/page1_thumbnail.jpg": _jpg()})
    assert cdr_preview.generar_preview(data, "a.cdr").estado == cdr_preview.OK


def _jpg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (0, 255, 0)).save(buf, format="JPEG")
    return buf.getvalue()


def test_zip_prioriza_metadata_thumbnail():
    otro = io.BytesIO()
    Image.new("RGB", (5, 5), (0, 0, 0)).save(otro, format="PNG")
    data = _zip({
        "zzz/thumbnail.png": otro.getvalue(),
        "metadata/thumbnails/thumbnail.bmp": _bmp(color=(1, 2, 3)),
    })
    img = _abrir_png(cdr_preview.generar_preview(data, "x.cdr").png)
    assert img.getpixel((0, 0))[:3] == (1, 2, 3)


def test_zip_sin_miniatura():
    data = _zip({"content/riffData.cdr": b"x" * 100, "META-INF/manifest.xml": b"<m/>"})
    assert cdr_preview.generar_preview(data, "logo.cdr").estado == cdr_preview.SIN_MINIATURA


def test_miniatura_grande_se_achica_a_512():
    data = _zip({"metadata/thumbnails/thumbnail.bmp": _bmp(1200, 600)})
    img = _abrir_png(cdr_preview.generar_preview(data, "x.cdr").png)
    assert img.size == (512, 256)


def test_zip_sin_filename_exige_estructura_cdr():
    docx_like = _zip({"word/document.xml": b"<w/>", "docProps/thumbnail.png": b"x"})
    assert cdr_preview.generar_preview(docx_like).estado == cdr_preview.NO_CDR
    cdr = _zip({"metadata/thumbnails/thumbnail.bmp": _bmp()})
    assert cdr_preview.generar_preview(cdr).estado == cdr_preview.OK


# ─── cdr_preview: RIFF (CDR viejo) ────────────────────────────────────────────

def test_riff_con_disp_genera_png():
    dib = _bmp(color=(10, 200, 10))[14:]  # DIB = BMP sin BITMAPFILEHEADER
    r = cdr_preview.generar_preview(_riff_cdr(dib), "viejo.cdr")
    assert r.estado == cdr_preview.OK
    img = _abrir_png(r.png)
    assert img.size == (40, 20)
    assert img.getpixel((3, 3))[:3] == (10, 200, 10)


def test_riff_disp_con_4_bytes_previos_y_dentro_de_list():
    dib = _bmp(color=(9, 9, 250))[14:]
    r = cdr_preview.generar_preview(_riff_cdr(b"\x01\x00\x00\x00" + dib, anidado=True, version=b"CDRB"))
    assert r.estado == cdr_preview.OK
    assert _abrir_png(r.png).getpixel((0, 0))[:3] == (9, 9, 250)


def test_riff_disp_con_paleta_8_bits():
    img = Image.new("P", (16, 16), 3)
    img.putpalette([0, 0, 0] * 3 + [255, 128, 0] + [0, 0, 0] * 252)
    buf = io.BytesIO()
    img.save(buf, format="BMP")
    r = cdr_preview.generar_preview(_riff_cdr(buf.getvalue()[14:]), "p.cdr")
    assert r.estado == cdr_preview.OK
    assert _abrir_png(r.png).getpixel((0, 0))[:3] == (255, 128, 0)


def test_riff_sin_disp():
    assert cdr_preview.generar_preview(_riff_cdr(None), "v.cdr").estado == cdr_preview.SIN_MINIATURA


def test_riff_disp_corrupto_es_error_y_no_lanza():
    dib = bytearray(_bmp()[14:])
    dib = bytes(dib[:20])  # header truncado
    r = cdr_preview.generar_preview(_riff_cdr(b"\x00" * 8 + dib), "v.cdr")
    assert r.estado in (cdr_preview.SIN_MINIATURA, cdr_preview.ERROR)

    roto = _riff_cdr(_bmp()[14:54] + b"\x00" * 3)  # header válido, sin pixeles
    assert cdr_preview.generar_preview(roto, "v.cdr").estado == cdr_preview.ERROR


# ─── cdr_preview: no-CDR y límites ────────────────────────────────────────────

def _pdf(ancho=600, alto=300, color=(0, 120, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (ancho, alto), color).save(buf, format="PDF")
    return buf.getvalue()


def test_pdf_renderiza_primera_pagina():
    r = cdr_preview.generar_preview(_pdf(), "plano.pdf")
    assert r.estado == cdr_preview.OK and r.formato == "pdf"
    img = _abrir_png(r.png)
    assert max(img.size) == 512
    assert img.size[0] > img.size[1]  # respeta la proporción apaisada
    r_, g, b = img.getpixel((img.size[0] // 2, img.size[1] // 2))[:3]
    assert b > 200 and r_ < 40


def test_pdf_sin_filename_y_extension_mayuscula():
    assert cdr_preview.generar_preview(_pdf()).estado == cdr_preview.OK
    assert cdr_preview.generar_preview(_pdf(), "PLANO.PDF").estado == cdr_preview.OK


def test_pdf_corrupto_es_error_y_no_lanza():
    r = cdr_preview.generar_preview(b"%PDF-1.7\nbasura sin xref", "plano.pdf")
    assert r.estado == cdr_preview.ERROR and r.formato == "pdf"


def test_no_soportado():
    assert cdr_preview.generar_preview(_jpg(), "foto.jpg").estado == cdr_preview.NO_CDR
    assert cdr_preview.generar_preview(_jpg(), "foto.pdf").estado == cdr_preview.NO_CDR
    assert cdr_preview.generar_preview(_pdf(), "renombrado.cdr").estado == cdr_preview.NO_CDR
    # Un .cdr válido con otro nombre se ignora (se filtra por extensión)
    cdr = _zip({"metadata/thumbnails/thumbnail.bmp": _bmp()})
    assert cdr_preview.generar_preview(cdr, "logo.zip").estado == cdr_preview.NO_CDR


def test_archivo_demasiado_grande(monkeypatch):
    monkeypatch.setattr(cdr_preview, "MAX_BYTES_ARCHIVO", 100)
    assert cdr_preview.generar_preview(b"x" * 101, "a.cdr").estado == cdr_preview.MUY_GRANDE


# ─── Webhook / procesamiento ──────────────────────────────────────────────────

class FakeRequest:
    def __init__(self, payload):
        self._payload = payload
        self.headers = {}
        self.query_params = {}

    async def json(self):
        return self._payload


class FakeBackground:
    def __init__(self):
        self.tareas = []

    def add_task(self, fn, *args):
        self.tareas.append((fn, args))


async def test_webhook_encola_y_responde_200():
    bg = FakeBackground()
    r = await webhooks_cdr.webhook_cdr_preview(FakeRequest({"_id": 42, "_model": "project.task"}), bg)
    assert r["ok"] is True
    assert bg.tareas == [(webhooks_cdr.procesar_tarea, (42,))]

    bg = FakeBackground()
    r = await webhooks_cdr.webhook_cdr_preview(FakeRequest({"id": "7", "name": "Tarea"}), bg)
    assert r["ok"] is True and bg.tareas[0][1] == (7,)


async def test_webhook_sin_id_no_encola():
    bg = FakeBackground()
    r = await webhooks_cdr.webhook_cdr_preview(FakeRequest({"name": "x"}), bg)
    assert r["ok"] is False and bg.tareas == []


def _mocks(filename="logo.cdr", tamanio=1000, archivo=b""):
    return (
        patch("odoo_crm.info_archivo_tarea", new=AsyncMock(return_value=(filename, tamanio))),
        patch("odoo_crm.leer_archivo_tarea",
              new=AsyncMock(return_value=(base64.b64encode(archivo).decode() if archivo else "", filename))),
        patch("odoo_crm.guardar_preview_tarea", new=AsyncMock(return_value=True)),
        patch("odoo_crm.registrar_nota_interna", new=AsyncMock(return_value=True)),
    )


async def test_procesar_tarea_ok_guarda_png():
    archivo = _zip({"metadata/thumbnails/thumbnail.bmp": _bmp()})
    m_info, m_leer, m_guardar, m_nota = _mocks(archivo=archivo)
    with m_info, m_leer, m_guardar as guardar, m_nota as nota:
        assert await webhooks_cdr.procesar_tarea(5) == cdr_preview.OK
    task_id, png_b64 = guardar.call_args.args
    assert task_id == 5
    _abrir_png(base64.b64decode(png_b64))
    assert not nota.called


async def test_procesar_tarea_sin_miniatura_deja_nota():
    m_info, m_leer, m_guardar, m_nota = _mocks(archivo=_zip({"content/x": b"x"}))
    with m_info, m_leer, m_guardar as guardar, m_nota as nota:
        assert await webhooks_cdr.procesar_tarea(5) == cdr_preview.SIN_MINIATURA
    assert not guardar.called
    assert nota.call_args.args == ("project.task", 5, webhooks_cdr.NOTA_SIN_MINIATURA)


async def test_procesar_tarea_pdf_guarda_png():
    m_info, m_leer, m_guardar, m_nota = _mocks(filename="plano.pdf", archivo=_pdf())
    with m_info, m_leer, m_guardar as guardar, m_nota as nota:
        assert await webhooks_cdr.procesar_tarea(8) == cdr_preview.OK
    _abrir_png(base64.b64decode(guardar.call_args.args[1]))
    assert not nota.called


async def test_procesar_tarea_pdf_corrupto_deja_nota_pdf():
    m_info, m_leer, m_guardar, m_nota = _mocks(filename="plano.pdf", archivo=b"%PDF-1.4\nroto")
    with m_info, m_leer, m_guardar as guardar, m_nota as nota:
        assert await webhooks_cdr.procesar_tarea(8) == cdr_preview.ERROR
    assert not guardar.called
    assert nota.call_args.args == ("project.task", 8, webhooks_cdr.NOTA_ERROR_PDF)


async def test_procesar_tarea_no_soportado_no_descarga_ni_deja_nota():
    m_info, m_leer, m_guardar, m_nota = _mocks(filename="foto.jpg")
    with m_info, m_leer as leer, m_guardar as guardar, m_nota as nota:
        assert await webhooks_cdr.procesar_tarea(5) == cdr_preview.NO_CDR
    assert not leer.called and not guardar.called and not nota.called


async def test_procesar_tarea_muy_grande_no_descarga():
    m_info, m_leer, m_guardar, m_nota = _mocks(tamanio=200 * 1024 * 1024)
    with m_info, m_leer as leer, m_guardar, m_nota as nota:
        assert await webhooks_cdr.procesar_tarea(5) == cdr_preview.MUY_GRANDE
    assert not leer.called and not nota.called


async def test_procesar_tarea_error_odoo_no_lanza():
    with patch("odoo_crm.info_archivo_tarea", new=AsyncMock(side_effect=Exception("timeout"))):
        assert await webhooks_cdr.procesar_tarea(5) == webhooks_cdr.ERROR_ODOO


async def test_backfill_resume_estados():
    estados = {1: cdr_preview.OK, 2: cdr_preview.SIN_MINIATURA, 3: webhooks_cdr.ERROR_ODOO, 4: cdr_preview.NO_CDR}
    with patch("odoo_crm.buscar_tareas_sin_preview", new=AsyncMock(return_value=[1, 2, 3, 4])), \
         patch.object(webhooks_cdr, "procesar_tarea", new=AsyncMock(side_effect=lambda t: estados[t])):
        r = await webhooks_cdr.backfill_cdr_preview(FakeRequest({}), limit=10)
    assert (r["procesadas"], r["ok"], r["sin_miniatura"], r["errores"], r["no_cdr"]) == (4, 1, 1, 1, 1)

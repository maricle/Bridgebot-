"""Miniaturas PNG de archivos CorelDRAW (.cdr) y PDF — exclusivo Grupo Ideas.

Funciones puras (sin I/O de red): reciben los bytes del archivo y devuelven
el PNG listo para guardar en Odoo. El webhook que las usa está en
routers/webhooks_cdr.py.

Formatos soportados:
  - CDR X4 o posterior: es un ZIP; la miniatura viene como entrada
    (metadata/thumbnails/thumbnail.bmp, previews/thumbnail.png, ...).
  - CDR viejo (hasta X3): contenedor RIFF con form type "CDRx"; la miniatura
    es el chunk DISP, un DIB (bitmap sin BITMAPFILEHEADER).
  - PDF: se renderiza la primera página con pdfium.
"""

import io
import logging
import struct
import threading
import zipfile
from dataclasses import dataclass

log = logging.getLogger(__name__)

MAX_BYTES_ARCHIVO = 80 * 1024 * 1024   # archivos más grandes se ignoran
MAX_BYTES_MINIATURA = 20 * 1024 * 1024  # tope a la entrada del ZIP (anti zip-bomb)
MAX_LADO_PREVIEW = 512

OK = "ok"
NO_CDR = "no_cdr"
SIN_MINIATURA = "sin_miniatura"
ERROR = "error"
MUY_GRANDE = "muy_grande"

_ZIP_MAGIC = b"PK\x03\x04"
_PDF_MAGIC = b"%PDF-"
EXTENSIONES_SOPORTADAS = (".cdr", ".pdf")
# pdfium no es thread-safe y el render corre en asyncio.to_thread
_PDFIUM_LOCK = threading.Lock()
_RUTAS_MINIATURA_ZIP = ("metadata/thumbnails/thumbnail.bmp", "previews/thumbnail.png")
_EXT_IMAGEN = (".bmp", ".png", ".jpg", ".jpeg")
_TAMANIOS_DIB_HEADER = (12, 40, 52, 56, 108, 124)


@dataclass
class ResultadoPreview:
    estado: str
    png: bytes | None = None
    formato: str = ""
    detalle: str = ""


# ─── Detección ────────────────────────────────────────────────────────────────

def _es_riff_cdr(data: bytes) -> bool:
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:11].upper() == b"CDR"


def _parece_cdr_zip(zf: zipfile.ZipFile) -> bool:
    """Sin nombre de archivo, un ZIP podría ser un .docx/.xlsx: se exige la
    estructura típica de CorelDRAW X4+ (carpetas content/ o metadata/)."""
    return any(n.lower().startswith(("content/", "metadata/")) for n in zf.namelist())


def _es_pdf(data: bytes) -> bool:
    # La especificación PDF tolera bytes antes del header: se busca en el primer KB
    return _PDF_MAGIC in data[:1024]


def detectar_formato(data: bytes, filename: str = "") -> str | None:
    """Devuelve "zip"/"riff" (CDR), "pdf", o None si no es un formato soportado.

    Si hay nombre de archivo, la extensión tiene que coincidir con el contenido."""
    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if filename and f".{ext}" not in EXTENSIONES_SOPORTADAS:
        return None
    if ext != "cdr" and _es_pdf(data):
        return "pdf"
    if ext == "pdf":
        return None
    if _es_riff_cdr(data):
        return "riff"
    if data[:4] == _ZIP_MAGIC:
        if filename:
            return "zip"
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                return "zip" if _parece_cdr_zip(zf) else None
        except zipfile.BadZipFile:
            return None
    return None


# ─── Extracción de la miniatura ───────────────────────────────────────────────

def _elegir_entrada_zip(nombres: list[str]) -> str | None:
    por_nombre = {n.lower(): n for n in nombres}
    for ruta in _RUTAS_MINIATURA_ZIP:
        if ruta in por_nombre:
            return por_nombre[ruta]
    for n in nombres:
        bajo = n.lower()
        if "thumbnail" in bajo and bajo.endswith(_EXT_IMAGEN):
            return n
    return None


def miniatura_desde_zip(data: bytes) -> bytes | None:
    """Lee SOLO la entrada de la miniatura (nunca extrae el ZIP completo)."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        nombre = _elegir_entrada_zip(zf.namelist())
        if not nombre:
            return None
        info = zf.getinfo(nombre)
        if info.file_size > MAX_BYTES_MINIATURA:
            log.warning("Miniatura CDR demasiado grande (%s bytes) — se ignora", info.file_size)
            return None
        return zf.read(info)


def _buscar_chunk_riff(data: bytes, inicio: int, fin: int, objetivo: bytes, profundidad: int = 0) -> bytes | None:
    """Recorre chunks RIFF entre [inicio, fin), entrando en LIST anidados."""
    if profundidad > 16:
        return None
    pos = inicio
    while pos + 8 <= fin:
        cid = data[pos:pos + 4]
        tam = struct.unpack_from("<I", data, pos + 4)[0]
        cuerpo = pos + 8
        cuerpo_fin = min(cuerpo + tam, fin)
        if cid == objetivo:
            return data[cuerpo:cuerpo_fin]
        if cid == b"LIST" and tam >= 4:
            encontrado = _buscar_chunk_riff(data, cuerpo + 4, cuerpo_fin, objetivo, profundidad + 1)
            if encontrado is not None:
                return encontrado
        pos = cuerpo + tam + (tam & 1)  # los chunks RIFF se alinean a 2 bytes
    return None


def _dib_a_bmp(dib: bytes) -> bytes | None:
    """Antepone el BITMAPFILEHEADER (14 bytes) a un DIB para que Pillow lo abra.

    Algunas variantes de DISP traen 4 bytes extra antes del BITMAPINFOHEADER:
    se prueba offset 0 y 4 y se usa el primero con un tamaño de header válido."""
    for desfase in (0, 4):
        if len(dib) < desfase + 16:
            continue
        bi_size = struct.unpack_from("<I", dib, desfase)[0]
        if bi_size not in _TAMANIOS_DIB_HEADER:
            continue
        cuerpo = dib[desfase:]
        if bi_size == 12:  # BITMAPCOREHEADER
            bit_count = struct.unpack_from("<H", cuerpo, 10)[0]
            colores = (1 << bit_count) if bit_count <= 8 else 0
            paleta = colores * 3
        else:
            bit_count = struct.unpack_from("<H", cuerpo, 14)[0]
            compresion = struct.unpack_from("<I", cuerpo, 16)[0]
            clr_used = struct.unpack_from("<I", cuerpo, 32)[0] if len(cuerpo) >= 36 else 0
            colores = clr_used or ((1 << bit_count) if bit_count <= 8 else 0)
            paleta = colores * 4
            if bi_size == 40 and compresion in (3, 6):  # BI_BITFIELDS / BI_ALPHABITFIELDS
                paleta += 12 if compresion == 3 else 16
        offset = 14 + bi_size + paleta
        header = b"BM" + struct.pack("<IHHI", 14 + len(cuerpo), 0, 0, offset)
        return header + cuerpo
    return None


def miniatura_desde_riff(data: bytes) -> bytes | None:
    disp = _buscar_chunk_riff(data, 12, len(data), b"DISP")
    if not disp:
        return None
    return _dib_a_bmp(disp)


def miniatura_desde_pdf(data: bytes, max_lado: int = MAX_LADO_PREVIEW):
    """Renderiza la primera página del PDF a una imagen PIL de hasta max_lado px."""
    import pypdfium2 as pdfium

    with _PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(data)
        try:
            if len(pdf) == 0:
                return None
            pagina = pdf[0]
            try:
                ancho, alto = pagina.get_size()
                escala = max_lado / max(ancho, alto, 1)
                return pagina.render(scale=escala, fill_color=(255, 255, 255, 255)).to_pil()
            finally:
                pagina.close()
        finally:
            pdf.close()


# ─── Conversión a PNG ─────────────────────────────────────────────────────────

def a_png(imagen, max_lado: int = MAX_LADO_PREVIEW) -> bytes:
    """imagen: bytes de un BMP/PNG/JPG o una imagen PIL ya abierta."""
    from PIL import Image

    abierta = imagen if isinstance(imagen, Image.Image) else Image.open(io.BytesIO(imagen))
    with abierta as img:
        img.load()
        con_alfa = img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info
        img = img.convert("RGBA" if con_alfa else "RGB")
        if max(img.size) > max_lado:
            img.thumbnail((max_lado, max_lado), Image.LANCZOS)
        salida = io.BytesIO()
        img.save(salida, format="PNG", optimize=True)
        return salida.getvalue()


MAX_BYTES_RIFF_STREAM = 16 * 1024 * 1024  # en CDR viejos (RIFF) el DISP está al principio


def generar_preview_archivo(archivo, tamanio: int, filename: str = "") -> ResultadoPreview:
    """Como generar_preview, pero sobre un objeto de archivo con seek (ej.
    gdrive.ArchivoRemoto): lee solo las partes necesarias, sin límite de tamaño
    total. Nunca lanza."""
    formato = None
    try:
        archivo.seek(0)
        formato = detectar_formato(archivo.read(1024), filename)
        if not formato:
            return ResultadoPreview(NO_CDR)
        if formato == "zip":
            archivo.seek(0)
            with zipfile.ZipFile(archivo) as zf:
                nombre = _elegir_entrada_zip(zf.namelist())
                info = zf.getinfo(nombre) if nombre else None
                if info and info.file_size > MAX_BYTES_MINIATURA:
                    info = None
                miniatura = zf.read(info) if info else None
        elif formato == "riff":
            archivo.seek(0)
            miniatura = miniatura_desde_riff(archivo.read(min(tamanio, MAX_BYTES_RIFF_STREAM)))
        else:
            import pypdfium2 as pdfium
            archivo.seek(0)
            with _PDFIUM_LOCK:
                pdf = pdfium.PdfDocument(archivo)
                try:
                    if len(pdf) == 0:
                        miniatura = None
                    else:
                        pagina = pdf[0]
                        try:
                            ancho, alto = pagina.get_size()
                            miniatura = pagina.render(scale=MAX_LADO_PREVIEW / max(ancho, alto, 1),
                                                      fill_color=(255, 255, 255, 255)).to_pil()
                        finally:
                            pagina.close()
                finally:
                    pdf.close()
        if miniatura is None:
            return ResultadoPreview(SIN_MINIATURA, formato=formato)
        return ResultadoPreview(OK, png=a_png(miniatura), formato=formato)
    except Exception as e:
        log.warning("Error generando preview por partes (%s, %s): %s", formato, filename, e)
        return ResultadoPreview(ERROR, detalle=str(e), formato=formato or "")


def generar_preview(data: bytes, filename: str = "") -> ResultadoPreview:
    """Punto de entrada: bytes del archivo → ResultadoPreview. Nunca lanza."""
    if len(data) > MAX_BYTES_ARCHIVO:
        return ResultadoPreview(MUY_GRANDE, detalle=f"{len(data)} bytes")
    formato = detectar_formato(data, filename)
    if not formato:
        return ResultadoPreview(NO_CDR)
    try:
        extractor = {"zip": miniatura_desde_zip, "riff": miniatura_desde_riff, "pdf": miniatura_desde_pdf}[formato]
        miniatura = extractor(data)
        if miniatura is None:
            return ResultadoPreview(SIN_MINIATURA, formato=formato)
        return ResultadoPreview(OK, png=a_png(miniatura), formato=formato)
    except Exception as e:
        log.warning("Error generando preview (%s, %s): %s", formato, filename, e)
        return ResultadoPreview(ERROR, detalle=str(e), formato=formato)

"""Importación de productos y stock desde CSV / Excel (.xlsx o .xls).

Columnas (encabezado en la primera fila; mayúsculas y tildes no importan):
  nombre (obligatoria) · categoria · precio · stock · stock_minimo · descripcion

- Cada fila se busca por nombre en el catálogo: si existe se actualiza, si no
  se crea. Una celda vacía no pisa el dato que ya había.
- Stock: modo "fijar" deja el stock en el número del archivo (recuento); modo
  "sumar" lo suma (ingreso de mercadería). Cada cambio queda en el historial
  de movimientos. Un producto con stock en el archivo pasa a controlar stock.
- analizar() no toca la base: devuelve qué haría con cada fila (vista previa).
"""

import csv
import io
import logging
import re

from catalogo import _clave
from db import (actualizar_producto, ajustar_stock, crear_producto,
                listar_productos)

log = logging.getLogger(__name__)

MAX_BYTES = 5 * 1024 * 1024

# Encabezados aceptados (ya normalizados con _clave) → campo
_SINONIMOS = {
    "nombre": "nombre", "producto": "nombre", "articulo": "nombre", "descripcion corta": "nombre",
    "categoria": "categoria", "rubro": "categoria", "familia": "categoria",
    "precio": "precio", "precio venta": "precio", "precio de venta": "precio", "pvp": "precio",
    "stock": "stock", "cantidad": "stock", "existencia": "stock", "unidades": "stock",
    "stock minimo": "stock_minimo", "stock_minimo": "stock_minimo", "minimo": "stock_minimo",
    "descripcion": "descripcion", "detalle": "descripcion",
}

PLANTILLA_CSV = (
    "nombre;categoria;precio;stock;stock_minimo;descripcion\n"
    "Helado 1 kg;Helado por peso;12000;;;hasta 4 sabores\n"
    "Palito bombón;Palitos;1500;40;10;\n"
    "Torta helada;Tortas;18000;5;2;para 10 personas\n"
)


class ErrorImportacion(ValueError):
    pass


def numero(valor) -> float | None:
    """'$12.000' → 12000 · '1.234,50' → 1234.5 · '1500' → 1500 · '' → None."""
    if valor is None:
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    original = str(valor).strip()
    if original in ("", "-", "–", "—"):
        return None
    if not re.search(r"\d", original):
        raise ErrorImportacion(f"'{valor}' no es un número")
    texto = re.sub(r"[^\d,.\-]", "", original)
    if "," in texto and "." in texto:
        # el último separador es el decimal
        if texto.rfind(",") > texto.rfind("."):
            texto = texto.replace(".", "").replace(",", ".")
        else:
            texto = texto.replace(",", "")
    elif "," in texto:
        texto = texto.replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+", texto):
        texto = texto.replace(".", "")  # 12.000 → miles, no decimal
    try:
        return float(texto)
    except ValueError:
        raise ErrorImportacion(f"'{valor}' no es un número")


def _leer_csv(contenido: bytes) -> list[list]:
    try:
        texto = contenido.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = contenido.decode("latin-1")
    muestra = texto[:4096]
    try:
        delimitador = csv.Sniffer().sniff(muestra, delimiters=";,\t").delimiter
    except csv.Error:
        delimitador = ";" if muestra.count(";") > muestra.count(",") else ","
    return [fila for fila in csv.reader(io.StringIO(texto), delimiter=delimitador)]


def _leer_xlsx(contenido: bytes) -> list[list]:
    import openpyxl
    try:
        libro = openpyxl.load_workbook(io.BytesIO(contenido), read_only=True, data_only=True)
    except Exception as e:
        raise ErrorImportacion(f"No se pudo leer el Excel: {e}")
    hoja = libro.worksheets[0]
    return [list(fila) for fila in hoja.iter_rows(values_only=True)]


def _leer_xls(contenido: bytes) -> list[list]:
    import xlrd
    try:
        libro = xlrd.open_workbook(file_contents=contenido)
    except Exception as e:
        raise ErrorImportacion(f"No se pudo leer el Excel (.xls): {e}")
    hoja = libro.sheet_by_index(0)
    return [hoja.row_values(i) for i in range(hoja.nrows)]


def leer_filas(nombre_archivo: str, contenido: bytes) -> list[dict]:
    """Devuelve [{fila, nombre, categoria, precio, stock, stock_minimo, descripcion}]
    con solo las columnas presentes en el archivo. Lanza ErrorImportacion."""
    if len(contenido) > MAX_BYTES:
        raise ErrorImportacion("El archivo supera los 5 MB")
    ext = (nombre_archivo or "").lower().rsplit(".", 1)[-1]
    if ext == "csv" or ext == "txt":
        crudas = _leer_csv(contenido)
    elif ext in ("xlsx", "xlsm"):
        crudas = _leer_xlsx(contenido)
    elif ext == "xls":
        crudas = _leer_xls(contenido)
    else:
        raise ErrorImportacion("Formato no soportado: usá .csv, .xlsx o .xls")

    crudas = [f for f in crudas if any(str(c or "").strip() for c in f)]
    if not crudas:
        raise ErrorImportacion("El archivo está vacío")

    columnas = {}
    for i, encabezado in enumerate(crudas[0]):
        campo = _SINONIMOS.get(_clave(str(encabezado or "")).replace("_", " ")) \
            or _SINONIMOS.get(_clave(str(encabezado or "")))
        if campo and campo not in columnas.values():
            columnas[i] = campo
    if "nombre" not in columnas.values():
        raise ErrorImportacion(
            "Falta la columna 'nombre' (o 'producto') en la primera fila. "
            "Columnas reconocidas: nombre, categoria, precio, stock, stock_minimo, descripcion")

    filas = []
    for n, cruda in enumerate(crudas[1:], start=2):
        fila = {"fila": n}
        for i, campo in columnas.items():
            fila[campo] = cruda[i] if i < len(cruda) else None
        filas.append(fila)
    return filas


def _fmt(valor) -> str:
    if isinstance(valor, float):
        return f"{valor:g}"
    return str(valor or "")


async def analizar(nombre_archivo: str, contenido: bytes, modo_stock: str = "fijar") -> dict:
    """Vista previa: qué se haría con cada fila, sin tocar la base."""
    filas = leer_filas(nombre_archivo, contenido)
    existentes = {_clave(p["nombre"]): p for p in await listar_productos(incluir_inactivos=True)}
    vistos: set[str] = set()
    resultado = []

    for f in filas:
        nombre = str(f.get("nombre") or "").strip()
        item = {"fila": f["fila"], "nombre": nombre, "accion": "", "cambios": [], "error": ""}
        try:
            if not nombre:
                raise ErrorImportacion("sin nombre")
            clave = _clave(nombre)
            if clave in vistos:
                raise ErrorImportacion("producto repetido en el archivo")
            vistos.add(clave)

            datos = {}
            for campo in ("categoria", "descripcion"):
                valor = str(f.get(campo) or "").strip()
                if valor:
                    datos[campo] = valor
            for campo in ("precio", "stock", "stock_minimo"):
                if campo in f:
                    valor = numero(f[campo])
                    if valor is not None:
                        if valor < 0 and campo != "stock":
                            raise ErrorImportacion(f"{campo} negativo")
                        datos[campo] = valor

            actual = existentes.get(clave)
            item["datos"] = datos
            if actual:
                item["accion"] = "actualizar"
                item["producto_id"] = actual["id"]
                for campo in ("categoria", "descripcion", "precio", "stock_minimo"):
                    if campo in datos and datos[campo] != actual.get(campo):
                        item["cambios"].append(f"{campo}: {_fmt(actual.get(campo)) or '—'} → {_fmt(datos[campo])}")
                if "stock" in datos:
                    # Un producto que no controlaba stock arranca de 0: sumar = fijar.
                    item["modo"] = modo_stock if actual.get("controla_stock") else "fijar"
                    antes = float(actual.get("stock") or 0) if actual.get("controla_stock") else 0
                    despues = datos["stock"] if item["modo"] == "fijar" else antes + datos["stock"]
                    if despues != antes or not actual.get("controla_stock"):
                        item["cambios"].append(f"stock: {antes:g} → {despues:g}")
                if not actual.get("activo"):
                    item["cambios"].append("se vuelve a mostrar")
                if not item["cambios"]:
                    item["accion"] = "sin_cambios"
            else:
                item["accion"] = "crear"
                item["cambios"] = [f"{k}: {_fmt(v)}" for k, v in datos.items()]
        except ErrorImportacion as e:
            item["accion"] = "error"
            item["error"] = str(e)
        resultado.append(item)

    resumen = {a: sum(1 for r in resultado if r["accion"] == a)
               for a in ("crear", "actualizar", "sin_cambios", "error")}
    return {"filas": resultado, "resumen": resumen, "modo_stock": modo_stock}


async def aplicar(nombre_archivo: str, contenido: bytes, modo_stock: str = "fijar") -> dict:
    """Aplica la importación. Las filas con error se saltean; el resto se aplica."""
    analisis = await analizar(nombre_archivo, contenido, modo_stock)
    nota = f"Importación {nombre_archivo}"[:120]
    for item in analisis["filas"]:
        if item["accion"] not in ("crear", "actualizar"):
            continue
        datos = item["datos"]
        try:
            if item["accion"] == "crear":
                tiene_stock = "stock" in datos
                await crear_producto(
                    nombre=item["nombre"], categoria=datos.get("categoria", ""),
                    descripcion=datos.get("descripcion", ""), precio=datos.get("precio", 0),
                    controla_stock=tiene_stock, stock=datos.get("stock", 0),
                    stock_minimo=datos.get("stock_minimo", 0),
                )
            else:
                pid = item["producto_id"]
                campos = {k: v for k, v in datos.items() if k != "stock"}
                campos["activo"] = True
                if "stock" in datos:
                    campos["controla_stock"] = True
                await actualizar_producto(pid, **campos)
                if "stock" in datos:
                    await ajustar_stock(pid, datos["stock"], modo=item["modo"], nota=nota)
        except Exception as e:
            log.exception("Error importando la fila %s (%s)", item["fila"], item["nombre"])
            item["accion"], item["error"] = "error", str(e)

    analisis["resumen"] = {a: sum(1 for r in analisis["filas"] if r["accion"] == a)
                           for a in ("crear", "actualizar", "sin_cambios", "error")}
    log.info("Importación %s aplicada: %s", nombre_archivo, analisis["resumen"])
    return analisis


# ─── EXPORTACIÓN (mismo formato que la importación) ──────────────────────────

COLUMNAS_EXPORT = ["nombre", "categoria", "precio", "stock", "stock_minimo", "descripcion"]


def _fila_export(p: dict) -> list:
    controla = bool(p.get("controla_stock"))
    return [
        p["nombre"], p.get("categoria") or "", float(p.get("precio") or 0),
        float(p.get("stock") or 0) if controla else None,
        float(p.get("stock_minimo") or 0) if controla else None,
        p.get("descripcion") or "",
    ]


def _num_csv(valor) -> str:
    if valor is None:
        return ""
    v = float(valor)
    return str(int(v)) if v.is_integer() else f"{v:g}".replace(".", ",")


async def exportar_csv() -> bytes:
    """CSV con ';' y BOM, para que Excel en español lo abra bien con doble clic.
    Los productos sin control de stock salen con stock vacío."""
    salida = io.StringIO()
    escritor = csv.writer(salida, delimiter=";", lineterminator="\n")
    escritor.writerow(COLUMNAS_EXPORT)
    for p in await listar_productos():
        f = _fila_export(p)
        escritor.writerow([f[0], f[1], _num_csv(f[2]), _num_csv(f[3]), _num_csv(f[4]), f[5]])
    return salida.getvalue().encode("utf-8-sig")


async def exportar_xlsx() -> bytes:
    import openpyxl
    from openpyxl.styles import Font
    libro = openpyxl.Workbook()
    hoja = libro.active
    hoja.title = "Productos"
    hoja.append(COLUMNAS_EXPORT)
    for celda in hoja[1]:
        celda.font = Font(bold=True)
    for p in await listar_productos():
        hoja.append(_fila_export(p))
    for col, ancho in zip("ABCDEF", (32, 20, 12, 10, 14, 40)):
        hoja.column_dimensions[col].width = ancho
    hoja.freeze_panes = "A2"
    salida = io.BytesIO()
    libro.save(salida)
    return salida.getvalue()

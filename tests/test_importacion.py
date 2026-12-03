"""Importación / exportación de productos y stock (CSV, XLSX, XLS)."""

import base64
import io

import openpyxl
import pytest
from fastapi import HTTPException

import db
import importacion
from routers import dashboard_api


@pytest.fixture(autouse=True)
async def catalogo_limpio():
    for tabla in ("movimientos_stock", "productos"):
        await db._run(f"DELETE FROM {tabla}")
    yield
    for tabla in ("movimientos_stock", "productos"):
        await db._run(f"DELETE FROM {tabla}")


class FakeRequest:
    def __init__(self, payload: dict):
        self._payload = payload
        self.headers = {}
        self.query_params = {}

    async def json(self):
        return self._payload


def _xlsx(filas: list[list]) -> bytes:
    libro = openpyxl.Workbook()
    for fila in filas:
        libro.active.append(fila)
    salida = io.BytesIO()
    libro.save(salida)
    return salida.getvalue()


async def _por_nombre(nombre: str) -> dict:
    return next(p for p in await db.listar_productos(incluir_inactivos=True) if p["nombre"] == nombre)


@pytest.mark.parametrize("texto,esperado", [
    ("$12.000", 12000), ("1.234,50", 1234.5), ("1500", 1500), ("1,5", 1.5),
    ("1,234.50", 1234.5), ("", None), (None, None), (7, 7.0),
])
def test_numeros_en_formato_argentino(texto, esperado):
    assert importacion.numero(texto) == esperado


async def test_csv_con_punto_y_coma_crea_productos_y_stock():
    csv = ("Producto;Categoría;Precio;Stock;Stock mínimo\n"
           "Helado 1 kg;Helado por peso;$12.000;;\n"
           "Palito bombón;Palitos;1.500;40;10\n").encode("utf-8-sig")

    vista = await importacion.analizar("lista.csv", csv)
    assert vista["resumen"]["crear"] == 2
    assert await db.listar_productos() == []  # la vista previa no toca la base

    await importacion.aplicar("lista.csv", csv)
    kilo, palito = await _por_nombre("Helado 1 kg"), await _por_nombre("Palito bombón")
    assert kilo["precio"] == 12000 and kilo["controla_stock"] is False
    assert palito["stock"] == 40 and palito["stock_minimo"] == 10 and palito["controla_stock"] is True


async def test_xlsx_actualiza_por_nombre_fijando_o_sumando_stock():
    pid = await db.crear_producto("Palito bombón", "Palitos", precio=1500, controla_stock=True, stock=10)

    archivo = _xlsx([["nombre", "precio", "stock"], ["palito BOMBON", 1700, 25]])
    vista = await importacion.analizar("stock.xlsx", archivo, "fijar")
    assert vista["filas"][0]["accion"] == "actualizar"
    assert "stock: 10 → 25" in vista["filas"][0]["cambios"]

    await importacion.aplicar("stock.xlsx", archivo, "fijar")
    p = await db.obtener_producto(pid)
    assert p["precio"] == 1700 and p["stock"] == 25 and p["categoria"] == "Palitos"  # vacío no pisa

    await importacion.aplicar("ingreso.xlsx", _xlsx([["nombre", "stock"], ["Palito bombón", 5]]), "sumar")
    assert (await db.obtener_producto(pid))["stock"] == 30
    movs = await db.listar_movimientos_stock(pid)
    assert movs[0]["nota"] == "Importación ingreso.xlsx" and movs[0]["cantidad"] == 5


async def test_filas_con_error_se_saltean_y_el_resto_se_aplica():
    csv = ("nombre,precio,stock\n"
           ",100,1\n"
           "Torta,caro,1\n"
           "Cucurucho,900,\n"
           "Cucurucho,950,\n").encode()
    r = await importacion.aplicar("x.csv", csv)
    errores = {f["fila"]: f["error"] for f in r["filas"] if f["accion"] == "error"}
    assert errores == {2: "sin nombre", 3: "'caro' no es un número", 5: "producto repetido en el archivo"}
    assert [p["nombre"] for p in await db.listar_productos()] == ["Cucurucho"]


async def test_sin_columna_nombre_o_formato_raro_falla_claro():
    with pytest.raises(importacion.ErrorImportacion, match="nombre"):
        importacion.leer_filas("x.csv", b"precio;stock\n1;2\n")
    with pytest.raises(importacion.ErrorImportacion, match="Formato"):
        importacion.leer_filas("x.pdf", b"%PDF")


async def test_exportar_y_volver_a_importar_sin_cambios():
    await db.crear_producto("Helado 1 kg", "Helado por peso", precio=12000)
    await db.crear_producto("Palito bombón", "Palitos", precio=1500.5, controla_stock=True, stock=40, stock_minimo=10)

    csv = await importacion.exportar_csv()
    texto = csv.decode("utf-8-sig")
    assert "Palito bombón;Palitos;1500,5;40;10;" in texto
    assert "Helado 1 kg;Helado por peso;12000;;;" in texto
    assert (await importacion.analizar("p.csv", csv))["resumen"]["sin_cambios"] == 2

    xlsx = await importacion.exportar_xlsx()
    assert (await importacion.analizar("p.xlsx", xlsx))["resumen"]["sin_cambios"] == 2


async def test_endpoint_importar_vista_previa_y_aplicar():
    contenido = base64.b64encode("nombre;precio\nCucurucho;900\n".encode()).decode()
    vista = await dashboard_api.importar_productos_endpoint(FakeRequest(
        {"archivo": "a.csv", "contenido": contenido}))
    assert vista["resumen"]["crear"] == 1 and await db.listar_productos() == []

    await dashboard_api.importar_productos_endpoint(FakeRequest(
        {"archivo": "a.csv", "contenido": contenido, "aplicar": True}))
    assert (await _por_nombre("Cucurucho"))["precio"] == 900

    with pytest.raises(HTTPException):
        await dashboard_api.importar_productos_endpoint(FakeRequest({"archivo": "a.csv", "contenido": "no-base64!!"}))

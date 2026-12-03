"""Catálogo propio (productos, stock, sabores) — instancia bridgebot-ventas sin Odoo."""

import json
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

import catalogo
import db
import pedidos
from routers import dashboard_api


@pytest.fixture(autouse=True)
async def catalogo_limpio():
    """Cada test arranca sin productos ni sabores (el contexto del bot depende
    de que haya o no catálogo cargado)."""
    await db._run("DELETE FROM movimientos_stock")
    await db._run("DELETE FROM productos")
    await db._run("DELETE FROM sabores")
    yield
    await db._run("DELETE FROM movimientos_stock")
    await db._run("DELETE FROM productos")
    await db._run("DELETE FROM sabores")


class FakeRequest:
    def __init__(self, payload: dict):
        self._payload = payload
        self.headers = {}
        self.query_params = {}

    async def json(self):
        return self._payload


def _tel() -> str:
    return "549379" + str(uuid.uuid4().int)[:7]


async def _pedido_con(items: list) -> dict:
    tel = _tel()
    pedido_id = await db.crear_pedido(tel, "whatsapp", "Ana", tel, items, 0, "retiro", "", "", "")
    return await db.obtener_pedido(pedido_id)


# ─── STOCK ────────────────────────────────────────────────────────────────────

async def test_producto_con_stock_inicial_registra_el_ingreso():
    pid = await db.crear_producto("Palito bombón", "Palitos", precio=1500, controla_stock=True, stock=20)
    p = await db.obtener_producto(pid)
    assert p["stock"] == 20 and p["controla_stock"] is True
    movs = await db.listar_movimientos_stock(pid)
    assert [(m["motivo"], m["cantidad"], m["stock_final"]) for m in movs] == [("ingreso", 20, 20)]


async def test_ajustar_stock_sumar_y_fijar():
    pid = await db.crear_producto("Torta helada", precio=18000, controla_stock=True, stock=2)
    assert await db.ajustar_stock(pid, 5, modo="sumar", nota="Llegó camión") == 7
    assert await db.ajustar_stock(pid, 4, modo="fijar", nota="Recuento") == 4
    movs = await db.listar_movimientos_stock(pid)
    assert [(m["motivo"], m["cantidad"]) for m in movs[:2]] == [("ajuste", -3), ("ingreso", 5)]
    assert movs[1]["nota"] == "Llegó camión"


async def test_ajustar_stock_de_producto_sin_control_falla():
    pid = await db.crear_producto("Helado 1 kg", precio=12000)
    with pytest.raises(ValueError):
        await db.ajustar_stock(pid, 5)


async def test_confirmar_descuenta_stock_una_sola_vez_y_cancelar_lo_repone():
    palito = await db.crear_producto("Palito", precio=1500, controla_stock=True, stock=10)
    kilo = await db.crear_producto("Helado 1 kg", precio=12000)  # sin control de stock
    p = await _pedido_con([
        {"producto_id": palito, "producto": "Palito", "cantidad": 3, "precio_unitario": 1500},
        {"producto_id": palito, "producto": "Palito", "cantidad": 1, "precio_unitario": 1500},
        {"producto_id": kilo, "producto": "Helado 1 kg", "cantidad": 1, "precio_unitario": 12000},
        {"producto_id": 0, "producto": "Algo fuera de catálogo", "cantidad": 1, "precio_unitario": 0},
    ])

    with patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)):
        r = await pedidos.cambiar_estado(p["id"], "confirmado")
        assert r["stock"] == [{"producto_id": palito, "nombre": "Palito", "cantidad": 4, "stock_final": 6}]
        await pedidos.cambiar_estado(p["id"], "listo")
        await pedidos.cambiar_estado(p["id"], "entregado")
    assert (await db.obtener_producto(palito))["stock"] == 6  # no descuenta dos veces

    r = await pedidos.cambiar_estado(p["id"], "cancelado")
    assert r["stock"][0]["stock_final"] == 10
    assert (await db.obtener_producto(palito))["stock"] == 10
    motivos = [m["motivo"] for m in await db.listar_movimientos_stock(palito)]
    assert motivos == ["devolucion", "venta", "ingreso"]


async def test_cancelar_pedido_nuevo_no_toca_el_stock():
    palito = await db.crear_producto("Palito", controla_stock=True, stock=10)
    p = await _pedido_con([{"producto_id": palito, "producto": "Palito", "cantidad": 2}])
    r = await pedidos.cambiar_estado(p["id"], "cancelado")
    assert r["stock"] == []
    assert (await db.obtener_producto(palito))["stock"] == 10


async def test_reponer_devuelve_lo_descontado_aunque_despues_se_quite_el_control():
    palito = await db.crear_producto("Palito", controla_stock=True, stock=10)
    p = await _pedido_con([{"producto_id": palito, "producto": "Palito", "cantidad": 2}])
    await db.descontar_stock_pedido(p["id"])
    await db.actualizar_producto(palito, controla_stock=False)
    await db.reponer_stock_pedido(p["id"])
    assert (await db.obtener_producto(palito))["stock"] == 10


# ─── CONTEXTO DEL BOT ─────────────────────────────────────────────────────────

async def test_sin_productos_no_hay_contexto_de_catalogo():
    assert await catalogo.contexto_catalogo() == ""


async def test_contexto_marca_sin_stock_y_sabores_agotados():
    await db.crear_producto("Helado 1 kg", "Helado por peso", precio=12000)
    await db.crear_producto("Torta helada", "Tortas", precio=18000, controla_stock=True, stock=0)
    oculto = await db.crear_producto("Producto discontinuado", precio=1)
    await db.actualizar_producto(oculto, activo=False)
    await db.crear_sabor("Chocolate")
    agotado = await db.crear_sabor("Frutilla")
    await db.actualizar_sabor(agotado, disponible=False)

    texto = await catalogo.contexto_catalogo()
    assert "Helado 1 kg: $12.000" in texto
    assert "Torta helada: $18.000 — SIN STOCK" in texto
    assert "discontinuado" not in texto
    sabores = await catalogo.contexto_sabores()
    assert "### Sabores disponibles hoy\nChocolate" in sabores
    assert "### Sabores agotados hoy\nFrutilla" in sabores


async def test_sabores_llegan_al_bot_aunque_no_haya_productos():
    import ai
    await db.crear_sabor("Menta granizada")
    tel = _tel()
    with patch("ai._llamar_claude", new=AsyncMock(return_value="¡Hola!")) as mock_claude, \
         patch("ai.PEDIDOS_LOCALES", True):
        await ai.generar_respuesta(tel, "qué sabores tienen?", "whatsapp")
    assert "Menta granizada" in mock_claude.call_args.kwargs["system"]
    assert await catalogo.contexto_catalogo() == ""


async def test_crear_sabor_no_duplica_por_mayusculas():
    a = await db.crear_sabor("Dulce de leche")
    b = await db.crear_sabor("dulce de LECHE")
    assert a == b and len(await db.listar_sabores()) == 1


async def test_el_catalogo_reemplaza_a_precios_md_en_el_prompt():
    import ai
    await db.crear_producto("Helado 1 kg", precio=12000)
    tel = _tel()
    with patch("ai._llamar_claude", new=AsyncMock(return_value="¡Hola!")) as mock_claude, \
         patch("ai.PEDIDOS_LOCALES", True), \
         patch("precios.obtener", return_value="LISTA_VIEJA_PRECIOS_MD"):
        await ai.generar_respuesta(tel, "cuánto sale el kilo?", "whatsapp")
    system = mock_claude.call_args.kwargs["system"]
    assert "Helado 1 kg: $12.000" in system
    assert "LISTA_VIEJA_PRECIOS_MD" not in system


# ─── VINCULACIÓN DE ITEMS AL CREAR EL PEDIDO ──────────────────────────────────

async def test_pedido_vincula_items_al_catalogo_y_completa_precio():
    kilo = await db.crear_producto("Helado ½ kg", precio=7000)
    palito = await db.crear_producto("Palito", precio=1500, controla_stock=True, stock=5)
    extraccion = json.dumps({
        "tiene_pedido": True, "nombre": "Ana", "telefono": None,
        "items": [
            {"producto_id": palito, "producto": "palitos", "cantidad": 2, "precio_unitario": 0},
            {"producto_id": 0, "producto": "helado 1/2 KG", "cantidad": 1, "detalle": "chocolate"},
            {"producto_id": 99999, "producto": "Cucurucho", "cantidad": 1, "precio_unitario": 900},
        ],
        "total": 0, "entrega": "retiro",
    })
    tel = _tel()
    with patch("ai._llamar_claude", new=AsyncMock(return_value=extraccion)) as mock_claude:
        pedido_id = await pedidos.intentar_crear_pedido(tel, "whatsapp", [{"role": "user", "content": "x"}], tel)

    # la extracción recibió el catálogo con ids
    assert f"id {palito}: Palito" in mock_claude.call_args.kwargs["messages"][0]["content"]
    items = (await db.obtener_pedido(pedido_id))["items"]
    assert [(it["producto_id"], it["producto"], it["precio_unitario"]) for it in items] == [
        (palito, "Palito", 1500), (kilo, "Helado ½ kg", 7000), (0, "Cucurucho", 900),
    ]
    assert (await db.obtener_pedido(pedido_id))["total"] == 2 * 1500 + 7000 + 900


# ─── API DEL DASHBOARD ────────────────────────────────────────────────────────

async def test_api_crear_editar_y_ajustar_producto():
    r = await dashboard_api.crear_producto_endpoint(FakeRequest(
        {"nombre": "Palito", "categoria": "Palitos", "precio": "1500", "controla_stock": True,
         "stock": 3, "stock_minimo": 5}))
    pid = r["id"]
    r = await dashboard_api.actualizar_producto_endpoint(pid, FakeRequest({"precio": 1700, "stock": 999}))
    assert r["producto"]["precio"] == 1700 and r["producto"]["stock"] == 3  # el stock no se edita así
    assert (await dashboard_api.ajustar_stock_endpoint(pid, FakeRequest({"modo": "sumar", "cantidad": 2})))["stock"] == 5

    listado = await dashboard_api.ver_productos()
    assert listado["alertas"]["stock_bajo"] == ["Palito (5)"]


async def test_api_valida_datos():
    with pytest.raises(HTTPException):
        await dashboard_api.crear_producto_endpoint(FakeRequest({"nombre": "  "}))
    with pytest.raises(HTTPException):
        await dashboard_api.crear_producto_endpoint(FakeRequest({"nombre": "X", "precio": "caro"}))
    pid = await db.crear_producto("Helado 1 kg")
    with pytest.raises(HTTPException):
        await dashboard_api.ajustar_stock_endpoint(pid, FakeRequest({"cantidad": 1}))  # sin control de stock
    with pytest.raises(HTTPException):
        await dashboard_api.actualizar_producto_endpoint(999999, FakeRequest({"precio": 1}))

"""Pedido cerrado por el bot → chat derivado (bot apagado) + orden de venta en Odoo."""

import asyncio
import json
import uuid
from unittest.mock import AsyncMock, patch

import ai
import db
import odoo_crm

CIERRE = "¡Listo! Ya registré tu consulta. El equipo te va a contactar a la brevedad."


def _tel() -> str:
    return "549379" + str(uuid.uuid4().int)[:7]


async def _esperar_tareas(previas: set):
    tareas = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and t not in previas]
    if tareas:
        await asyncio.wait(tareas, timeout=5)


# ─── detección ─────────────────────────────────────────────────────────────────

def test_frase_de_cierre_es_pedido():
    assert ai._motivo_implicito(CIERRE) == "pedido"


def test_aviso_de_contacto_es_derivacion():
    assert ai._motivo_implicito("Gracias, Juan. Un representante te va a contactar hoy.") == "contacto"
    assert ai._motivo_implicito("En breve te contactarán del equipo.") == "contacto"


def test_ofrecer_contacto_no_deriva():
    assert ai._motivo_implicito("¿Querés que te contacte un representante?") is None
    assert ai._motivo_implicito("La placa de MDF crudo 18mm sale $78.099.") is None


# ─── flujo completo ────────────────────────────────────────────────────────────

async def test_pedido_cerrado_deriva_apaga_el_bot_y_crea_la_orden():
    tel = _tel()
    previas = set(asyncio.all_tasks())
    pedido = json.dumps({
        "confirmado": True, "nombre": "Juan Pérez", "email": None,
        "items": [{"producto": "MDF Crudo 18mm", "codigo": "#4640", "cantidad": 5, "precio_unitario": 92565}],
        "entrega": "retiro", "resumen": "5 placas de MDF crudo 18mm.",
    })
    with patch("ai._llamar_claude", new=AsyncMock(side_effect=[CIERRE, pedido])), \
         patch("odoo_crm.crear_orden_venta", new=AsyncMock(return_value=(77, "S00077"))) as orden, \
         patch("odoo_crm.crear_lead", new=AsyncMock()) as lead:
        respuesta = await ai.generar_respuesta(tel, "sí, Juan Pérez, retiro yo", canal="whatsapp")
        await _esperar_tareas(previas)

    assert respuesta == CIERRE
    assert await db.usuario_pausado(tel) is True
    derivacion = await db.derivacion_abierta(tel)
    assert derivacion["motivo"] == "pedido"
    assert derivacion["odoo_orden_id"] == 77
    assert derivacion["odoo_orden_nro"] == "S00077"
    assert "Entrega: retiro" in derivacion["resumen"]
    assert orden.call_args.args[2][0]["producto"] == "MDF Crudo 18mm"
    lead.assert_not_called()
    assert await db.obtener_ultima_orden(tel) == 77


async def test_pedido_a_medida_no_crea_orden_y_deriva_con_lead():
    tel = _tel()
    previas = set(asyncio.all_tasks())
    pedido = json.dumps({"confirmado": True, "a_medida": True,
                         "items": [{"producto": "Vestidor", "codigo": "#4623", "cantidad": 1}],
                         "resumen": "Vestidor a medida 2 x 1,7 m."})
    with patch("ai._llamar_claude", new=AsyncMock(side_effect=[CIERRE, pedido, "Vestidor a medida."])),          patch("odoo_crm.crear_orden_venta", new=AsyncMock()) as orden,          patch("odoo_crm.crear_lead", new=AsyncMock(return_value=88)):
        await ai.generar_respuesta(tel, "sí, que me contacten", canal="whatsapp")
        await _esperar_tareas(previas)
    orden.assert_not_called()
    derivacion = await db.derivacion_abierta(tel)
    assert derivacion["motivo"] == "a_medida"
    assert derivacion["odoo_lead_id"] == 88
    assert await db.usuario_pausado(tel) is True


async def test_nombre_sin_codigo_se_resuelve_con_el_catalogo():
    import catalogo
    tel = _tel()
    previas = set(asyncio.all_tasks())
    catalogo._productos = [{"id": 4667, "nombre": "MDF GRAFITO 18 MM 1830 X 2750", "precio": 144730.0,
                            "iva": 21.0, "categoria": "MDF y Materiales"}]
    pedido = json.dumps({"confirmado": True, "a_medida": False,
                         "items": [{"producto": "MDF Grafito 18 mm", "codigo": None, "cantidad": 2}]})
    try:
        with patch("ai._llamar_claude", new=AsyncMock(side_effect=[CIERRE, pedido])),              patch("odoo_crm.crear_orden_venta", new=AsyncMock(return_value=(9, "S00009"))) as orden:
            await ai.generar_respuesta(tel, "confirmo", canal="whatsapp")
            await _esperar_tareas(previas)
    finally:
        catalogo._productos = []
    assert orden.call_args.args[2][0]["codigo"] == "#4667"


async def test_aviso_de_contacto_apaga_el_bot():
    tel = _tel()
    previas = set(asyncio.all_tasks())
    with patch("ai._llamar_claude", new=AsyncMock(side_effect=["Un representante te va a contactar.", "Resumen."])), \
         patch("odoo_crm.crear_lead", new=AsyncMock(return_value=5)):
        await ai.generar_respuesta(tel, "quiero que me llamen", canal="whatsapp")
        await _esperar_tareas(previas)
    assert await db.usuario_pausado(tel) is True
    assert (await db.derivacion_abierta(tel))["motivo"] == "contacto"


# ─── Odoo ──────────────────────────────────────────────────────────────────────

class _OdooFalso:
    """Simula las llamadas execute_kw de crear_orden_venta."""

    def __init__(self):
        self.llamadas = []

    async def __call__(self, client, uid, model, method, args, kwargs=None):
        self.llamadas.append((model, method, args, kwargs))
        if model == "res.partner" and method == "search_read":
            return [{"id": 9, "phone": "+54 9 379 412-3456"}]
        if model == "product.product":
            dominio = args[0]
            return [101] if ["id", "=", 101] in dominio else []
        if model == "sale.order" and method == "create":
            return 55
        if model == "sale.order" and method == "read":
            return [{"name": "S00055"}]
        if model in ("ir.model", "ir.model.data"):
            return [{"res_id": 3}] if model == "ir.model.data" else [4]
        return 1


class _SesionFalsa:
    async def __aenter__(self):
        return (None, 1)

    async def __aexit__(self, *a):
        return False


async def test_crear_orden_venta_arma_lineas_y_actividad(monkeypatch):
    monkeypatch.setattr(odoo_crm, "MODO_DEV", False)
    monkeypatch.setattr(odoo_crm, "ODOO_VENDEDOR_ID", 2)
    falso = _OdooFalso()
    with patch("odoo_crm._execute_kw", new=falso), patch("odoo_crm._sesion", new=lambda: _SesionFalsa()):
        resultado = await odoo_crm.crear_orden_venta(
            "Juan", "5493794123456",
            [{"producto": "MDF crudo 18 mm", "codigo": "#101", "cantidad": 5, "precio_unitario": 78099},
             {"producto": "Mueble fantasía", "cantidad": 1}],
            resumen="5 placas",
        )
    assert resultado == (55, "S00055")
    vals = next(a[0] for m, met, a, _ in falso.llamadas if m == "sale.order" and met == "create")
    assert vals["partner_id"] == 9  # encontrado por los últimos 8 dígitos del teléfono
    assert vals["user_id"] == 2
    lineas = [l[2] for l in vals["order_line"]]
    assert lineas[0] == {"product_id": 101, "product_uom_qty": 5.0}
    assert lineas[1]["display_type"] == "line_note"
    actividad = next(a[0] for m, met, a, _ in falso.llamadas if m == "mail.activity")
    assert actividad["user_id"] == 2 and actividad["res_id"] == 55
    nota = next(a[0] for m, met, a, _ in falso.llamadas if m == "mail.message")
    assert "78.099" in nota["body"]


async def test_crear_orden_venta_en_modo_dev_no_toca_odoo(monkeypatch):
    monkeypatch.setattr(odoo_crm, "MODO_DEV", True)
    with patch("odoo_crm._execute_kw", new=AsyncMock()) as rpc:
        assert await odoo_crm.crear_orden_venta("Juan", "123", []) is None
    rpc.assert_not_called()


async def test_buscar_producto_prioriza_el_codigo():
    async def rpc(client, uid, model, method, args, kwargs=None):
        return [4639] if ["default_code", "=", "20838"] in args[0] else []
    with patch("odoo_crm._execute_kw", new=rpc):
        assert await odoo_crm._buscar_producto(None, 1, "MDF Blanco 18mm", "20838") == 4639
        assert await odoo_crm._buscar_producto(None, 1, "MDF Blanco 18mm", "") is None


async def test_sin_confirmacion_no_crea_orden():
    tel = _tel()
    previas = set(asyncio.all_tasks())
    pedido = json.dumps({"confirmado": False, "items": [{"producto": "MDF", "codigo": "#1", "cantidad": 1}],
                         "resumen": "Consultó precio."})
    with patch("ai._llamar_claude", new=AsyncMock(side_effect=[CIERRE, pedido, "Consultó precio."])),          patch("odoo_crm.crear_orden_venta", new=AsyncMock()) as orden,          patch("odoo_crm.crear_lead", new=AsyncMock(return_value=0)):
        await ai.generar_respuesta(tel, "cuánto sale?", canal="whatsapp")
        await _esperar_tareas(previas)
    orden.assert_not_called()
    assert (await db.derivacion_abierta(tel))["motivo"] == "contacto"


async def test_orden_sin_productos_identificados_no_se_crea(monkeypatch):
    monkeypatch.setattr(odoo_crm, "MODO_DEV", False)
    falso = _OdooFalso()
    with patch("odoo_crm._execute_kw", new=falso), patch("odoo_crm._sesion", new=lambda: _SesionFalsa()):
        assert await odoo_crm.crear_orden_venta("Juan", "5493794123456",
                                                [{"producto": "Algo raro", "cantidad": 1}]) is None
    assert not any(m == "sale.order" for m, *_ in falso.llamadas)

"""Gestión de pedidos sin Odoo (PEDIDOS_LOCALES) — instancia bridgebot-ventas."""

import json
import uuid
from unittest.mock import AsyncMock, patch

import pytest

import db
import pedidos


def _tel() -> str:
    return "549379" + str(uuid.uuid4().int)[:7]


def _historial_confirmado() -> list:
    return [
        {"role": "user", "content": "Quiero 1 kg de helado para delivery"},
        {"role": "assistant", "content": "¡Genial! El kilo sale $12.000. ¿Qué sabores?"},
        {"role": "user", "content": "Chocolate, dulce de leche y frutilla. A Belgrano 123, pago en efectivo"},
        {"role": "assistant", "content": "Te confirmo: 1 kg (chocolate, DDL, frutilla) — delivery a Belgrano 123 — efectivo — Total $12.000. ¿Está todo bien?"},
        {"role": "user", "content": "Sí dale"},
        {"role": "assistant", "content": "¡Listo, Ana! Ya registré tu consulta."},
    ]


_EXTRACCION_OK = json.dumps({
    "tiene_pedido": True, "nombre": "Ana Pérez", "telefono": None,
    "items": [{"producto": "Helado 1 kg", "cantidad": 1,
               "detalle": "chocolate, dulce de leche, frutilla", "precio_unitario": 12000}],
    "total": 12000, "entrega": "delivery", "direccion": "Belgrano 123",
    "forma_pago": "efectivo", "notas": "",
})


async def test_crea_pedido_estructurado_desde_la_conversacion():
    tel = _tel()
    with patch("ai._llamar_claude", new=AsyncMock(return_value=_EXTRACCION_OK)):
        pedido_id = await pedidos.intentar_crear_pedido(tel, "whatsapp", _historial_confirmado(), tel)

    assert pedido_id > 0
    p = await db.obtener_pedido(pedido_id)
    assert p["estado"] == "nuevo"
    assert p["nombre"] == "Ana Pérez"
    assert p["telefono"] == tel  # en WhatsApp el teléfono es el id del remitente
    assert p["entrega"] == "delivery"
    assert p["direccion"] == "Belgrano 123"
    assert p["total"] == 12000
    assert p["items"][0]["producto"] == "Helado 1 kg"


async def test_no_duplica_el_pedido_si_la_extraccion_corre_dos_veces():
    tel = _tel()
    with patch("ai._llamar_claude", new=AsyncMock(return_value=_EXTRACCION_OK)):
        primero = await pedidos.intentar_crear_pedido(tel, "whatsapp", _historial_confirmado(), tel)
        segundo = await pedidos.intentar_crear_pedido(tel, "whatsapp", _historial_confirmado(), tel)
    assert primero > 0
    assert segundo == 0
    assert len(await db.pedidos_de_usuario(tel, limite=10)) == 1


async def test_sin_confirmacion_no_crea_pedido():
    tel = _tel()
    sin_confirmar = json.dumps({"tiene_pedido": False, "items": []})
    with patch("ai._llamar_claude", new=AsyncMock(return_value=sin_confirmar)):
        assert await pedidos.intentar_crear_pedido(tel, "whatsapp", _historial_confirmado(), tel) == 0


async def test_total_se_calcula_si_claude_no_lo_informa():
    tel = _tel()
    datos = json.loads(_EXTRACCION_OK)
    datos["total"] = 0
    datos["items"] = [{"producto": "Palito", "cantidad": 3, "precio_unitario": 1500}]
    with patch("ai._llamar_claude", new=AsyncMock(return_value="```json\n" + json.dumps(datos) + "\n```")):
        pedido_id = await pedidos.intentar_crear_pedido(tel, "whatsapp", _historial_confirmado(), tel)
    assert (await db.obtener_pedido(pedido_id))["total"] == 4500


async def _pedido(entrega: str = "retiro") -> dict:
    tel = _tel()
    pedido_id = await db.crear_pedido(tel, "whatsapp", "Ana Pérez", tel,
                                      [{"producto": "Helado 1 kg", "cantidad": 1, "detalle": "", "precio_unitario": 12000}],
                                      12000, entrega, "", "efectivo", "")
    return await db.obtener_pedido(pedido_id)


async def test_confirmar_avisa_al_cliente_por_whatsapp():
    p = await _pedido()
    with patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)) as mock_wa:
        r = await pedidos.cambiar_estado(p["id"], "confirmado")
    assert r["aviso"] == "enviado"
    assert (await db.obtener_pedido(p["id"]))["estado"] == "confirmado"
    texto = mock_wa.call_args.args[2]
    assert f"#{p['id']}" in texto and "$12.000" in texto and "Ana" in texto
    # el aviso queda en el historial de la conversación
    hist = await db.obtener_historial(p["ig_user_id"])
    assert hist[-1]["content"] == texto


async def test_listo_delivery_avisa_en_camino_y_retiro_avisa_para_retirar():
    delivery = await _pedido("delivery")
    retiro = await _pedido("retiro")
    with patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)) as mock_wa:
        await pedidos.cambiar_estado(delivery["id"], "listo")
        assert "en camino" in mock_wa.call_args.args[2]
        await pedidos.cambiar_estado(retiro["id"], "listo")
        assert "retirar" in mock_wa.call_args.args[2]


async def test_entregado_no_avisa_al_cliente():
    p = await _pedido()
    with patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)) as mock_wa:
        r = await pedidos.cambiar_estado(p["id"], "entregado")
    assert r["aviso"] == ""
    assert mock_wa.called is False


async def test_aviso_fallido_igual_cambia_el_estado():
    p = await _pedido()
    with patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=False)):
        r = await pedidos.cambiar_estado(p["id"], "confirmado")
    assert r["aviso"] == "fallido"
    assert (await db.obtener_pedido(p["id"]))["estado"] == "confirmado"


async def test_estado_invalido_o_pedido_inexistente():
    p = await _pedido()
    with pytest.raises(ValueError):
        await pedidos.cambiar_estado(p["id"], "volando")
    with pytest.raises(ValueError):
        await pedidos.cambiar_estado(999999, "confirmado")


async def test_contexto_de_estado_para_el_prompt():
    p = await _pedido("delivery")
    await db.actualizar_estado_pedido(p["id"], "listo")
    texto = await pedidos.contexto_estado_pedidos(p["ig_user_id"])
    assert f"#{p['id']}" in texto and "En camino" in texto


async def test_resumen_de_ventas_excluye_cancelados():
    a = await _pedido()
    b = await _pedido()
    await db.actualizar_estado_pedido(b["id"], "cancelado")
    hoy = pedidos.hoy_local()
    r = await pedidos.resumen_ventas(hoy, hoy)
    ids = {p["id"] for p in await db.pedidos_en_periodo(hoy, hoy)}
    assert a["id"] in ids and b["id"] not in ids
    assert r["total_vendido"] >= 12000


def test_hora_local_convierte_utc_a_la_zona_del_negocio():
    assert pedidos.hora_local("2026-11-28T00:30:00+00:00") == "27/11 21:30"

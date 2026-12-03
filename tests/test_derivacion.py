"""Derivación del chat a la sucursal cuando el cliente confirma el pedido.

Proceso: el bot toma el pedido → el cliente confirma → el chat pasa a una persona
(bot pausado) que lo prepara → al marcarlo listo / en camino (o con "Devolver al
bot") el bot vuelve a atender.
"""

import uuid
from unittest.mock import AsyncMock, patch

import pytest

import ai
import config
import db
import pedidos

CIERRE = "¡Listo, Ana! Ya registré tu consulta. ¡Gracias por elegir Grido! 🍦"


@pytest.fixture(autouse=True)
def derivacion_activa(monkeypatch):
    monkeypatch.setattr(config, "DERIVAR_AL_CONFIRMAR", True)
    monkeypatch.setattr(config, "MSG_DERIVACION_PEDIDO", "Desde ahora te atiende una persona de la sucursal.")
    monkeypatch.setattr(ai, "PEDIDOS_LOCALES", True)


def _tel() -> str:
    return "549379" + str(uuid.uuid4().int)[:7]


async def _responder(tel: str, texto_bot: str) -> str:
    with patch("ai._llamar_claude", new=AsyncMock(return_value=texto_bot)), \
         patch("pedidos.intentar_crear_pedido", new=AsyncMock(return_value=0)):
        return await ai.generar_respuesta(tel, "Sí, dale", "whatsapp")


async def _pedido(tel: str, estado: str = "nuevo") -> int:
    pedido_id = await db.crear_pedido(tel, "whatsapp", "Ana", tel,
                                      [{"producto": "Helado 1 kg", "cantidad": 1}], 12000,
                                      "delivery", "Belgrano 123", "efectivo", "")
    if estado != "nuevo":
        await db.actualizar_estado_pedido(pedido_id, estado)
    return pedido_id


async def test_al_confirmar_el_cliente_el_chat_se_deriva_y_se_le_avisa():
    tel = _tel()
    respuesta = await _responder(tel, CIERRE)
    assert await db.usuario_pausado(tel)
    assert respuesta.endswith("Desde ahora te atiende una persona de la sucursal.")
    # el aviso queda en el historial que ve el operador
    assert (await db.obtener_historial(tel))[-1]["content"] == respuesta


async def test_sin_cierre_no_se_deriva():
    tel = _tel()
    await _responder(tel, "¿Retirás en la sucursal o te lo enviamos?")
    assert not await db.usuario_pausado(tel)


async def test_con_la_opcion_apagada_no_se_deriva(monkeypatch):
    monkeypatch.setattr(config, "DERIVAR_AL_CONFIRMAR", False)
    tel = _tel()
    respuesta = await _responder(tel, CIERRE)
    assert respuesta == CIERRE
    assert not await db.usuario_pausado(tel)


async def test_pedido_listo_devuelve_el_control_al_bot():
    tel = _tel()
    await db.pausar_usuario(tel)
    pedido_id = await _pedido(tel, "confirmado")
    with patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)):
        r = await pedidos.cambiar_estado(pedido_id, "listo")
    assert r["bot_reanudado"] is True
    assert not await db.usuario_pausado(tel)


async def test_confirmar_en_el_panel_no_devuelve_el_control():
    tel = _tel()
    await db.pausar_usuario(tel)
    pedido_id = await _pedido(tel)
    with patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)):
        r = await pedidos.cambiar_estado(pedido_id, "confirmado")
    assert r["bot_reanudado"] is False
    assert await db.usuario_pausado(tel)


async def test_cancelar_tambien_devuelve_el_control():
    tel = _tel()
    await db.pausar_usuario(tel)
    pedido_id = await _pedido(tel)
    r = await pedidos.cambiar_estado(pedido_id, "cancelado")
    assert r["bot_reanudado"] is True


async def test_sigue_derivado_si_hay_otro_pedido_sin_preparar():
    tel = _tel()
    await db.pausar_usuario(tel)
    primero = await _pedido(tel, "confirmado")
    await _pedido(tel)  # otro pedido nuevo del mismo cliente
    with patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)):
        r = await pedidos.cambiar_estado(primero, "listo")
    assert r["bot_reanudado"] is False
    assert await db.usuario_pausado(tel)


async def test_listado_muestra_chat_derivado_y_si_el_cliente_espera_respuesta():
    tel = _tel()
    pedido_id = await _pedido(tel)
    await db.pausar_usuario(tel)
    await db.guardar_mensaje(tel, "assistant", "Desde ahora te atiende una persona.")
    await db.guardar_mensaje(tel, "user", "¿Le pueden poner cucharitas?")

    p = next(x for x in await db.listar_pedidos(limite=500) if x["id"] == pedido_id)
    assert p["chat_derivado"] is True and p["cliente_espera"] is True

    await db.guardar_mensaje(tel, "assistant", "¡Sí, claro!")
    p = next(x for x in await db.listar_pedidos(limite=500) if x["id"] == pedido_id)
    assert p["cliente_espera"] is False

"""
Tests de los webhooks de Odoo en main.py — red de seguridad para el split en
routers/ (ver plan de reestructuración). Cubren el comportamiento vigente antes
de mover nada, así el split queda verificado sin cambiar respuestas.

Usan el mismo patrón FakeRequest + unittest.mock.patch usado toda la sesión en
scripts de smoke test sueltos (ahora persistido como test real).
"""

import uuid
from unittest.mock import AsyncMock, patch

import db
from routers import dashboard_api, webhooks_odoo


class FakeRequest:
    def __init__(self, payload: dict):
        self._payload = payload

    async def json(self):
        return self._payload


async def _seed_cliente(user_id: str, nombre: str = "", telefono: str = "", canal: str = "whatsapp"):
    await db.marcar_saludado(user_id, canal=canal)
    if nombre or telefono:
        await db.guardar_datos_cliente(user_id, nombre=nombre, telefono=telefono or user_id)


# ─── orden-confirmada ──────────────────────────────────────────────────────────

async def test_orden_confirmada_envia_texto_con_monto():
    payload = {
        "name": "2026-99999",
        "amount_total": 3600,
        "partner_id": {"id": 1, "display_name": "Maria Test", "phone": "5493794000001"},
    }
    with patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)) as mock_texto,          patch("odoo_crm.registrar_nota_orden", new=AsyncMock(return_value=True)):
        resultado = await webhooks_odoo.webhook_orden_confirmada(FakeRequest(payload))

    assert resultado["ok"] is True
    args = mock_texto.call_args.args
    assert args[1] == "5493794000001"
    assert "Maria" in args[2]
    assert "2026-99999" in args[2]
    assert "$3.600" in args[2]


async def test_orden_confirmada_guarda_ultima_orden_del_cliente():
    """Al notificar con éxito, se guarda el order_id como 'orden activa' del
    cliente — así sus mensajes posteriores (ej. el comprobante) se registran
    también en el chatter de esa orden, no solo en el del contacto."""
    payload = {
        "id": 555999,
        "name": "2026-55555",
        "amount_total": 1200,
        "access_url": "/my/orders/555999",
        "partner_id": {"id": 9, "display_name": "Carla Ruiz", "phone": "5493794000009"},
    }
    with patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)), \
         patch("odoo_crm.registrar_nota_orden", new=AsyncMock(return_value=True)):
        resultado = await webhooks_odoo.webhook_orden_confirmada(FakeRequest(payload))

    assert resultado["ok"] is True
    orden_activa = await db.obtener_ultima_orden("5493794000009")
    assert orden_activa == 555999


async def test_orden_confirmada_resuelve_partner_id_faltante_por_rpc():
    """Si el payload no trae partner_id, se busca la orden completa por RPC y de
    ahí se saca el cliente — cubre el bug real donde el cliente existía en Odoo
    pero el webhook no lo mandaba."""
    payload = {"_model": "sale.order", "id": 555, "display_name": "2026-88888"}
    orden_fake = {
        "id": 555, "name": "2026-88888", "amount_total": 5000,
        "access_url": "/my/orders/555", "partner_id": [42, "Cliente Nuevo"],
    }
    with patch("odoo_crm.buscar_orden_por_id", new=AsyncMock(return_value=orden_fake)), \
         patch("odoo_crm.obtener_telefono_partner", new=AsyncMock(return_value="5493794999999")), \
         patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)) as mock_envio, \
         patch("odoo_crm.registrar_nota_orden", new=AsyncMock(return_value=True)):
        resultado = await webhooks_odoo.webhook_orden_confirmada(FakeRequest(payload))

    assert resultado["ok"] is True
    assert resultado["telefono"] == "5493794999999"
    args = mock_envio.call_args.args
    assert args[1] == "5493794999999"


async def test_orden_confirmada_sin_telefono_no_envia_y_avisa_en_odoo():
    """Sin partner_id y sin datos para resolverlo por RPC, no hay teléfono — el
    webhook debe devolver ok=False y, como sí hay order_id, avisar en el chatter."""
    payload = {"_model": "sale.order", "id": 777, "name": "2026-77777", "amount_total": 1000}
    with patch("odoo_crm.buscar_orden_por_id", new=AsyncMock(return_value=None)), \
         patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)) as mock_envio, \
         patch("odoo_crm.registrar_nota_orden", new=AsyncMock(return_value=True)) as mock_nota:
        resultado = await webhooks_odoo.webhook_orden_confirmada(FakeRequest(payload))

    assert resultado["ok"] is False
    assert mock_envio.called is False
    assert mock_nota.called is True
    assert "no tiene teléfono" in mock_nota.call_args.args[1]


# ─── trabajo-listo (genérico, texto libre) ─────────────────────────────────────

async def test_trabajo_listo_generico_envia_texto_libre():
    payload = {
        "sale_order_id": {"id": 10, "name": "2026-11111"},
        "partner_id": {"id": 2, "display_name": "Juan Perez", "phone": "5493794000002"},
    }
    with patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)) as mock_texto, \
         patch("whatsapp.enviar_plantilla", new=AsyncMock(return_value=True)) as mock_plantilla, \
         patch("odoo_crm.registrar_nota_orden", new=AsyncMock(return_value=True)):
        resultado = await webhooks_odoo.webhook_trabajo_listo(FakeRequest(payload))

    assert resultado["ok"] is True
    assert mock_plantilla.called is False
    assert mock_texto.called is True
    assert mock_texto.call_args.args[1] == "5493794000002"


async def test_trabajo_listo_sale_order_id_como_int_plano():
    """La acción nativa "Enviar webhook" de Odoo manda los many2one como id
    plano cuando el campo no se expande — se resuelve igual por RPC."""
    payload = {"id": 26852, "partner_id": False, "sale_order_id": 193448, "sale_order_state": "sale"}
    orden_fake = {"id": 193448, "name": "2026-12188", "partner_id": [38934, "maria prueba test"]}
    with patch("odoo_crm.buscar_orden_por_id", new=AsyncMock(return_value=orden_fake)), \
         patch("odoo_crm.obtener_telefono_partner", new=AsyncMock(return_value="543794579133")), \
         patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)) as mock_envio, \
         patch("odoo_crm.registrar_nota_orden", new=AsyncMock(return_value=True)):
        resultado = await webhooks_odoo.webhook_trabajo_listo(FakeRequest(payload))

    assert resultado["ok"] is True
    assert resultado["telefono"] == "543794579133"
    assert resultado["orden"] == "2026-12188"
    assert mock_envio.called is True


# ─── /responder — enrutamiento WhatsApp vs Instagram ───────────────────────────

async def test_responder_usa_whatsapp_por_defecto():
    await _seed_cliente("5493794000006", telefono="5493794000006", canal="whatsapp")
    body = {"user_id": "5493794000006", "mensaje": "hola"}
    with patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)) as mock_wa, \
         patch("instagram.enviar_mensaje", new=AsyncMock(return_value=True)) as mock_ig:
        resultado = await dashboard_api.responder_whatsapp(FakeRequest(body))

    assert resultado == {"ok": True}
    assert mock_wa.called is True
    assert mock_ig.called is False


async def test_responder_usa_instagram_si_el_cliente_es_de_ese_canal():
    await _seed_cliente("ig_test_user_1", nombre="Cliente IG", canal="instagram")
    body = {"user_id": "ig_test_user_1", "mensaje": "hola"}
    with patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)) as mock_wa, \
         patch("instagram.enviar_mensaje", new=AsyncMock(return_value=True)) as mock_ig:
        resultado = await dashboard_api.responder_whatsapp(FakeRequest(body))

    assert resultado == {"ok": True}
    assert mock_ig.called is True
    assert mock_wa.called is False


async def test_responder_respeta_canal_explicito_del_body():
    body = {"user_id": "5493794000007", "mensaje": "hola", "canal": "instagram"}
    with patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)) as mock_wa, \
         patch("instagram.enviar_mensaje", new=AsyncMock(return_value=True)) as mock_ig:
        resultado = await dashboard_api.responder_whatsapp(FakeRequest(body))

    assert resultado == {"ok": True}
    assert mock_ig.called is True
    assert mock_wa.called is False


# ─── teléfono de Odoo sin el 9 vs id de Meta con el 9 ─────────────────────────
# Caso real de producción: Odoo tiene "543704305889" y el cliente escribe desde
# "5493704305889". La orden notificada tiene que quedar en el mismo usuario que
# después escribe, para que sus mensajes lleguen al chatter de la orden.

async def test_trabajo_listo_guarda_orden_en_el_id_de_whatsapp_con_9():
    sufijo = str(uuid.uuid4().int)[:10]
    payload = {"id": 26853, "partner_id": False, "sale_order_id": 193449}
    orden_fake = {"id": 193449, "name": "2026-12189",
                  "partner_id": [38935, "Cliente Sin Nueve"]}
    with patch("odoo_crm.buscar_orden_por_id", new=AsyncMock(return_value=orden_fake)), \
         patch("odoo_crm.obtener_telefono_partner", new=AsyncMock(return_value="54" + sufijo)), \
         patch("whatsapp.enviar_mensaje", new=AsyncMock(return_value=True)), \
         patch("odoo_crm.registrar_nota_orden", new=AsyncMock(return_value=True)):
        resultado = await webhooks_odoo.webhook_trabajo_listo(FakeRequest(payload))

    assert resultado["ok"] is True
    assert await db.obtener_ultima_orden("549" + sufijo) == 193449
    assert await db.obtener_ultima_orden_nro("549" + sufijo) == "2026-12189"


async def test_ultima_orden_guardada_sin_9_se_encuentra_desde_id_con_9():
    """Filas que quedaron guardadas antes del fix (usuario "54XXXXXXXXXX")."""
    sufijo = str(uuid.uuid4().int)[:10]
    await db.actualizar_ultima_orden("54" + sufijo, 777, "2026-00777")
    assert await db.obtener_ultima_orden("549" + sufijo) == 777
    assert await db.obtener_ultima_orden_nro("549" + sufijo) == "2026-00777"

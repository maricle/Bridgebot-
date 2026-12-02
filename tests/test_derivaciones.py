"""
Derivación a operador: el bot marca [DERIVAR: motivo], el marcador no llega al
cliente, el chat queda pausado, se abre una derivación (sin duplicar) y en
segundo plano se genera el resumen y el lead. Cubre también las acciones del
tab Derivados del dashboard.
"""

import asyncio
import uuid
from unittest.mock import AsyncMock, patch

import ai
import config
import db
from routers import dashboard_api


class FakeRequest:
    def __init__(self, payload: dict):
        self._payload = payload

    async def json(self):
        return self._payload


def _tel() -> str:
    return "549379" + str(uuid.uuid4().int)[:7]


async def _esperar_tareas(previas: set):
    """Espera solo las tareas que lanzó este test (no las de tests anteriores)."""
    tareas = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and t not in previas]
    if tareas:
        await asyncio.wait(tareas, timeout=5)


# ─── marcador ──────────────────────────────────────────────────────────────────

def test_extraer_derivacion_quita_el_marcador():
    texto, motivo = ai._extraer_derivacion("Te paso con una persona del equipo.\n[DERIVAR: a_medida]")
    assert texto == "Te paso con una persona del equipo."
    assert motivo == "a_medida"


def test_extraer_derivacion_motivo_desconocido_es_otro():
    _, motivo = ai._extraer_derivacion("Ok [derivar: cualquier cosa]")
    assert motivo == "otro"


def test_extraer_derivacion_sin_motivo_es_otro():
    texto, motivo = ai._extraer_derivacion("Ya te comunico. [DERIVAR]")
    assert (texto, motivo) == ("Ya te comunico.", "otro")


def test_extraer_derivacion_sin_marcador():
    assert ai._extraer_derivacion("¿Qué medidas necesitás?") == ("¿Qué medidas necesitás?", None)


# ─── flujo completo en generar_respuesta ──────────────────────────────────────

async def test_derivacion_pausa_el_chat_y_no_manda_el_marcador():
    tel = _tel()
    previas = set(asyncio.all_tasks())
    respuesta_claude = "Perfecto, te paso con una persona del equipo para cotizarlo.\n[DERIVAR: a_medida]"
    with patch("ai._llamar_claude", new=AsyncMock(side_effect=[respuesta_claude, "Quiere 10 piezas caladas."])), \
         patch("odoo_crm.crear_lead", new=AsyncMock(return_value=321)) as mock_lead:
        respuesta = await ai.generar_respuesta(tel, "necesito 10 piezas de corte cnc", canal="whatsapp")
        await _esperar_tareas(previas)

    assert respuesta == "Perfecto, te paso con una persona del equipo para cotizarlo."
    assert "[DERIVAR" not in respuesta
    assert await db.usuario_pausado(tel) is True

    derivacion = await db.derivacion_abierta(tel)
    assert derivacion["motivo"] == "a_medida"
    assert derivacion["estado"] == "pendiente"
    assert derivacion["resumen"] == "Quiere 10 piezas caladas."
    assert derivacion["odoo_lead_id"] == 321
    assert "Derivado a operador" in mock_lead.call_args.args[2]

    historial = await db.obtener_historial(tel)
    assert all("[DERIVAR" not in m["content"] for m in historial)


async def test_marcador_solo_usa_mensaje_por_defecto():
    tel = _tel()
    previas = set(asyncio.all_tasks())
    with patch("ai._llamar_claude", new=AsyncMock(side_effect=["[DERIVAR: pide_persona]", "Pide una persona."])), \
         patch("odoo_crm.crear_lead", new=AsyncMock(return_value=0)):
        respuesta = await ai.generar_respuesta(tel, "quiero hablar con alguien", canal="whatsapp")
        await _esperar_tareas(previas)
    assert respuesta == ai.MENSAJE_DERIVACION_DEFAULT


async def test_no_duplica_derivacion_abierta():
    tel = _tel()
    primero, nueva = await db.crear_derivacion(tel, "whatsapp", "reclamo")
    segundo, nueva2 = await db.crear_derivacion(tel, "whatsapp", "otro")
    assert nueva is True and nueva2 is False
    assert primero == segundo


async def test_sin_marcador_no_deriva():
    tel = _tel()
    with patch("ai._llamar_claude", new=AsyncMock(return_value="¿Qué medidas necesitás?")), \
         patch("ai._intentar_crear_lead", new=AsyncMock()):
        await ai.generar_respuesta(tel, "quiero un laqueado", canal="whatsapp")
    assert await db.derivacion_abierta(tel) is None
    assert await db.usuario_pausado(tel) is False


# ─── prompt ────────────────────────────────────────────────────────────────────

def test_prompt_incluye_instrucciones_de_derivacion():
    prompt = config.get_system_prompt(canal="whatsapp")
    assert "[DERIVAR: motivo]" in prompt
    assert "Fecha y hora actual" in prompt


def test_prompt_nombra_las_areas_a_derivar():
    area = {"id": "x_medida", "nombre": "Muebles a medida de prueba", "keywords": ["zzz"], "derivar": True}
    with patch.dict(config._AREAS, {"x_medida": area}):
        prompt = config.get_system_prompt(canal="whatsapp")
    assert "Muebles a medida de prueba" in prompt


# ─── dashboard ─────────────────────────────────────────────────────────────────

async def test_tomar_y_resolver_devolviendo_al_bot():
    tel = _tel()
    deriv_id, _ = await db.crear_derivacion(tel, "whatsapp", "reclamo")

    await dashboard_api.tomar_derivacion_endpoint(deriv_id, FakeRequest({"operador": "Adrian"}))
    d = await db.obtener_derivacion(deriv_id)
    assert (d["estado"], d["tomado_por"]) == ("en_atencion", "Adrian")

    resultado = await dashboard_api.resolver_derivacion_endpoint(
        deriv_id, FakeRequest({"operador": "Adrian", "devolver_al_bot": True}))
    assert resultado["bot_reanudado"] is True
    assert (await db.obtener_derivacion(deriv_id))["estado"] == "resuelta"
    assert await db.usuario_pausado(tel) is False


async def test_resolver_sin_devolver_deja_el_bot_pausado():
    tel = _tel()
    deriv_id, _ = await db.crear_derivacion(tel, "whatsapp", "sin_informacion")
    await dashboard_api.resolver_derivacion_endpoint(
        deriv_id, FakeRequest({"operador": "Adrian", "devolver_al_bot": False}))
    assert (await db.obtener_derivacion(deriv_id))["estado"] == "resuelta"
    assert await db.usuario_pausado(tel) is True


async def test_reanudar_desde_conversaciones_resuelve_la_derivacion():
    tel = _tel()
    deriv_id, _ = await db.crear_derivacion(tel, "whatsapp", "no_avanza")
    await dashboard_api.reanudar_usuario_endpoint(tel)
    assert (await db.obtener_derivacion(deriv_id))["estado"] == "resuelta"
    assert await db.derivacion_abierta(tel) is None


async def test_listado_y_contador_de_pendientes():
    tel = _tel()
    antes = (await dashboard_api.derivaciones_pendientes())["pendientes"]
    deriv_id, _ = await db.crear_derivacion(tel, "instagram", "pide_persona")
    assert (await dashboard_api.derivaciones_pendientes())["pendientes"] == antes + 1

    data = await dashboard_api.derivaciones(estado="pendiente")
    fila = next(d for d in data["derivaciones"] if d["id"] == deriv_id)
    assert fila["motivo_texto"] == "Pidió hablar con una persona"


async def test_tomar_derivacion_resuelta_da_404():
    import pytest
    from fastapi import HTTPException
    tel = _tel()
    deriv_id, _ = await db.crear_derivacion(tel, "whatsapp", "otro")
    await db.resolver_derivacion(deriv_id, devolver_al_bot=True)
    with pytest.raises(HTTPException) as exc:
        await dashboard_api.tomar_derivacion_endpoint(deriv_id, FakeRequest({"operador": "Adrian"}))
    assert exc.value.status_code == 404

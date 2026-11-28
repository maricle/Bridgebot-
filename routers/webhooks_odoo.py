"""Webhooks disparados desde Odoo — notificaciones de WhatsApp al cliente
cuando se confirma una orden o un trabajo queda listo para retirar."""

import logging

import httpx
from fastapi import APIRouter, HTTPException, Request

import odoo_crm
import whatsapp
from auth import verificar_api_key
from config import WA_MSG_ORDEN_CONFIRMADA, WA_MSG_TRABAJO_LISTO
from db import (actualizar_ultima_orden, buscar_cliente_odoo_por_id,
                guardar_mensaje, obtener_canonical_id_wa)
from utils import solo_digitos

log = logging.getLogger(__name__)
router = APIRouter()


def _formatear_monto(valor) -> str:
    try:
        return f"${float(valor):,.0f}".replace(",", ".")
    except (TypeError, ValueError):
        return ""


async def _extraer_cliente(payload: dict) -> tuple[str, str]:
    """Extrae (telefono, nombre) del payload de Odoo. Busca en sync local si no viene el teléfono.

    partner_id puede venir como dict ({"id", "display_name", ...}), como [id, "Nombre"]
    (formato estándar de Odoo para campos many2one) o como escalar (solo el id)."""
    partner_raw = payload.get("partner_id")

    partner_id = None
    nombre = ""
    if isinstance(partner_raw, dict):
        partner_id = partner_raw.get("id")
        nombre = partner_raw.get("display_name") or ""
    elif isinstance(partner_raw, (list, tuple)) and partner_raw:
        partner_id = partner_raw[0]
        nombre = partner_raw[1] if len(partner_raw) > 1 else ""
    elif isinstance(partner_raw, (int, str)):
        partner_id = partner_raw

    telefono = (
        payload.get("partner_phone")
        or payload.get("partner_mobile")
        or payload.get("telefono")
        or (partner_raw.get("phone")   if isinstance(partner_raw, dict) else None)
        or (partner_raw.get("mobile")  if isinstance(partner_raw, dict) else None)
        or ""
    )
    telefono = solo_digitos(telefono)

    if not telefono and partner_id:
        cliente = await buscar_cliente_odoo_por_id(int(partner_id))
        if cliente:
            telefono = solo_digitos(cliente.get("telefono") or "")
            nombre   = nombre or cliente.get("nombre") or ""

    # Último recurso: la sync local puede estar desactualizada o no tener el
    # partner — buscamos el teléfono directo en Odoo por RPC.
    if not telefono and partner_id:
        telefono = await odoo_crm.obtener_telefono_partner(int(partner_id))

    return telefono, nombre


def _resolver_order_id(payload: dict) -> int | None:
    """Resuelve el id real de la sale.order para dejar la nota en el registro correcto.

    Si el payload es directamente una sale.order, es su "id". Si es una
    project.task (caso de "trabajo listo"), se toma de sale_order_id — que
    puede venir como dict, [id, "nombre"], como id plano (así lo manda la
    acción "Enviar webhook" nativa de Odoo cuando el campo seleccionado es
    el many2one directo, sin expandirlo) o ausente."""
    if payload.get("_model") == "sale.order" and payload.get("id"):
        return int(payload["id"])
    sale_order = payload.get("sale_order_id")
    if isinstance(sale_order, dict) and sale_order.get("id"):
        return int(sale_order["id"])
    if isinstance(sale_order, (list, tuple)) and sale_order:
        return int(sale_order[0])
    if isinstance(sale_order, int) and not isinstance(sale_order, bool):
        return sale_order
    return None


async def _completar_desde_odoo(
    payload: dict, order_id: int | None, nro_orden: str, monto=None, access_url: str = "",
    necesita_monto: bool = False, necesita_access_url: bool = False, necesita_saldo: bool = False,
) -> tuple[str, object, str, float | None]:
    """Completa nro_orden/monto/access_url/saldo (y el partner_id del payload,
    in-place) buscando la orden por RPC si falta algo — el selector de campos
    del Webhook nativo de Odoo es limitado y no siempre trae todo lo necesario.
    El saldo (campo ODOO_CAMPO_SALDO) en particular NUNCA viene en el payload: vive en
    la sale.order, no en la project.task que dispara el webhook de "trabajo
    listo", así que si se pide (necesita_saldo) siempre se busca por RPC."""
    falta = (not nro_orden or nro_orden == "—" or not payload.get("partner_id")
             or (necesita_monto and monto is None)
             or (necesita_access_url and not access_url)
             or necesita_saldo)
    saldo = None
    if falta and order_id:
        orden = await odoo_crm.buscar_orden_por_id(order_id)
        if orden:
            if not nro_orden or nro_orden == "—":
                nro_orden = orden.get("name") or "—"
            if necesita_monto and monto is None:
                monto = orden.get("amount_total")
            if necesita_access_url and not access_url:
                access_url = orden.get("access_url") or ""
            if necesita_saldo:
                from config import ODOO_CAMPO_SALDO
                saldo = orden.get(ODOO_CAMPO_SALDO) if ODOO_CAMPO_SALDO else orden.get("amount_total")
            if not payload.get("partner_id") and orden.get("partner_id"):
                payload["partner_id"] = orden["partner_id"]
    return nro_orden, monto, access_url, saldo


async def _enviar_notificacion_wa(telefono: str, mensaje: str, nro_orden: str,
                                   odoo_model: str = "", odoo_id: int = 0):
    async with httpx.AsyncClient() as client:
        ok = await whatsapp.enviar_mensaje(client, telefono, mensaje)
    if not ok:
        raise HTTPException(status_code=502, detail="Error enviando mensaje por WhatsApp")
    canonical = await obtener_canonical_id_wa(telefono)
    await guardar_mensaje(canonical, "assistant", f"[Odoo] {mensaje}")
    log.info("Odoo → WA enviado a %s | orden: %s", telefono, nro_orden)

    if odoo_model and odoo_id:
        await odoo_crm.registrar_nota(odoo_model, odoo_id, f"WhatsApp enviado al cliente:\n{mensaje}")


async def _notificar_orden(
    telefono: str, mensaje: str, order_id: int | None, nota_exito: str,
    plantilla: tuple[str, str, list[str]] | None = None, nro_orden: str = "",
) -> bool:
    """Envía el WA y deja constancia en el chatter de la orden (éxito o motivo del fallo).

    Si se pasa `plantilla` (nombre, idioma, parametros) se envía como mensaje de
    plantilla de Meta en vez de texto libre — necesario fuera de la ventana de 24hs.

    Nunca lanza — el webhook de Odoo siempre debe recibir 200, de lo contrario
    Odoo reintenta el envío y se duplican los mensajes al cliente."""
    if not telefono:
        log.warning("Sin teléfono registrado — no se envía WhatsApp (orden id=%s)", order_id)
        if order_id:
            await odoo_crm.registrar_nota_orden(
                order_id,
                "⚠️ No se pudo enviar WhatsApp: el cliente no tiene teléfono registrado en Odoo.",
            )
        return False

    enviado = False
    try:
        async with httpx.AsyncClient() as client:
            if plantilla:
                nombre_plantilla, idioma, parametros = plantilla
                enviado = await whatsapp.enviar_plantilla(client, telefono, nombre_plantilla, idioma, parametros)
            else:
                enviado = await whatsapp.enviar_mensaje(client, telefono, mensaje)
    except Exception as e:
        log.error("Error enviando WhatsApp a %s: %s", telefono, e)

    if enviado:
        canonical = await obtener_canonical_id_wa(telefono)
        await guardar_mensaje(canonical, "assistant", f"[Odoo] {mensaje}")
        log.info("Odoo → WA enviado a %s", telefono)
        if order_id:
            await odoo_crm.registrar_nota_orden(order_id, nota_exito)
            # Deja constancia de la orden activa del cliente para que sus mensajes
            # posteriores (ej. comprobante de pago) también se registren en el
            # chatter de esta orden, no solo en el del contacto.
            await actualizar_ultima_orden(canonical, order_id, nro_orden)
    else:
        log.error("No se pudo enviar WhatsApp a %s", telefono)
        if order_id:
            await odoo_crm.registrar_nota_orden(
                order_id,
                "⚠️ No se pudo enviar WhatsApp: error al enviar el mensaje por WhatsApp.",
            )

    return enviado


@router.post("/odoo/webhook")
async def webhook_odoo(request: Request):
    """Endpoint genérico — mantiene compatibilidad con la configuración anterior."""
    await verificar_api_key(request)
    payload = await request.json()
    log.info("Odoo webhook (genérico) payload: %s", payload)
    nro_orden = payload.get("name") or payload.get("display_name") or "—"
    telefono, nombre = await _extraer_cliente(payload)
    if not telefono:
        return {"ok": False, "detalle": f"Sin teléfono para orden {nro_orden}"}
    nombre_corto = nombre.split()[0] if nombre else "te"
    mensaje = payload.get("mensaje") or WA_MSG_TRABAJO_LISTO.format(nombre=nombre_corto, nro_orden=nro_orden)
    await _enviar_notificacion_wa(
        telefono, mensaje, nro_orden,
        odoo_model=str(payload.get("_model") or ""),
        odoo_id=int(payload["id"]) if payload.get("id") else 0,
    )
    return {"ok": True, "telefono": telefono, "orden": nro_orden}


@router.get("/whatsapp/plantillas")
async def whatsapp_plantillas(request: Request):
    """Debug: lista las plantillas de WhatsApp aprobadas en Meta para esta cuenta."""
    await verificar_api_key(request)
    async with httpx.AsyncClient() as client:
        return await whatsapp.obtener_plantillas(client)


@router.post("/odoo/webhook/orden-confirmada")
async def webhook_orden_confirmada(request: Request):
    """Dispara cuando se confirma una orden de venta (sale.order state=sale)."""
    await verificar_api_key(request)
    payload = await request.json()
    log.info("Odoo webhook orden-confirmada payload: %s", payload)

    order_id = _resolver_order_id(payload) or (int(payload["id"]) if payload.get("id") else None)
    nro_orden = payload.get("name") or payload.get("nro_orden") or "—"
    monto = payload.get("amount_total")
    access_url = payload.get("access_url") or ""

    nro_orden, monto, access_url, _ = await _completar_desde_odoo(
        payload, order_id, nro_orden, monto, access_url,
        necesita_monto=True, necesita_access_url=True,
    )

    import config as cfg
    monto_fmt = _formatear_monto(monto)
    moneda_simbolo, monto_numero = (monto_fmt[0], monto_fmt[1:]) if monto_fmt else ("$", "—")
    telefono, nombre = await _extraer_cliente(payload)
    nombre_corto = nombre.split()[0] if nombre else "te"
    empresa = cfg.NOMBRE_NEGOCIO
    mensaje = WA_MSG_ORDEN_CONFIRMADA.format(
        nombre=nombre_corto, nro_orden=nro_orden, monto=monto_fmt or "—", empresa=empresa,
        direccion=cfg.DIRECCION_NEGOCIO, alias=cfg.ALIAS_TRANSFERENCIA,
        datos_pago=cfg.datos_pago(cfg.ALIAS_TRANSFERENCIA, "Enviar comprobante de la seña por favor."),
    )

    nombre_plantilla = cfg.WA_PLANTILLA_ORDEN_CONFIRMADA
    enviado = await _notificar_orden(
        telefono, mensaje, order_id,
        nota_exito=_nota_exito(nombre_plantilla, mensaje),
        plantilla=(
            (nombre_plantilla, cfg.WA_PLANTILLA_IDIOMA,
             [nombre_corto, nro_orden, empresa, moneda_simbolo, monto_numero])
            if nombre_plantilla else None
        ),
        nro_orden=nro_orden if nro_orden != "—" else "",
    )
    return {"ok": enviado, "telefono": telefono, "orden": nro_orden}


@router.post("/odoo/webhook/trabajo-listo")
async def webhook_trabajo_listo(request: Request):
    """Dispara cuando la tarea asociada a la orden pasa a estado 'listo'."""
    await verificar_api_key(request)
    payload = await request.json()
    log.info("Odoo webhook trabajo-listo payload: %s", payload)

    # La tarea puede traer el nro de orden en sale_order_id.name o nro_orden
    sale_order = payload.get("sale_order_id")
    nro_orden = (
        payload.get("nro_orden")
        or payload.get("name")
        or (sale_order.get("name") if isinstance(sale_order, dict) else None)
    )

    order_id = _resolver_order_id(payload)
    nro_orden, _, _, _ = await _completar_desde_odoo(payload, order_id, nro_orden or "—")

    telefono, nombre = await _extraer_cliente(payload)
    nombre_corto = nombre.split()[0] if nombre else "te"
    mensaje = WA_MSG_TRABAJO_LISTO.format(nombre=nombre_corto, nro_orden=nro_orden)

    enviado = await _notificar_orden(
        telefono, mensaje, order_id,
        nota_exito="✅ Cliente notificado: trabajo listo",
        nro_orden=nro_orden if nro_orden != "—" else "",
    )
    return {"ok": enviado, "telefono": telefono, "orden": nro_orden}


def _nota_exito(nombre_plantilla: str, mensaje: str) -> str:
    detalle = f" (plantilla {nombre_plantilla})" if nombre_plantilla else ""
    return f"✅ WhatsApp enviado al cliente{detalle}:\n{mensaje}"


@router.post("/odoo/webhook/trabajo-listo-{sucursal_id}")
async def webhook_trabajo_listo_sucursal(sucursal_id: str, request: Request):
    """Trabajo listo para retirar en una sucursal configurada en SUCURSALES
    (ej. /odoo/webhook/trabajo-listo-centro). Cada sucursal tiene su propia
    dirección, alias de cobro y, opcionalmente, plantilla de Meta."""
    await verificar_api_key(request)
    payload = await request.json()
    log.info("Odoo webhook trabajo-listo (%s) payload: %s", sucursal_id, payload)

    import config as cfg
    sucursal = cfg.obtener_sucursal(sucursal_id)
    if not sucursal:
        # 200 igual: si no, Odoo reintenta el webhook indefinidamente.
        log.error("Sucursal '%s' no configurada en SUCURSALES — no se envía WhatsApp", sucursal_id)
        order_id = _resolver_order_id(payload)
        if order_id:
            await odoo_crm.registrar_nota_orden(
                order_id,
                f"⚠️ No se pudo enviar WhatsApp: la sucursal '{sucursal_id}' no está configurada en BridgeBot.",
            )
        return {"ok": False, "detalle": f"Sucursal '{sucursal_id}' no configurada"}

    alias = sucursal.get("alias") or cfg.ALIAS_TRANSFERENCIA
    return await _procesar_trabajo_listo_sucursal(
        payload,
        nombre_plantilla=sucursal.get("plantilla_wa") or "",
        idioma=sucursal.get("idioma") or cfg.WA_PLANTILLA_IDIOMA,
        direccion=sucursal.get("direccion") or cfg.DIRECCION_NEGOCIO,
        alias=alias,
    )


async def _procesar_trabajo_listo_sucursal(
    payload: dict, nombre_plantilla: str, idioma: str, direccion: str, alias: str,
) -> dict:
    import config as cfg

    sale_order = payload.get("sale_order_id")
    nro_orden = (
        payload.get("nro_orden")
        or payload.get("name")
        or (sale_order.get("name") if isinstance(sale_order, dict) else None)
    )
    order_id = _resolver_order_id(payload)

    # El saldo (ODOO_CAMPO_SALDO, o amount_total si no está configurado) vive en
    # sale.order — la project.task que dispara este webhook no lo trae nunca,
    # así que siempre se busca por RPC.
    nro_orden, _, _, saldo = await _completar_desde_odoo(
        payload, order_id, nro_orden or "—", necesita_saldo=True,
    )
    monto_fmt = _formatear_monto(saldo)
    moneda_simbolo, monto_numero = (monto_fmt[0], monto_fmt[1:]) if monto_fmt else ("$", "—")

    telefono, nombre = await _extraer_cliente(payload)
    nombre_corto = nombre.split()[0] if nombre else "te"

    mensaje = cfg.WA_MSG_TRABAJO_LISTO_SUCURSAL.format(
        nombre=nombre_corto, nro_orden=nro_orden, direccion=direccion,
        monto=f"{moneda_simbolo}{monto_numero}", empresa=cfg.NOMBRE_NEGOCIO,
        alias=alias, datos_pago=cfg.datos_pago(alias),
    )

    # Parámetros de la plantilla de Meta, en orden: nombre, nro_orden, monto, símbolo.
    enviado = await _notificar_orden(
        telefono, mensaje, order_id,
        nota_exito=_nota_exito(nombre_plantilla, mensaje),
        plantilla=(
            (nombre_plantilla, idioma, [nombre_corto, nro_orden, monto_numero, moneda_simbolo])
            if nombre_plantilla else None
        ),
        nro_orden=nro_orden if nro_orden != "—" else "",
    )
    return {"ok": enviado, "telefono": telefono, "orden": nro_orden}


@router.post("/odoo/enviar")
async def enviar_desde_odoo(request: Request):
    """Recibe llamadas desde Odoo para enviar mensajes por WhatsApp."""
    await verificar_api_key(request)

    body = await request.json()
    telefono  = solo_digitos(body.get("telefono", ""))
    nro_orden = body.get("nro_orden", "").strip()
    mensaje   = body.get("mensaje", "").strip()

    if not telefono:
        raise HTTPException(status_code=400, detail="telefono es requerido")
    if not mensaje and not nro_orden:
        raise HTTPException(status_code=400, detail="mensaje o nro_orden es requerido")

    if not mensaje:
        mensaje = f"Hola 👋 Te informamos que tu pedido *#{nro_orden}* ya está listo. ¡Gracias por elegirnos!"

    async with httpx.AsyncClient() as client:
        ok = await whatsapp.enviar_mensaje(client, telefono, mensaje)
    if not ok:
        raise HTTPException(status_code=502, detail="Error enviando mensaje por WhatsApp")

    canonical = await obtener_canonical_id_wa(telefono)
    await guardar_mensaje(canonical, "assistant", f"[Odoo] {mensaje}")
    log.info("Odoo → WA enviado a %s | orden: %s", telefono, nro_orden or "—")
    return {"ok": True, "telefono": telefono}

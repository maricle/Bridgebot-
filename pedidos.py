"""Gestión de pedidos propia de BridgeBot, para negocios sin Odoo (PEDIDOS_LOCALES).

Flujo:
1. Cuando el bot cierra la venta (manda la frase "ya registré tu consulta"),
   Claude extrae el pedido estructurado de la conversación y se guarda en la
   tabla `pedidos` con estado "nuevo".
2. La sucursal lo gestiona desde la pestaña Pedidos del /dashboard:
   nuevo → confirmado → listo (para retirar / en camino) → entregado, o cancelado.
3. Al pasar a "confirmado" y a "listo" se le avisa al cliente por su canal.
4. Al confirmar se descuenta el stock de los productos vinculados (catalogo.py);
   si después se cancela, el stock vuelve.
"""

import json
import logging
from collections import Counter

import httpx

import instagram
import whatsapp
from db import (ESTADOS_PEDIDO, actualizar_estado_pedido, crear_pedido,
                descontar_stock_pedido, guardar_mensaje, obtener_canonical_id,
                obtener_datos_cliente, obtener_pedido, pedido_reciente,
                pedidos_de_usuario, pedidos_en_periodo, reanudar_usuario,
                reponer_stock_pedido, tiene_otro_pedido_sin_preparar, usuario_pausado)

log = logging.getLogger(__name__)

EXTRACCION_PEDIDO_PROMPT = """
Analizá esta conversación de venta y extraé el pedido que el cliente confirmó.
Respondé SOLO con un JSON válido con este formato exacto (sin explicaciones):
{
  "tiene_pedido": true/false,
  "nombre": "nombre del cliente o null",
  "telefono": "teléfono o WhatsApp del cliente o null",
  "items": [
    {"producto_id": 0, "producto": "ej. Helado 1 kg", "cantidad": 1, "detalle": "sabores u otras aclaraciones, o vacío", "precio_unitario": 0}
  ],
  "total": 0,
  "entrega": "retiro" o "delivery",
  "direccion": "dirección de entrega si es delivery, o vacío",
  "forma_pago": "efectivo / transferencia / tarjeta / etc., o vacío",
  "notas": "cualquier otra aclaración del pedido (horario, referencias), o vacío"
}

"tiene_pedido" es true SOLO si el cliente confirmó explícitamente el pedido
después de que el bot le mostró un resumen ("sí", "dale", "confirmo", "correcto").

Precios: usá SOLO los precios que el bot informó en la conversación. Si un
precio no se informó, poné 0 — nunca lo inventes. "total" es el total que el bot
informó; si no informó ninguno, la suma de cantidad × precio_unitario.

Si se incluye un [Catálogo], "producto_id" es el id del producto del catálogo que
corresponde a cada item (0 si ninguno corresponde) y "producto" su nombre tal
cual figura ahí.

Si hay datos conocidos marcados con [Nombre conocido] o [Teléfono conocido],
usarlos salvo que el cliente haya dado datos distintos en la conversación.
"""

_ETIQUETAS_ESTADO = {
    "nuevo": "Nuevo",
    "confirmado": "Confirmado",
    "listo": "Listo",
    "entregado": "Entregado",
    "cancelado": "Cancelado",
}


def etiqueta_estado(estado: str, entrega: str = "retiro") -> str:
    if estado == "listo":
        return "En camino" if entrega == "delivery" else "Listo para retirar"
    return _ETIQUETAS_ESTADO.get(estado, estado)


def hoy_local():
    """Fecha de hoy en la zona horaria del negocio (el servidor corre en UTC)."""
    import datetime
    from zoneinfo import ZoneInfo

    from config import ZONA_HORARIA
    return datetime.datetime.now(ZoneInfo(ZONA_HORARIA)).date()


def hora_local(iso: str) -> str:
    """'2026-11-27T23:58:00+00:00' → '27/11 20:58' en la zona horaria del negocio."""
    import datetime
    from zoneinfo import ZoneInfo

    from config import ZONA_HORARIA
    try:
        return datetime.datetime.fromisoformat(iso).astimezone(ZoneInfo(ZONA_HORARIA)).strftime("%d/%m %H:%M")
    except (TypeError, ValueError):
        return (iso or "")[:16]


def formatear_monto(valor) -> str:
    try:
        return f"${float(valor):,.0f}".replace(",", ".")
    except (TypeError, ValueError):
        return "$0"


def _parsear_json(texto: str) -> dict | None:
    limpio = (texto or "").strip()
    if limpio.startswith("```"):
        limpio = limpio.split("\n", 1)[-1].rsplit("```", 1)[0]
    try:
        return json.loads(limpio.strip())
    except json.JSONDecodeError:
        return None


def _normalizar_items(items) -> list[dict]:
    normalizados = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict) or not it.get("producto"):
            continue
        try:
            cantidad = float(it.get("cantidad") or 1)
        except (TypeError, ValueError):
            cantidad = 1
        try:
            precio = float(it.get("precio_unitario") or 0)
        except (TypeError, ValueError):
            precio = 0
        try:
            producto_id = int(it.get("producto_id") or 0)
        except (TypeError, ValueError):
            producto_id = 0
        normalizados.append({
            "producto_id": producto_id,
            "producto": str(it["producto"]).strip(),
            "cantidad": int(cantidad) if cantidad.is_integer() else cantidad,
            "detalle": str(it.get("detalle") or "").strip(),
            "precio_unitario": precio,
        })
    return normalizados


async def intentar_crear_pedido(user_id: str, canal: str, historial: list,
                                canonical_id: str) -> int:
    """Extrae el pedido de la conversación y lo guarda. Devuelve el id del
    pedido creado, o 0 si no había pedido confirmado / ya existía / falló.
    Nunca lanza — corre en background después de responder al cliente."""
    try:
        from ai import _llamar_claude

        if await pedido_reciente(canonical_id):
            return 0

        datos_cliente = await obtener_datos_cliente(canonical_id)
        prefijo = ""
        if datos_cliente.get("nombre"):
            prefijo += f"[Nombre conocido del cliente: {datos_cliente['nombre']}]\n"
        telefono_conocido = datos_cliente.get("telefono") or (canonical_id if canal == "whatsapp" else "")
        if telefono_conocido:
            prefijo += f"[Teléfono conocido del cliente: {telefono_conocido}]\n"

        from catalogo import contexto_extraccion
        catalogo_txt = await contexto_extraccion()
        if catalogo_txt:
            prefijo = f"[Catálogo]\n{catalogo_txt}\n[Fin del catálogo]\n\n" + prefijo

        conversacion = prefijo + "\n".join(
            f"{'Cliente' if m['role'] == 'user' else 'Bot'}: {m['content']}"
            for m in historial[-20:]
        )
        resultado = await _llamar_claude(
            messages=[{"role": "user", "content": conversacion}],
            system=EXTRACCION_PEDIDO_PROMPT,
            max_tokens=700,
        )
        datos = _parsear_json(resultado or "")
        if not datos:
            log.warning("Extracción de pedido sin JSON válido (canonical=%s): %s", canonical_id, (resultado or "")[:100])
            return 0
        if not datos.get("tiene_pedido"):
            return 0

        items = _normalizar_items(datos.get("items"))
        if not items:
            log.warning("Extracción marcó tiene_pedido=true sin items — no se crea (canonical=%s)", canonical_id)
            return 0
        from catalogo import vincular_items
        items = await vincular_items(items)

        try:
            total = float(datos.get("total") or 0)
        except (TypeError, ValueError):
            total = 0
        if not total:
            total = sum(it["cantidad"] * it["precio_unitario"] for it in items)

        entrega = "delivery" if str(datos.get("entrega") or "").lower() == "delivery" else "retiro"
        pedido_id = await crear_pedido(
            canonical_id, canal,
            nombre=datos.get("nombre") or datos_cliente.get("nombre") or "",
            telefono=datos.get("telefono") or telefono_conocido or "",
            items=items, total=total, entrega=entrega,
            direccion=datos.get("direccion") or "",
            forma_pago=datos.get("forma_pago") or "",
            notas=datos.get("notas") or "",
        )
        log.info("Pedido #%s creado — canonical=%s total=%s", pedido_id, canonical_id, total)
        return pedido_id
    except Exception as e:
        log.exception("Error creando pedido (canonical=%s): %s", canonical_id, e)
        return 0


def _mensaje_para_estado(pedido: dict, estado: str) -> str:
    from config import MSG_PEDIDO_CONFIRMADO, MSG_PEDIDO_EN_CAMINO, MSG_PEDIDO_LISTO_RETIRO
    if estado == "confirmado":
        plantilla = MSG_PEDIDO_CONFIRMADO
    elif estado == "listo":
        plantilla = MSG_PEDIDO_EN_CAMINO if pedido.get("entrega") == "delivery" else MSG_PEDIDO_LISTO_RETIRO
    else:
        return ""
    if not plantilla:
        return ""
    import config as cfg
    nombre = (pedido.get("nombre") or "").split()
    return plantilla.format(
        nombre=nombre[0] if nombre else "",
        nro=pedido["id"],
        total=formatear_monto(pedido.get("total")),
        negocio=cfg.NOMBRE_NEGOCIO,
        direccion=cfg.DIRECCION_NEGOCIO,
        alias=cfg.ALIAS_TRANSFERENCIA,
    )


async def cambiar_estado(pedido_id: int, estado: str) -> dict:
    """Cambia el estado del pedido, mueve el stock, avisa al cliente y, si el
    chat estaba derivado, le devuelve el control al bot al quedar preparado.
    Devuelve {"ok", "pedido", "aviso", "stock"} — aviso es "enviado", "fallido"
    o "" (sin aviso para ese estado); stock es la lista de productos movidos.
    El stock se descuenta al pasar a confirmado/listo/entregado (una sola vez)
    y se repone al cancelar. Lanza ValueError si el estado es inválido o
    el pedido no existe."""
    if estado not in ESTADOS_PEDIDO:
        raise ValueError(f"Estado inválido: {estado}")
    pedido = await obtener_pedido(pedido_id)
    if not pedido:
        raise ValueError(f"Pedido {pedido_id} no encontrado")

    await actualizar_estado_pedido(pedido_id, estado)
    pedido["estado"] = estado

    if estado == "cancelado":
        movidos = await reponer_stock_pedido(pedido_id)
    elif estado in ("confirmado", "listo", "entregado"):
        movidos = await descontar_stock_pedido(pedido_id)
    else:
        movidos = []

    aviso = ""
    mensaje = _mensaje_para_estado(pedido, estado)
    if mensaje:
        destino = pedido["ig_user_id"]
        try:
            async with httpx.AsyncClient() as client:
                if pedido.get("canal") == "instagram":
                    ok = await instagram.enviar_mensaje(client, destino, mensaje)
                else:
                    ok = await whatsapp.enviar_mensaje(client, destino, mensaje)
        except Exception as e:
            log.error("Error avisando estado del pedido #%s: %s", pedido_id, e)
            ok = False
        aviso = "enviado" if ok else "fallido"
        if ok:
            await guardar_mensaje(await obtener_canonical_id(destino), "assistant", mensaje)
        else:
            log.warning("No se pudo avisar al cliente el estado del pedido #%s (¿fuera de la ventana de 24hs?)", pedido_id)

    # El chat se había derivado a la sucursal al confirmar el pedido para que el
    # operador lo prepare. Cuando ya está preparado (listo / en camino), entregado
    # o cancelado, el bot vuelve a atender — salvo que el cliente tenga otro
    # pedido todavía sin preparar.
    bot_reanudado = False
    import config as cfg
    if (estado in ("listo", "entregado", "cancelado") and cfg.DERIVAR_AL_CONFIRMAR
            and await usuario_pausado(pedido["ig_user_id"])
            and not await tiene_otro_pedido_sin_preparar(pedido["ig_user_id"], pedido_id)):
        await reanudar_usuario(pedido["ig_user_id"])
        bot_reanudado = True
        log.info("Pedido #%s cerrado — bot reanudado para %s", pedido_id, pedido["ig_user_id"])

    log.info("Pedido #%s → %s (aviso: %s, stock movido: %d)", pedido_id, estado, aviso or "—", len(movidos))
    return {"ok": True, "pedido": pedido, "aviso": aviso, "stock": movidos, "bot_reanudado": bot_reanudado}


async def contexto_estado_pedidos(user_id: str) -> str:
    """Sección del system prompt con los últimos pedidos del cliente, para
    responder "¿cómo va mi pedido?" con datos reales."""
    pedidos = await pedidos_de_usuario(user_id)
    if not pedidos:
        return (
            "\n\n## Pedidos del cliente\n"
            "Este cliente no tiene pedidos registrados. Si pregunta por uno, ofrecé tomarle el pedido."
        )
    lineas = []
    for p in pedidos:
        productos = ", ".join(f"{it['cantidad']} {it['producto']}" for it in p["items"])
        lineas.append(
            f"- Pedido #{p['id']} ({hora_local(p['creado_en'])}) | "
            f"Estado: {etiqueta_estado(p['estado'], p['entrega'])} | {productos} | "
            f"Total {formatear_monto(p['total'])} | {p['entrega']}"
        )
    return (
        "\n\n## Pedidos del cliente (datos reales del sistema)\n" + "\n".join(lineas) +
        "\n\nUsá estos datos para responder sobre el estado. Si está Nuevo, decile que la "
        "sucursal todavía lo tiene que confirmar. No prometas horarios que no estén acá."
    )


async def resumen_ventas(desde, hasta) -> dict:
    pedidos = await pedidos_en_periodo(desde, hasta)
    productos = Counter()
    for p in pedidos:
        for it in p["items"]:
            productos[it["producto"]] += it["cantidad"]
    total = sum(float(p["total"] or 0) for p in pedidos)
    return {
        "pedidos": len(pedidos),
        "total_vendido": total,
        "ticket_promedio": total / len(pedidos) if pedidos else 0,
        "delivery": sum(1 for p in pedidos if p["entrega"] == "delivery"),
        "retiro": sum(1 for p in pedidos if p["entrega"] != "delivery"),
        "top_productos": productos.most_common(10),
    }

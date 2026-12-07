"""
Tests de la capa de DB (SQLite local en tests).

Cubre los patrones de falla del historial de producción:

1. Deduplicación de mensajes (mensajes_procesados):
   - Meta reintenta webhooks → mismo wamid procesado dos veces → segundo se ignora
   - Usuario 5493705137369 mandó ráfaga de 10 links → múltiples reintentos de Meta

2. Persistencia de archivos (tabla archivos):
   - WA imagen (media_id) → guardada y recuperada correctamente
   - IG imagen (url)      → guardada y recuperada correctamente

3. Búsqueda de clientes Odoo por teléfono:
   - Número con prefijo internacional (+54 9 11...) → encontrado por últimos 10 dígitos

Nota: todos los IDs usan uuid4 para evitar colisiones entre corridas de pytest.
"""

import uuid

import db


def uid() -> str:
    return str(uuid.uuid4())


# ─── Deduplicación de mensajes ───────────────────────────────────────────────

async def test_dedup_mensaje_nuevo_retorna_false():
    result = await db.mensaje_ya_procesado(f"wamid.NUEVO_{uid()}")
    assert result is False


async def test_dedup_despues_de_marcar_retorna_true():
    mid = f"wamid.MARK_{uid()}"
    await db.marcar_mensaje_procesado(mid)
    assert await db.mensaje_ya_procesado(mid) is True


async def test_dedup_idempotente_no_lanza_error():
    """INSERT OR IGNORE: marcar el mismo mid dos veces no debe lanzar excepción."""
    mid = f"wamid.IDEM_{uid()}"
    await db.marcar_mensaje_procesado(mid)
    await db.marcar_mensaje_procesado(mid)
    assert await db.mensaje_ya_procesado(mid) is True


async def test_dedup_ids_independientes():
    """Dos mensajes distintos → estados independientes."""
    mid_a = f"wamid.A_{uid()}"
    mid_b = f"wamid.B_{uid()}"
    await db.marcar_mensaje_procesado(mid_a)
    assert await db.mensaje_ya_procesado(mid_a) is True
    assert await db.mensaje_ya_procesado(mid_b) is False


async def test_dedup_rafaga_meta_reintentos():
    """
    Simula el patrón de filas 389-413: Meta reintenta 3 veces el mismo webhook.
    Solo el primero debe procesarse; los siguientes ya están marcados.
    """
    mid = f"wamid.BURST_PINTEREST_{uid()}"
    # Primer intento → no procesado aún
    assert await db.mensaje_ya_procesado(mid) is False

    # Procesamos (marcamos)
    await db.marcar_mensaje_procesado(mid)

    # Reintentos 2 y 3 de Meta → ya procesado
    assert await db.mensaje_ya_procesado(mid) is True
    assert await db.mensaje_ya_procesado(mid) is True


async def test_dedup_ig_mid():
    """La deduplicación también aplica a mensajes de Instagram (mid en vez de wamid)."""
    mid = f"m_IG_{uid()}"
    assert await db.mensaje_ya_procesado(mid) is False
    await db.marcar_mensaje_procesado(mid)
    assert await db.mensaje_ya_procesado(mid) is True


# ─── Persistencia de archivos ─────────────────────────────────────────────────

async def test_guardar_y_obtener_archivo_wa_imagen():
    """
    Cuando un cliente de WA envía una imagen, se guarda con media_id.
    Esto cubre el patrón de 'pedido de archivo dos veces': si el archivo
    ya está en DB, el sistema sabe que fue recibido.
    """
    user_id = f"wa_img_{uid()}"
    media_id = f"media_img_{uid()}"
    await db.guardar_archivo(user_id, "whatsapp", "image", media_id=media_id)

    archivos = await db.obtener_archivos(user_id)
    assert len(archivos) == 1
    assert archivos[0]["tipo"] == "image"
    assert archivos[0]["media_id"] == media_id


async def test_guardar_y_obtener_archivo_wa_documento():
    user_id  = f"wa_doc_{uid()}"
    media_id = f"media_doc_{uid()}"
    await db.guardar_archivo(user_id, "whatsapp", "document", media_id=media_id)

    archivos = await db.obtener_archivos(user_id)
    assert len(archivos) == 1
    assert archivos[0]["tipo"] == "document"


async def test_guardar_y_obtener_archivo_ig_imagen():
    """IG envía URL en vez de media_id."""
    user_id = f"ig_img_{uid()}"
    url = f"https://cdn.instagram.com/img_{uid()}.jpg"
    await db.guardar_archivo(user_id, "instagram", "image", url=url)

    archivos = await db.obtener_archivos(user_id)
    assert len(archivos) == 1
    assert archivos[0]["url"] == url


async def test_usuario_sin_archivos_retorna_lista_vacia():
    archivos = await db.obtener_archivos(f"usuario_sin_archivos_{uid()}")
    assert archivos == []


async def test_multiples_archivos_mismo_usuario():
    user_id = f"multi_arch_{uid()}"
    await db.guardar_archivo(user_id, "whatsapp", "image",    media_id=f"m_img_{uid()}")
    await db.guardar_archivo(user_id, "whatsapp", "document", media_id=f"m_doc_{uid()}")

    archivos = await db.obtener_archivos(user_id)
    assert len(archivos) == 2
    tipos = {a["tipo"] for a in archivos}
    assert "image" in tipos and "document" in tipos


# ─── Búsqueda de clientes Odoo por teléfono ──────────────────────────────────

async def test_buscar_cliente_odoo_por_sufijo_10_digitos():
    """
    El número en WA llega como '5493704766740' (con prefijo de país).
    En Odoo puede estar guardado como '3704766740' (sin 549).
    La búsqueda debe funcionar por los últimos 10 dígitos.
    """
    odoo_id = int(uid().replace("-", "")[:6], 16) % 900000 + 100000
    await db.upsert_clientes_odoo([{
        "odoo_id": odoo_id,
        "nombre":  "Ana García",
        "telefono": "3704766740",
        "email":   "ana@example.com",
    }])

    result = await db.buscar_cliente_odoo_por_telefono("5493704766740")
    assert result is not None
    assert result["nombre"] == "Ana García"


async def test_buscar_cliente_odoo_numero_no_encontrado():
    result = await db.buscar_cliente_odoo_por_telefono(f"549{uid().replace('-','')[:10]}")
    assert result is None


async def test_buscar_cliente_odoo_telefono_vacio():
    result = await db.buscar_cliente_odoo_por_telefono("")
    assert result is None


# ─── actualizar_ultima_orden — canal del usuario nuevo ───────────────────────

async def test_actualizar_ultima_orden_usuario_nuevo_queda_canal_whatsapp():
    """Bug real: Odoo puede notificar a un teléfono que nunca le escribió antes
    a BridgeBot — actualizar_ultima_orden crea la fila de ese usuario, y como
    esta función solo la llaman los webhooks de Odoo (siempre WhatsApp), tiene
    que quedar canal='whatsapp', no el default de la tabla ('instagram') —
    sino /buscar?telefono= (que filtra por canal='whatsapp') nunca lo encuentra."""
    telefono = f"549{uid().replace('-', '')[:10]}"
    await db.actualizar_ultima_orden(telefono, 12345, "2026-12345")

    datos = await db.obtener_datos_cliente(telefono)
    assert datos["canal"] == "whatsapp"

    encontrado = await db.buscar_usuario_por_telefono(telefono)
    assert encontrado == telefono


async def test_actualizar_ultima_orden_no_pisa_canal_existente():
    """Si el usuario ya existía (ej. por Instagram), no le cambiamos el canal."""
    user_id = uid()
    await db.marcar_saludado(user_id, canal="instagram")

    await db.actualizar_ultima_orden(user_id, 99999, "2026-99999")

    datos = await db.obtener_datos_cliente(user_id)
    assert datos["canal"] == "instagram"


# ─── Búsqueda parcial de conversaciones por teléfono (%numero%) ───────────────

async def test_buscar_conversaciones_por_telefono_parte_del_medio():
    """Buscar un pedazo del número (no el número entero) encuentra la conversación."""
    telefono = f"549379{uuid.uuid4().int % 10**7:07d}"
    await db.marcar_saludado(telefono, canal="whatsapp")
    await db.guardar_mensaje(telefono, "user", "hola", notificar_odoo=False)

    resultados = await db.buscar_conversaciones_por_telefono(telefono[5:10])
    assert telefono in [r["ig_user_id"] for r in resultados]


async def test_buscar_conversaciones_por_telefono_ignora_formato():
    """Lo buscado con espacios/guiones/+ y el teléfono guardado con formato igual matchean."""
    user_id = uid()  # Instagram: el id no es un teléfono
    sufijo = f"{uuid.uuid4().int % 10**6:06d}"
    await db.marcar_saludado(user_id, canal="instagram")
    await db.guardar_datos_cliente(user_id, telefono=f"+54 9 3794 {sufijo[:3]}-{sufijo[3:]}")
    await db.guardar_mensaje(user_id, "user", "hola", notificar_odoo=False)

    resultados = await db.buscar_conversaciones_por_telefono(f"3794 {sufijo[:3]}-{sufijo[3:]}")
    assert user_id in [r["ig_user_id"] for r in resultados]


async def test_buscar_conversaciones_por_telefono_no_matchea_id_de_instagram():
    """El id de Instagram es numérico pero no es un teléfono: no debe aparecer."""
    ig_id = f"17{uuid.uuid4().int % 10**14:014d}"
    await db.marcar_saludado(ig_id, canal="instagram")
    await db.guardar_mensaje(ig_id, "user", "hola", notificar_odoo=False)

    resultados = await db.buscar_conversaciones_por_telefono(ig_id[4:12])
    assert ig_id not in [r["ig_user_id"] for r in resultados]


async def test_buscar_conversaciones_por_telefono_menos_de_3_digitos():
    assert await db.buscar_conversaciones_por_telefono("12") == []
    assert await db.buscar_conversaciones_por_telefono("ab") == []

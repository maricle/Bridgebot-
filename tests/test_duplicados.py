"""Conversaciones de WhatsApp del mismo número guardadas con formatos distintos."""

import db


async def test_detecta_y_unifica_conversacion_sin_el_9():
    correcto, viejo = "5493791112233", "543791112233"
    await db._run("INSERT INTO usuarios (ig_user_id, canal, nombre) VALUES (?, 'whatsapp', 'Ana')", (correcto,))
    await db.guardar_mensaje(correcto, "user", "hola, quiero MDF")
    # Conversación vieja sin fila en `usuarios` (notificación de Odoo sin normalizar).
    await db.guardar_mensaje(viejo, "assistant", "[Odoo] Tu orden está lista")

    grupos = await db.detectar_duplicados_telefono()
    grupo = next(g for g in grupos if {f["ig_user_id"] for f in g} == {correcto, viejo})
    assert len(grupo) == 2

    assert await db.unificar_duplicados_whatsapp() >= 1
    assert await db._query("SELECT 1 FROM historial WHERE ig_user_id = ?", (viejo,)) == []
    assert len(await db.obtener_historial(correcto)) == 2
    assert not any({f["ig_user_id"] for f in g} == {correcto, viejo}
                   for g in await db.detectar_duplicados_telefono())


async def test_unifica_cuando_solo_el_duplicado_tiene_ficha():
    correcto, viejo = "5493794445566", "543794445566"
    await db._run("INSERT INTO usuarios (ig_user_id, canal, nombre) VALUES (?, 'whatsapp', 'Beto')", (viejo,))
    await db.guardar_mensaje(viejo, "user", "consulta")

    await db.unificar_duplicados_whatsapp()

    fila = await db._query("SELECT nombre FROM usuarios WHERE ig_user_id = ?", (correcto,))
    assert fila and fila[0]["nombre"] == "Beto"
    assert await db._query("SELECT 1 FROM usuarios WHERE ig_user_id = ?", (viejo,)) == []


async def test_no_toca_ids_de_instagram():
    ig = "26841828115459656"
    await db.guardar_mensaje(ig, "user", "hola")
    await db.unificar_duplicados_whatsapp()
    assert await db._query("SELECT 1 FROM historial WHERE ig_user_id = ?", (ig,))

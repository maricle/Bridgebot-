"""API que consume el dashboard (/dashboard): configuración, analytics,
conversaciones, archivos, clientes sincronizados y las acciones de
sincronización manual con Odoo."""

import os

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse

import instagram
import odoo_crm
import whatsapp
from auth import verificar_api_key
import config
from db import (ESTADOS_DERIVACION, buscar_conversaciones_por_telefono,
                buscar_en_historial, buscar_usuario_por_telefono,
                contar_clientes_odoo, contar_derivaciones_pendientes,
                detectar_duplicados_telefono, listar_derivaciones,
                resolver_derivacion, resolver_derivaciones_abiertas, tomar_derivacion,
                guardar_config, guardar_mensaje, listar_archivos,
                listar_clientes_odoo, obtener_archivo_por_id, obtener_canonical_id,
                obtener_conversacion, obtener_conversaciones_recientes,
                obtener_datos_cliente, obtener_leads, obtener_usuarios,
                pausar_usuario, reanudar_usuario, resetear_usuario,
                unificar_clientes, upsert_clientes_odoo, upsert_tareas_odoo,
                usuario_pausado)

router = APIRouter()


@router.get("/sync-tareas")
async def sync_tareas_manual():
    tareas = await odoo_crm.sincronizar_tareas()
    if tareas:
        await upsert_tareas_odoo(tareas)
    return {"ok": True, "tareas_sincronizadas": len(tareas)}


@router.get("/sync-clientes")
async def sync_clientes_manual():
    """Fuerza la sincronización de clientes de Odoo (misma que corre cada 24h)."""
    clientes = await odoo_crm.sincronizar_clientes()
    if clientes:
        await upsert_clientes_odoo(clientes)
    return {"ok": True, "clientes_sincronizados": len(clientes)}


@router.get("/clientes-odoo")
async def ver_clientes_odoo(q: str = "", limite: int = 50, offset: int = 0):
    """Lista de solo lectura de los clientes sincronizados desde Odoo."""
    clientes = await listar_clientes_odoo(q=q, limite=limite, offset=offset)
    total = await contar_clientes_odoo()
    return {"total": total, "clientes": clientes}


@router.get("/clientes/duplicados")
async def ver_duplicados_telefono():
    """Grupos de usuarios de WhatsApp con el mismo número (últimos 10 dígitos)
    guardado bajo ig_user_id distintos — candidatos a unificar."""
    return await detectar_duplicados_telefono()


@router.post("/clientes/unificar")
async def unificar_clientes_endpoint(request: Request):
    """Une un cliente duplicado al principal: mueve su historial y archivos,
    completa los datos que falten, y borra el duplicado."""
    await verificar_api_key(request)
    body = await request.json()
    primario = body.get("primario", "").strip()
    duplicado = body.get("duplicado", "").strip()
    if not primario or not duplicado:
        raise HTTPException(status_code=400, detail="primario y duplicado son requeridos")
    await unificar_clientes(primario, duplicado)
    return {"ok": True}


@router.get("/actualizar-precios")
async def actualizar_precios():
    from precios import cargar as cargar_precios, obtener
    await cargar_precios()
    contenido = obtener()
    return {
        "ok": True,
        "chars": len(contenido),
        "preview": contenido[:200] + "..." if len(contenido) > 200 else contenido,
    }


@router.get("/dashboard")
async def dashboard():
    base_dir = os.path.dirname(os.path.dirname(__file__))
    with open(os.path.join(base_dir, "static", "dashboard.html"), encoding="utf-8") as f:
        html = f.read()
    # Cache-busting: el navegador cachea agresivamente los estaticos servidos por
    # StaticFiles. Sin esto, despues de cada deploy los usuarios con la pestaña ya
    # abierta (o cache reciente) siguen viendo el dashboard.js/css viejo.
    for nombre in ("dashboard.css", "dashboard.js"):
        version = int(os.path.getmtime(os.path.join(base_dir, "static", nombre)))
        html = html.replace(f"/static/{nombre}", f"/static/{nombre}?v={version}")
    return HTMLResponse(html)


@router.get("/dashboard-config")
async def dashboard_config():
    from config import DASHBOARD_COLOR, NOMBRE_NEGOCIO
    return {"nombre": NOMBRE_NEGOCIO, "color": DASHBOARD_COLOR}


_CONFIG_CLAVES = {
    "SALUDO_BIENVENIDA", "AUTO_RESPUESTA", "ALIAS_TRANSFERENCIA",
    "NOMBRE_NEGOCIO", "DASHBOARD_COLOR",
}


@router.get("/config")
async def obtener_configuracion():
    from config import (ALIAS_TRANSFERENCIA, AUTO_RESPUESTA, DASHBOARD_COLOR,
                        NOMBRE_NEGOCIO, SALUDO)
    return {
        "SALUDO_BIENVENIDA": SALUDO,
        "AUTO_RESPUESTA": AUTO_RESPUESTA,
        "ALIAS_TRANSFERENCIA": ALIAS_TRANSFERENCIA,
        "NOMBRE_NEGOCIO": NOMBRE_NEGOCIO,
        "DASHBOARD_COLOR": DASHBOARD_COLOR,
    }


@router.post("/config")
async def guardar_configuracion(request: Request):
    await verificar_api_key(request)
    body = await request.json()
    for clave in _CONFIG_CLAVES:
        if clave in body:
            await guardar_config(f"config:{clave}", str(body[clave]))
    import config as _config
    await _config.recargar_configuracion()
    return {"ok": True}


@router.get("/config/knowledge")
async def obtener_knowledge(request: Request):
    # Tiene precios y reglas internas del negocio: solo con la API key.
    await verificar_api_key(request)
    import config as _config
    return await _config.obtener_knowledge_efectivo()


@router.post("/config/knowledge/{archivo}")
async def guardar_knowledge(archivo: str, request: Request):
    import config as _config
    if archivo not in _config.KNOWLEDGE_ARCHIVOS:
        raise HTTPException(status_code=400, detail="Archivo no permitido")
    await verificar_api_key(request)
    body = await request.json()
    contenido = body.get("contenido", "")

    await guardar_config(f"knowledge:{archivo}", contenido)

    if archivo == "precios.md":
        from precios import cargar as cargar_precios
        await cargar_precios()
    else:
        await _config.recargar_conocimiento()
        if archivo == "areas.json":
            # Puede haber cambiado la configuración "catalogo_odoo".
            import catalogo
            await catalogo.sincronizar()
    return {"ok": True}


# ─── CANALES (WhatsApp / Instagram / Webhooks de Meta) ────────────────────────

def _enmascarar(valor: str) -> str:
    if not valor:
        return ""
    return "••••••" + valor[-4:] if len(valor) > 8 else "••••"


@router.get("/config/canales")
async def obtener_canales(request: Request):
    """Credenciales de Meta en uso. Las secretas nunca salen completas."""
    await verificar_api_key(request)
    resultado = {}
    for clave, (variable, secreta) in config.CANALES_CLAVES.items():
        valor = getattr(config, variable) or ""
        resultado[clave] = {
            "valor": _enmascarar(valor) if secreta else valor,
            "configurado": bool(valor),
            "origen": config.CANALES_ORIGEN.get(clave, "env"),
            "secreta": secreta,
        }
    return resultado


@router.post("/config/canales")
async def guardar_canales(request: Request):
    """{"valores": {CLAVE: "nuevo"}, "restaurar": [CLAVE, ...]}. Un valor vacío no
    cambia nada; "restaurar" borra lo cargado en el panel y vuelve a la variable
    de entorno de Railway. Aplica al instante, sin reiniciar."""
    await verificar_api_key(request)
    body = await request.json()
    valores = body.get("valores") or {}
    restaurar = body.get("restaurar") or []
    desconocidas = (set(valores) | set(restaurar)) - set(config.CANALES_CLAVES)
    if desconocidas:
        raise HTTPException(status_code=400, detail=f"Claves no permitidas: {', '.join(sorted(desconocidas))}")
    from db import borrar_config
    for clave in restaurar:
        await borrar_config(f"canal:{clave}")
    for clave, valor in valores.items():
        valor = str(valor).strip()
        if valor:
            await guardar_config(f"canal:{clave}", valor)
    await config.recargar_configuracion()
    return {"ok": True}


def _sin_secretos(texto: str) -> str:
    """Meta a veces repite el token en el mensaje de error ("Malformed access token EAA...")."""
    for clave, (variable, secreta) in config.CANALES_CLAVES.items():
        valor = getattr(config, variable) or ""
        if secreta and valor:
            texto = texto.replace(valor, _enmascarar(valor))
    return texto


async def _probar_whatsapp(client: httpx.AsyncClient) -> dict:
    if not config.WA_ACCESS_TOKEN or not config.WA_PHONE_ID:
        return {"ok": False, "detalle": "Falta el token o el ID del número"}
    resp = await client.get(
        f"https://graph.facebook.com/v21.0/{config.WA_PHONE_ID}",
        params={"fields": "display_phone_number,verified_name,status,quality_rating,webhook_configuration",
                "access_token": config.WA_ACCESS_TOKEN},
        timeout=10,
    )
    d = resp.json()
    if resp.status_code != 200:
        return {"ok": False, "detalle": d.get("error", {}).get("message", f"HTTP {resp.status_code}")}
    return {
        "ok": True,
        "detalle": f"{d.get('display_phone_number', '')} · {d.get('verified_name', '')} · {d.get('status', '')}",
        "calidad": d.get("quality_rating", ""),
        "webhook": (d.get("webhook_configuration") or {}).get("application", ""),
    }


async def _probar_instagram(client: httpx.AsyncClient) -> dict:
    if not config.IG_ACCESS_TOKEN or not config.IG_ACCOUNT_ID:
        return {"ok": False, "detalle": "Falta el token o el ID de la cuenta"}
    # Tokens de "Instagram Login" van por graph.instagram.com; los de página, por graph.facebook.com.
    ultimo_error = ""
    for base in ("https://graph.instagram.com/v21.0", "https://graph.facebook.com/v21.0"):
        resp = await client.get(f"{base}/{config.IG_ACCOUNT_ID}",
                                params={"fields": "username,name", "access_token": config.IG_ACCESS_TOKEN},
                                timeout=10)
        d = resp.json()
        if resp.status_code == 200:
            return {"ok": True, "detalle": f"@{d.get('username', '')} · {d.get('name', '')}".strip(" ·")}
        ultimo_error = d.get("error", {}).get("message", f"HTTP {resp.status_code}")
    return {"ok": False, "detalle": ultimo_error}


@router.post("/config/canales/probar")
async def probar_canales(request: Request):
    """Consulta a Meta con las credenciales en uso."""
    await verificar_api_key(request)
    resultado = {}
    async with httpx.AsyncClient() as client:
        for nombre, prueba in (("whatsapp", _probar_whatsapp), ("instagram", _probar_instagram)):
            try:
                resultado[nombre] = await prueba(client)
            except Exception as e:
                resultado[nombre] = {"ok": False, "detalle": f"No se pudo conectar con Meta: {e.__class__.__name__}"}
            resultado[nombre]["detalle"] = _sin_secretos(resultado[nombre]["detalle"])
    return resultado


# ─── CATÁLOGO DE ODOO ─────────────────────────────────────────────────────────

@router.get("/catalogo")
async def ver_catalogo(request: Request):
    """Los productos con precio que ve el bot (configuración "catalogo_odoo" de areas.json)."""
    await verificar_api_key(request)
    import catalogo
    return {
        "configuracion": catalogo.configuracion(),
        "productos": [{**p, "precio_final": catalogo.precio_final(p)} for p in catalogo.productos()],
    }


@router.post("/catalogo/sincronizar")
async def sincronizar_catalogo(request: Request):
    await verificar_api_key(request)
    import catalogo
    cantidad = await catalogo.sincronizar()
    if cantidad is None:
        raise HTTPException(status_code=502, detail="Odoo no respondió; se mantiene el catálogo anterior")
    return {"ok": True, "productos": cantidad}


@router.get("/analytics")
async def analytics(desde: str = "", hasta: str = ""):
    from datetime import date, timedelta
    from analytics import obtener_analytics
    if not hasta:
        hasta = date.today().isoformat()
    if not desde:
        desde = (date.today() - timedelta(days=30)).isoformat()
    return await obtener_analytics(desde, hasta)


@router.get("/leads")
async def ver_leads():
    return await obtener_leads()


@router.get("/usuarios")
async def ver_usuarios():
    return await obtener_usuarios()


@router.get("/conversacion/{user_id}")
async def ver_conversacion(user_id: str):
    datos = await obtener_datos_cliente(user_id)
    historial = await obtener_conversacion(user_id)
    pausado = await usuario_pausado(user_id)
    return {"user_id": user_id, "cliente": datos, "historial": historial, "pausado": pausado}


@router.get("/buscar-contenido")
async def buscar_por_contenido(q: str):
    if not q or len(q.strip()) < 2:
        raise HTTPException(status_code=400, detail="Texto de búsqueda muy corto")
    resultados = await buscar_en_historial(q.strip())
    return resultados


@router.get("/buscar-telefono")
async def buscar_por_telefono_parcial(q: str):
    """Conversaciones cuyo número contiene los dígitos buscados (%numero%)."""
    if sum(c.isdigit() for c in q or "") < 3:
        raise HTTPException(status_code=400, detail="Ingresá al menos 3 dígitos")
    return await buscar_conversaciones_por_telefono(q)


@router.get("/historial-reciente")
async def historial_reciente(limite: int = 20, offset: int = 0, canal: str = ""):
    return await obtener_conversaciones_recientes(limite=limite, offset=offset, canal=canal)


@router.get("/buscar")
async def buscar_por_telefono(telefono: str):
    user_id = await buscar_usuario_por_telefono(telefono)
    if not user_id:
        return {"encontrado": False, "user_id": None, "cliente": {}, "historial": []}
    datos = await obtener_datos_cliente(user_id)
    historial = await obtener_conversacion(user_id)
    pausado = await usuario_pausado(user_id)
    return {"encontrado": True, "user_id": user_id, "cliente": datos, "historial": historial, "pausado": pausado}


@router.post("/responder")
async def responder_whatsapp(request: Request):
    body = await request.json()
    user_id = body.get("user_id", "").strip()
    mensaje = body.get("mensaje", "").strip()
    canal = body.get("canal", "").strip()
    if not user_id or not mensaje:
        raise HTTPException(status_code=400, detail="user_id y mensaje son requeridos")

    if not canal:
        datos = await obtener_datos_cliente(user_id)
        canal = datos.get("canal", "")

    async with httpx.AsyncClient() as client:
        if canal == "instagram":
            ok = await instagram.enviar_mensaje(client, user_id, mensaje)
        else:
            ok = await whatsapp.enviar_mensaje(client, user_id, mensaje)
    if not ok:
        raise HTTPException(status_code=502, detail=f"Error enviando mensaje por {canal or 'WhatsApp'}")
    canonical = await obtener_canonical_id(user_id)
    await guardar_mensaje(canonical, "assistant", mensaje)
    return {"ok": True}


@router.get("/archivos")
async def ver_archivos():
    return await listar_archivos()


@router.get("/archivos/{archivo_id}/descargar")
async def descargar_archivo(archivo_id: int):
    archivo = await obtener_archivo_por_id(archivo_id)
    if not archivo:
        raise HTTPException(status_code=404, detail="Archivo no encontrado")

    media_id = archivo.get("media_id", "")
    url_directa = archivo.get("url", "")

    headers_meta = {"Authorization": f"Bearer {config.WA_ACCESS_TOKEN}"}

    async with httpx.AsyncClient() as client:
        # WA: refrescar URL via media_id
        if media_id and not url_directa:
            info = await client.get(
                f"https://graph.facebook.com/v19.0/{media_id}",
                headers=headers_meta, timeout=10,
            )
            if info.status_code != 200:
                raise HTTPException(status_code=502, detail="No se pudo obtener la URL del archivo de Meta")
            url_directa = info.json().get("url", "")

        if not url_directa:
            raise HTTPException(status_code=404, detail="Sin URL disponible para este archivo")

        resp = await client.get(url_directa, headers=headers_meta, timeout=30)
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Error descargando el archivo de Meta")

        content_type = resp.headers.get("content-type", "application/octet-stream")
        tipo = archivo.get("tipo", "archivo")
        ext = content_type.split("/")[-1].split(";")[0]
        filename = f"{tipo}_{archivo_id}.{ext}"

        return StreamingResponse(
            iter([resp.content]),
            media_type=content_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )


@router.delete("/usuario/{user_id}")
async def borrar_usuario(user_id: str):
    await resetear_usuario(user_id)
    return {"ok": True, "mensaje": f"Usuario {user_id} reseteado"}


@router.post("/usuario/{user_id}/pausar")
async def pausar_usuario_endpoint(user_id: str):
    await pausar_usuario(user_id)
    return {"ok": True, "mensaje": f"Bot pausado para {user_id}"}


@router.post("/usuario/{user_id}/reanudar")
async def reanudar_usuario_endpoint(user_id: str):
    await reanudar_usuario(user_id)
    await resolver_derivaciones_abiertas(user_id)
    return {"ok": True, "mensaje": f"Bot reanudado para {user_id}"}


@router.post("/usuario/{user_id}/derivar")
async def derivar_usuario_endpoint(user_id: str, request: Request):
    """Derivación manual desde el panel: mismo efecto que cuando deriva el bot
    (pausa, aparece en Derivados, lead en Odoo con la transcripción y aviso a los
    usuarios configurados), pero sin mandarle ningún mensaje al cliente."""
    await verificar_api_key(request)
    import asyncio
    from ai import _completar_derivacion
    from db import crear_derivacion, obtener_historial

    body = await request.json()
    motivo = (body.get("motivo") or "").strip()
    nota = (body.get("nota") or "").strip()[:1000]
    if motivo not in config.MOTIVOS_DERIVACION:
        raise HTTPException(status_code=400, detail="motivo inválido")

    canonical = await obtener_canonical_id(user_id)
    datos = await obtener_datos_cliente(canonical)
    canal = (datos or {}).get("canal") or "whatsapp"
    derivacion_id, nueva = await crear_derivacion(canonical, canal, motivo)
    if nueva:
        historial = await obtener_historial(canonical, limite=40)
        asyncio.create_task(_completar_derivacion(
            derivacion_id, user_id, canonical, canal, motivo, historial,
            nota=nota, manual=True,
        ))
    return {"ok": True, "derivacion_id": derivacion_id, "nueva": nueva}


# ─── DERIVACIONES A OPERADOR ───────────────────────────────────────────────────

@router.get("/derivaciones")
async def derivaciones(estado: str = ""):
    if estado and estado not in ESTADOS_DERIVACION:
        raise HTTPException(status_code=400, detail="estado inválido")
    from config import MOTIVOS_DERIVACION
    filas = await listar_derivaciones(estado)
    for f in filas:
        f["motivo_texto"] = MOTIVOS_DERIVACION.get(f["motivo"], f["motivo"])
    return {"derivaciones": filas, "motivos": MOTIVOS_DERIVACION}


@router.get("/derivaciones/pendientes")
async def derivaciones_pendientes():
    return {"pendientes": await contar_derivaciones_pendientes()}


@router.post("/derivaciones/{derivacion_id}/tomar")
async def tomar_derivacion_endpoint(derivacion_id: int, request: Request):
    body = await request.json()
    operador = (body.get("operador") or "").strip()
    if not operador:
        raise HTTPException(status_code=400, detail="operador es requerido")
    if not await tomar_derivacion(derivacion_id, operador):
        raise HTTPException(status_code=404, detail="Derivación inexistente o ya resuelta")
    return {"ok": True}


@router.post("/derivaciones/{derivacion_id}/resolver")
async def resolver_derivacion_endpoint(derivacion_id: int, request: Request):
    body = await request.json()
    devolver = bool(body.get("devolver_al_bot"))
    operador = (body.get("operador") or "").strip()
    if not await resolver_derivacion(derivacion_id, devolver, operador):
        raise HTTPException(status_code=404, detail="Derivación inexistente")
    return {"ok": True, "bot_reanudado": devolver}

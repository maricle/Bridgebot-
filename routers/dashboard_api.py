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
from config import WA_ACCESS_TOKEN
from db import (buscar_en_historial, buscar_usuario_por_telefono,
                contar_clientes_odoo, detectar_duplicados_telefono,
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
    import config as cfg
    return {
        "nombre": cfg.NOMBRE_NEGOCIO,
        "color": cfg.DASHBOARD_COLOR,
        "pedidos": cfg.PEDIDOS_LOCALES,
        "sucursales": [
            {"id": s["id"], "nombre": s.get("nombre") or s["id"], "direccion": s.get("direccion") or "",
             "plantilla_wa": s.get("plantilla_wa") or ""}
            for s in cfg.SUCURSALES
        ],
        "plantilla_orden_confirmada": cfg.WA_PLANTILLA_ORDEN_CONFIRMADA,
        "zona_horaria": cfg.ZONA_HORARIA,
    }


# ─── PEDIDOS (gestión de ventas sin Odoo) ─────────────────────────────────────

@router.get("/pedidos")
async def ver_pedidos(estado: str = "", limite: int = 100):
    from db import contar_pedidos_por_estado, listar_pedidos
    return {
        "pedidos": await listar_pedidos(estado=estado, limite=min(limite, 500)),
        "por_estado": await contar_pedidos_por_estado(),
    }


@router.get("/pedidos/resumen")
async def resumen_pedidos(desde: str = "", hasta: str = ""):
    import datetime
    import pedidos
    hoy = pedidos.hoy_local()
    try:
        d = datetime.date.fromisoformat(desde) if desde else hoy - datetime.timedelta(days=30)
        h = datetime.date.fromisoformat(hasta) if hasta else hoy
    except ValueError:
        raise HTTPException(status_code=400, detail="Fechas inválidas (formato AAAA-MM-DD)")
    return await pedidos.resumen_ventas(d, h)


@router.post("/pedidos/{pedido_id}/estado")
async def cambiar_estado_pedido(pedido_id: int, request: Request):
    await verificar_api_key(request)
    import pedidos
    body = await request.json()
    try:
        return await pedidos.cambiar_estado(pedido_id, str(body.get("estado") or ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ─── PRODUCTOS, STOCK Y SABORES (catálogo propio sin Odoo) ───────────────────

def _numero(valor, campo: str) -> float:
    try:
        return float(valor or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{campo} debe ser un número")


@router.get("/productos")
async def ver_productos(incluir_inactivos: bool = True):
    import catalogo
    from db import listar_productos
    productos = await listar_productos(incluir_inactivos=incluir_inactivos)
    return {"productos": productos, "alertas": catalogo.resumen_stock(productos)}


@router.post("/productos")
async def crear_producto_endpoint(request: Request):
    await verificar_api_key(request)
    from db import crear_producto
    body = await request.json()
    nombre = str(body.get("nombre") or "").strip()
    if not nombre:
        raise HTTPException(status_code=400, detail="El nombre es obligatorio")
    producto_id = await crear_producto(
        nombre=nombre,
        categoria=str(body.get("categoria") or "").strip(),
        descripcion=str(body.get("descripcion") or "").strip(),
        precio=_numero(body.get("precio"), "precio"),
        controla_stock=bool(body.get("controla_stock")),
        stock=_numero(body.get("stock"), "stock"),
        stock_minimo=_numero(body.get("stock_minimo"), "stock_minimo"),
    )
    return {"ok": True, "id": producto_id}


@router.post("/productos/{producto_id:int}")
async def actualizar_producto_endpoint(producto_id: int, request: Request):
    await verificar_api_key(request)
    from db import actualizar_producto, obtener_producto
    if not await obtener_producto(producto_id):
        raise HTTPException(status_code=404, detail="Producto no encontrado")
    body = await request.json()
    if "nombre" in body and not str(body["nombre"] or "").strip():
        raise HTTPException(status_code=400, detail="El nombre es obligatorio")
    for campo in ("precio", "stock_minimo"):
        if campo in body:
            body[campo] = _numero(body[campo], campo)
    await actualizar_producto(producto_id, **body)
    return {"ok": True, "producto": await obtener_producto(producto_id)}


@router.post("/productos/{producto_id:int}/stock")
async def ajustar_stock_endpoint(producto_id: int, request: Request):
    """body: {"modo": "sumar" | "fijar", "cantidad": n, "nota": ""}"""
    await verificar_api_key(request)
    from db import ajustar_stock
    body = await request.json()
    modo = body.get("modo") or "sumar"
    if modo not in ("sumar", "fijar"):
        raise HTTPException(status_code=400, detail="modo debe ser 'sumar' o 'fijar'")
    try:
        final = await ajustar_stock(producto_id, _numero(body.get("cantidad"), "cantidad"),
                                    modo=modo, nota=str(body.get("nota") or "").strip())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "stock": final}


@router.post("/productos/importar")
async def importar_productos_endpoint(request: Request):
    """body: {"archivo": "stock.xlsx", "contenido": "<base64>",
              "modo_stock": "fijar" | "sumar", "aplicar": false}
    Con aplicar=false devuelve la vista previa sin tocar la base."""
    await verificar_api_key(request)
    import base64
    import binascii

    import importacion
    body = await request.json()
    modo = body.get("modo_stock") or "fijar"
    if modo not in ("fijar", "sumar"):
        raise HTTPException(status_code=400, detail="modo_stock debe ser 'fijar' o 'sumar'")
    try:
        contenido = base64.b64decode(str(body.get("contenido") or ""), validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="Contenido del archivo inválido")
    archivo = str(body.get("archivo") or "archivo.csv")
    try:
        if body.get("aplicar"):
            return await importacion.aplicar(archivo, contenido, modo)
        return await importacion.analizar(archivo, contenido, modo)
    except importacion.ErrorImportacion as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/productos/exportar")
async def exportar_productos(formato: str = "xlsx"):
    """Lista de productos con su stock, en el mismo formato que la importación:
    se edita en Excel y se vuelve a importar."""
    import importacion
    from fastapi.responses import Response
    fecha = __import__("pedidos").hoy_local().isoformat()
    if formato == "csv":
        datos, tipo, ext = await importacion.exportar_csv(), "text/csv; charset=utf-8", "csv"
    else:
        datos = await importacion.exportar_xlsx()
        tipo, ext = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"
    return Response(datos, media_type=tipo,
                    headers={"Content-Disposition": f'attachment; filename="productos-{fecha}.{ext}"'})


@router.get("/productos/plantilla")
async def plantilla_productos():
    import importacion
    from fastapi.responses import Response
    return Response(importacion.PLANTILLA_CSV.encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="plantilla-productos.csv"'})


@router.get("/stock/movimientos")
async def ver_movimientos_stock(producto_id: int = 0, limite: int = 100):
    from db import listar_movimientos_stock
    return await listar_movimientos_stock(producto_id=producto_id, limite=min(limite, 500))


@router.get("/sabores")
async def ver_sabores():
    from db import listar_sabores
    return await listar_sabores()


@router.post("/sabores")
async def crear_sabor_endpoint(request: Request):
    await verificar_api_key(request)
    from db import crear_sabor
    nombre = str((await request.json()).get("nombre") or "").strip()
    if not nombre:
        raise HTTPException(status_code=400, detail="El nombre es obligatorio")
    return {"ok": True, "id": await crear_sabor(nombre)}


@router.post("/sabores/{sabor_id}")
async def actualizar_sabor_endpoint(sabor_id: int, request: Request):
    await verificar_api_key(request)
    from db import actualizar_sabor
    await actualizar_sabor(sabor_id, bool((await request.json()).get("disponible")))
    return {"ok": True}


@router.post("/sabores/{sabor_id}/eliminar")
async def eliminar_sabor_endpoint(sabor_id: int, request: Request):
    await verificar_api_key(request)
    from db import eliminar_sabor
    await eliminar_sabor(sabor_id)
    return {"ok": True}


_CONFIG_CLAVES = {
    "SALUDO_BIENVENIDA", "AUTO_RESPUESTA", "ALIAS_TRANSFERENCIA",
    "NOMBRE_NEGOCIO", "DASHBOARD_COLOR", "BOT_NOMBRE", "DIRECCION_NEGOCIO",
    "SUCURSALES", "DERIVAR_AL_CONFIRMAR", "MSG_DERIVACION_PEDIDO",
}


@router.get("/config")
async def obtener_configuracion():
    import json

    import config as cfg
    return {
        "SALUDO_BIENVENIDA": cfg.SALUDO,
        "AUTO_RESPUESTA": cfg.AUTO_RESPUESTA,
        "ALIAS_TRANSFERENCIA": cfg.ALIAS_TRANSFERENCIA,
        "NOMBRE_NEGOCIO": cfg.NOMBRE_NEGOCIO,
        "DASHBOARD_COLOR": cfg.DASHBOARD_COLOR,
        "BOT_NOMBRE": cfg.BOT_NOMBRE,
        "DIRECCION_NEGOCIO": cfg.DIRECCION_NEGOCIO,
        "SUCURSALES": json.dumps(cfg.SUCURSALES, ensure_ascii=False, indent=2) if cfg.SUCURSALES else "",
        "DERIVAR_AL_CONFIRMAR": cfg.DERIVAR_AL_CONFIRMAR,
        "MSG_DERIVACION_PEDIDO": cfg.MSG_DERIVACION_PEDIDO,
    }


@router.post("/config")
async def guardar_configuracion(request: Request):
    await verificar_api_key(request)
    body = await request.json()
    if "SUCURSALES" in body:
        import json
        texto = str(body["SUCURSALES"] or "").strip()
        if texto:
            try:
                datos = json.loads(texto)
            except json.JSONDecodeError as e:
                raise HTTPException(status_code=400, detail=f"Sucursales: JSON inválido ({e})")
            if not isinstance(datos, list) or not all(isinstance(s, dict) and str(s.get("id") or "").strip() for s in datos):
                raise HTTPException(status_code=400, detail='Sucursales: tiene que ser una lista de objetos, cada uno con "id"')
        body["SUCURSALES"] = texto
    for clave in _CONFIG_CLAVES:
        if clave in body:
            await guardar_config(f"config:{clave}", str(body[clave]))
    import config as _config
    await _config.recargar_configuracion()
    return {"ok": True}


@router.get("/config/knowledge")
async def obtener_knowledge():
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
    return {"ok": True}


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

    headers_meta = {"Authorization": f"Bearer {WA_ACCESS_TOKEN}"}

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
    return {"ok": True, "mensaje": f"Bot reanudado para {user_id}"}

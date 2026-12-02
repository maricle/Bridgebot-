"""Coexistencia de WhatsApp: conectar a la Cloud API el número que el negocio
ya usa en la app WhatsApp Business, sin dejar de usar la app.

GET  /coexistencia           → página con el Embedded Signup de Meta (v5, coexistencia
                               activada por defecto). Usa META_APP_ID y META_ES_CONFIG_ID.
POST /coexistencia/registro  → recibe el code y los ids del signup y completa el alta:
                               canje del code por el token del negocio, suscripción de
                               la app a la cuenta de WhatsApp y sincronización de
                               contactos e historial (una sola vez, dentro de las 24 hs).

No se registra el número (POST /register): en coexistencia ya está registrado.
"""

import json
import logging
import os

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from auth import verificar_api_key
from db import guardar_config

log = logging.getLogger(__name__)
router = APIRouter()

GRAPH_VERSION = os.environ.get("META_GRAPH_VERSION", "v27.0")
_GRAPH = f"https://graph.facebook.com/{GRAPH_VERSION}"

_HTML = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "static", "coexistencia-whatsapp.html")


@router.get("/coexistencia", response_class=HTMLResponse)
async def coexistencia():
    from config import NOMBRE_NEGOCIO
    with open(_HTML, encoding="utf-8") as f:
        html = f.read()
    valores = {
        "__META_APP_ID__": os.environ.get("META_APP_ID", ""),
        "__META_ES_CONFIG_ID__": os.environ.get("META_ES_CONFIG_ID", ""),
        "__GRAPH_VERSION__": GRAPH_VERSION,
        "__NOMBRE_NEGOCIO__": NOMBRE_NEGOCIO or "BridgeBot",
    }
    for marcador, valor in valores.items():
        # json.dumps escapa comillas y </script> para insertarlo seguro en el JS de la página
        html = html.replace(marcador, json.dumps(valor)[1:-1].replace("</", "<\\/"))
    return HTMLResponse(html)


async def _graph(client: httpx.AsyncClient, metodo: str, ruta: str, token: str = "",
                 **kwargs) -> dict:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    resp = await client.request(metodo, f"{_GRAPH}/{ruta}", headers=headers, timeout=30, **kwargs)
    datos = resp.json() if resp.content else {}
    if resp.status_code != 200:
        error = datos.get("error", {}).get("message") or resp.text[:200]
        raise HTTPException(status_code=502, detail=f"Meta {ruta.split('?')[0]}: {error}")
    return datos


@router.post("/coexistencia/registro")
async def coexistencia_registro(request: Request):
    await verificar_api_key(request)
    body = await request.json()
    code = (body.get("code") or "").strip()
    phone_number_id = str(body.get("phone_number_id") or "").strip()
    cuentas = body.get("messaging_account_ids") or ([body["waba_id"]] if body.get("waba_id") else [])
    waba_id = str(cuentas[0]).strip() if cuentas else ""
    if not code or not waba_id:
        raise HTTPException(status_code=400, detail="Faltan el code o la cuenta de WhatsApp del signup")

    app_id = os.environ.get("META_APP_ID", "")
    from config import APP_SECRET
    if not app_id or not APP_SECRET:
        raise HTTPException(status_code=500, detail="Faltan META_APP_ID o META_APP_SECRET")

    resultado: dict = {"waba_id": waba_id, "phone_number_id": phone_number_id}
    async with httpx.AsyncClient() as client:
        # 1. El code vence a los 5 minutos: canjearlo primero.
        token_resp = await _graph(client, "GET", "oauth/access_token", params={
            "client_id": app_id, "client_secret": APP_SECRET, "code": code,
        })
        token = token_resp["access_token"]
        await guardar_config("secreto:wa_token_coexistencia", token)

        # 2. Que los webhooks de esta cuenta lleguen a la app.
        await _graph(client, "POST", f"{waba_id}/subscribed_apps", token)
        resultado["app_suscripta"] = True

        # 3. Estado del número (debe quedar is_on_biz_app=true, platform_type=CLOUD_API).
        if phone_number_id:
            estado = await _graph(client, "GET", f"{phone_number_id}?fields=is_on_biz_app,platform_type,display_phone_number", token)
            resultado["numero"] = estado.get("display_phone_number")
            resultado["is_on_biz_app"] = estado.get("is_on_biz_app")
            resultado["platform_type"] = estado.get("platform_type")

            # 4. Sync de contactos y después de historial: una sola vez por alta y
            #    dentro de las 24 hs. Si falla, se informa pero no corta el alta.
            if estado.get("is_on_biz_app"):
                for sync_type in ("smb_app_state_sync", "history"):
                    try:
                        r = await _graph(client, "POST", f"{phone_number_id}/smb_app_data", token, json={
                            "messaging_product": "whatsapp", "sync_type": sync_type,
                        })
                        resultado[f"sync_{sync_type}"] = r.get("request_id", "ok")
                    except HTTPException as e:
                        resultado[f"sync_{sync_type}"] = f"error: {e.detail}"

    await guardar_config("wa:coexistencia", json.dumps(resultado, ensure_ascii=False))
    log.info("Coexistencia WhatsApp completada: %s", resultado)
    return {"ok": True, **resultado}

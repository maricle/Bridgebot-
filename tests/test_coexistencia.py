"""Alta de coexistencia de WhatsApp (Embedded Signup v5): página y registro."""

import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

import db
from routers import coexistencia


class FakeRequest:
    def __init__(self, payload: dict, headers: dict | None = None):
        self._payload = payload
        self.headers = headers or {}
        self.query_params = {}

    async def json(self):
        return self._payload


async def test_pagina_inserta_app_id_y_config_id(monkeypatch):
    monkeypatch.setenv("META_APP_ID", "123456")
    monkeypatch.setenv("META_ES_CONFIG_ID", "cfg-789")
    resp = await coexistencia.coexistencia()
    html = resp.body.decode()
    assert 'const APP_ID = "123456"' in html
    assert 'const CONFIG_ID = "cfg-789"' in html
    assert "__META_APP_ID__" not in html
    assert "version: 'v5'" in html


def _respuestas_meta(is_on_biz_app=True):
    def responder(client, metodo, ruta, token="", **kwargs):
        if ruta == "oauth/access_token":
            return {"access_token": "TOKEN-NEGOCIO"}
        if ruta.endswith("/subscribed_apps"):
            return {"success": True}
        if "?fields=" in ruta:
            return {"is_on_biz_app": is_on_biz_app, "platform_type": "CLOUD_API",
                    "display_phone_number": "+54 9 379 400-0000"}
        if ruta.endswith("/smb_app_data"):
            return {"request_id": f"req-{kwargs['json']['sync_type']}"}
        raise AssertionError(ruta)
    return responder


async def test_registro_canjea_suscribe_y_sincroniza(monkeypatch):
    monkeypatch.setenv("META_APP_ID", "123456")
    body = {"code": "CODE", "phone_number_id": "111", "messaging_account_ids": ["222"], "is_on_biz_app": True}
    with patch("routers.coexistencia._graph", new=AsyncMock(side_effect=_respuestas_meta())) as graph:
        resultado = await coexistencia.coexistencia_registro(FakeRequest(body))

    assert resultado["ok"] is True
    assert resultado["waba_id"] == "222"
    assert resultado["sync_smb_app_state_sync"] == "req-smb_app_state_sync"
    assert resultado["sync_history"] == "req-history"
    rutas = [c.args[2] for c in graph.call_args_list]
    # Contactos antes que historial, y nunca se registra el número (ya está registrado).
    assert rutas[:2] == ["oauth/access_token", "222/subscribed_apps"]
    assert not any(r.endswith("/register") for r in rutas)
    syncs = [c.kwargs["json"]["sync_type"] for c in graph.call_args_list if c.args[2].endswith("/smb_app_data")]
    assert syncs == ["smb_app_state_sync", "history"]
    assert await db.obtener_config("secreto:wa_token_coexistencia") == "TOKEN-NEGOCIO"
    assert json.loads(await db.obtener_config("wa:coexistencia"))["phone_number_id"] == "111"


async def test_registro_sin_coexistencia_no_sincroniza(monkeypatch):
    monkeypatch.setenv("META_APP_ID", "123456")
    body = {"code": "CODE", "phone_number_id": "111", "messaging_account_ids": ["222"]}
    with patch("routers.coexistencia._graph", new=AsyncMock(side_effect=_respuestas_meta(False))) as graph:
        resultado = await coexistencia.coexistencia_registro(FakeRequest(body))
    assert resultado["is_on_biz_app"] is False
    assert not any(c.args[2].endswith("/smb_app_data") for c in graph.call_args_list)


async def test_registro_sin_code_da_400(monkeypatch):
    monkeypatch.setenv("META_APP_ID", "123456")
    with pytest.raises(HTTPException) as exc:
        await coexistencia.coexistencia_registro(FakeRequest({"messaging_account_ids": ["222"]}))
    assert exc.value.status_code == 400

"""Configuración → WhatsApp / Instagram / Webhooks: credenciales de Meta editables desde el panel."""

import hashlib
import hmac
from unittest.mock import patch

import pytest
from fastapi import HTTPException

import config
import instagram
from db import borrar_config
from routers import dashboard_api

_CLAVE = {"X-Api-Key": "clave-secreta"}


class FakeRequest:
    def __init__(self, headers: dict | None = None, body: dict | None = None):
        self.headers = headers or {}
        self.query_params = {}
        self._body = body or {}

    async def json(self):
        return self._body


@pytest.fixture(autouse=True)
async def limpiar_canales():
    yield
    for clave in config.CANALES_CLAVES:
        await borrar_config(f"canal:{clave}")
    await config.recargar_configuracion()


async def _guardar(valores=None, restaurar=None):
    body = {"valores": valores or {}, "restaurar": restaurar or []}
    with patch("auth.BRIDGE_API_KEY", "clave-secreta"):
        return await dashboard_api.guardar_canales(FakeRequest(_CLAVE, body))


async def _leer():
    with patch("auth.BRIDGE_API_KEY", "clave-secreta"):
        return await dashboard_api.obtener_canales(FakeRequest(_CLAVE))


async def test_sin_api_key_da_401():
    with patch("auth.BRIDGE_API_KEY", "clave-secreta"):
        for endpoint in (dashboard_api.obtener_canales, dashboard_api.guardar_canales,
                         dashboard_api.probar_canales):
            with pytest.raises(HTTPException) as exc:
                await endpoint(FakeRequest())
            assert exc.value.status_code == 401


async def test_el_panel_pisa_a_railway_y_aplica_al_instante():
    assert (await _leer())["WA_ACCESS_TOKEN"]["origen"] == "env"
    await _guardar({"WA_ACCESS_TOKEN": "EAAnuevoTokenDelPanel9F2a", "WA_PHONE_ID": "1523429607517435"})

    assert config.WA_ACCESS_TOKEN == "EAAnuevoTokenDelPanel9F2a"
    assert config.WA_PHONE_ID == "1523429607517435"
    datos = await _leer()
    assert datos["WA_ACCESS_TOKEN"]["origen"] == "panel"
    assert datos["WA_PHONE_ID"]["valor"] == "1523429607517435"  # no es secreto


async def test_nunca_devuelve_el_token_completo():
    token = "EAAnuevoTokenDelPanel9F2a"
    await _guardar({"WA_ACCESS_TOKEN": token, "IG_ACCESS_TOKEN": "IGtokenLargo1234", "META_APP_SECRET": "secreto5678"})
    datos = await _leer()
    for clave in ("WA_ACCESS_TOKEN", "IG_ACCESS_TOKEN", "META_APP_SECRET"):
        assert datos[clave]["secreta"]
        assert datos[clave]["valor"].startswith("••")
    assert token not in str(datos)
    assert datos["WA_ACCESS_TOKEN"]["valor"].endswith("9F2a")


async def test_valor_vacio_no_cambia_nada():
    await _guardar({"WA_PHONE_ID": "111"})
    await _guardar({"WA_PHONE_ID": "  "})
    assert config.WA_PHONE_ID == "111"


async def test_volver_a_railway():
    original = config._CANALES_ENV["WA_PHONE_ID"]
    await _guardar({"WA_PHONE_ID": "999"})
    await _guardar(restaurar=["WA_PHONE_ID"])
    assert config.WA_PHONE_ID == original
    assert (await _leer())["WA_PHONE_ID"]["origen"] == "env"


async def test_clave_no_permitida_da_400():
    with pytest.raises(HTTPException) as exc:
        await _guardar({"ANTHROPIC_API_KEY": "x"})
    assert exc.value.status_code == 400


async def test_la_firma_de_meta_usa_el_app_secret_del_panel(monkeypatch):
    monkeypatch.setenv("SKIP_FIRMA", "false")
    await _guardar({"META_APP_SECRET": "secreto-nuevo-del-panel"})
    cuerpo = b'{"entry": []}'
    firma = "sha256=" + hmac.new(b"secreto-nuevo-del-panel", cuerpo, hashlib.sha256).hexdigest()
    assert instagram.verificar_firma(cuerpo, firma)
    firma_vieja = "sha256=" + hmac.new(config._CANALES_ENV["META_APP_SECRET"].encode(), cuerpo,
                                      hashlib.sha256).hexdigest()
    assert not instagram.verificar_firma(cuerpo, firma_vieja)


async def test_verify_token_del_panel_valida_el_webhook():
    from routers import webhooks_meta
    await _guardar({"META_VERIFY_TOKEN": "palabra-del-panel"})
    assert config.VERIFY_TOKEN == "palabra-del-panel"
    assert "config.VERIFY_TOKEN" in open(webhooks_meta.__file__, encoding="utf-8").read()


async def test_probar_no_muestra_el_token_aunque_meta_lo_repita():
    token = "EAAtokenInvalidoDePrueba77"
    await _guardar({"WA_ACCESS_TOKEN": token, "WA_PHONE_ID": "123"})

    class _Resp:
        status_code = 400
        def json(self):
            return {"error": {"message": f"Malformed access token {token}"}}

    async def _get(self, *a, **k):
        return _Resp()

    with patch("httpx.AsyncClient.get", new=_get), patch("auth.BRIDGE_API_KEY", "clave-secreta"):
        r = await dashboard_api.probar_canales(FakeRequest(_CLAVE))
    assert token not in str(r)
    assert "Malformed access token ••••••ba77" in r["whatsapp"]["detalle"]

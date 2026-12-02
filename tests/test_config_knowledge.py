"""/config/knowledge tiene precios y reglas internas: solo con la API key."""

from unittest.mock import patch

import pytest
from fastapi import HTTPException

from routers import dashboard_api


class FakeRequest:
    def __init__(self, headers: dict | None = None):
        self.headers = headers or {}
        self.query_params = {}


async def test_knowledge_sin_clave_da_401():
    with patch("auth.BRIDGE_API_KEY", "clave-secreta"):
        with pytest.raises(HTTPException) as exc:
            await dashboard_api.obtener_knowledge(FakeRequest())
    assert exc.value.status_code == 401


async def test_knowledge_con_clave_devuelve_los_archivos():
    with patch("auth.BRIDGE_API_KEY", "clave-secreta"):
        knowledge = await dashboard_api.obtener_knowledge(FakeRequest({"X-Api-Key": "clave-secreta"}))
    assert "agente.md" in knowledge

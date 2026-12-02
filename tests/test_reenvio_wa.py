"""Reenvío del webhook de WhatsApp a Odoo: mismo cuerpo y misma firma de Meta."""

from unittest.mock import AsyncMock, MagicMock, patch

from routers import webhooks_meta


async def test_reenvia_cuerpo_y_firma_sin_tocar(monkeypatch):
    monkeypatch.setenv("WA_WEBHOOK_REENVIO_URL", "https://odoo.test/whatsapp/webhook")
    cliente = MagicMock()
    cliente.post = AsyncMock(return_value=MagicMock(status_code=200))
    cliente.__aenter__ = AsyncMock(return_value=cliente)
    cliente.__aexit__ = AsyncMock(return_value=False)
    with patch("routers.webhooks_meta.httpx.AsyncClient", return_value=cliente):
        await webhooks_meta._reenviar_webhook_wa(b'{"a": 1}', "sha256=abc")
    args, kwargs = cliente.post.call_args
    assert args[0] == "https://odoo.test/whatsapp/webhook"
    assert kwargs["content"] == b'{"a": 1}'
    assert kwargs["headers"]["X-Hub-Signature-256"] == "sha256=abc"


async def test_sin_url_no_reenvia(monkeypatch):
    monkeypatch.delenv("WA_WEBHOOK_REENVIO_URL", raising=False)
    with patch("routers.webhooks_meta.httpx.AsyncClient") as cliente:
        await webhooks_meta._reenviar_webhook_wa(b"{}", "")
    cliente.assert_not_called()


async def test_error_de_odoo_no_rompe(monkeypatch):
    monkeypatch.setenv("WA_WEBHOOK_REENVIO_URL", "https://odoo.test/whatsapp/webhook")
    with patch("routers.webhooks_meta.httpx.AsyncClient", side_effect=RuntimeError("caído")):
        await webhooks_meta._reenviar_webhook_wa(b"{}", "")

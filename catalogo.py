"""Catálogo propio de BridgeBot (sin Odoo): productos con precio y stock, y
sabores disponibles/agotados. Lo carga la sucursal desde la pestaña Productos
del /dashboard.

- Si hay productos cargados, el bot usa este catálogo como lista de precios
  (reemplaza a knowledge/precios.md) y sabe qué está sin stock.
- Si hay sabores cargados, el bot ofrece solo los disponibles.
- Si no hay nada cargado, todo sigue funcionando como antes con el knowledge.
- Al registrar un pedido, cada item se vincula a su producto (producto_id) para
  que al confirmarlo se descuente el stock.
"""

import logging
import unicodedata

from db import listar_productos, listar_sabores

log = logging.getLogger(__name__)


def _formatear_precio(valor) -> str:
    try:
        return f"${float(valor):,.0f}".replace(",", ".")
    except (TypeError, ValueError):
        return "$0"


def _formatear_cantidad(valor) -> str:
    v = float(valor or 0)
    return str(int(v)) if v.is_integer() else f"{v:g}"


def sin_stock(producto: dict) -> bool:
    return bool(producto.get("controla_stock")) and float(producto.get("stock") or 0) <= 0


def stock_bajo(producto: dict) -> bool:
    return (bool(producto.get("controla_stock"))
            and not sin_stock(producto)
            and float(producto.get("stock") or 0) <= float(producto.get("stock_minimo") or 0))


async def contexto_catalogo() -> str:
    """Sección del system prompt con los productos reales. Devuelve "" si no
    hay productos cargados (el bot sigue usando precios.md)."""
    productos = await listar_productos()
    if not productos:
        return ""

    por_categoria: dict[str, list[str]] = {}
    for p in productos:
        linea = f"- {p['nombre']}: {_formatear_precio(p['precio'])}"
        if p.get("descripcion"):
            linea += f" — {p['descripcion']}"
        if sin_stock(p):
            linea += " — SIN STOCK (no se puede vender ahora)"
        por_categoria.setdefault(p.get("categoria") or "Otros", []).append(linea)

    texto = "\n\n## Catálogo y precios (datos reales del sistema, actualizados al momento)\n"
    for categoria, lineas in por_categoria.items():
        texto += f"\n### {categoria}\n" + "\n".join(lineas) + "\n"
    texto += (
        "\nUsá SOLO estos productos y precios. Si un producto está SIN STOCK, decilo con "
        "amabilidad y ofrecé una alternativa del catálogo — nunca lo incluyas en el pedido. "
        "Si piden algo que no está en el catálogo, decí que lo consultás con la sucursal."
    )
    return texto


async def contexto_sabores() -> str:
    """Sección del system prompt con los sabores disponibles y agotados.
    Devuelve "" si no hay sabores cargados (el bot usa los del knowledge)."""
    sabores = await listar_sabores()
    if not sabores:
        return ""
    disponibles = [s["nombre"] for s in sabores if s["disponible"]]
    agotados = [s["nombre"] for s in sabores if not s["disponible"]]
    texto = ("\n\n## Sabores (datos reales del sistema)\n### Sabores disponibles hoy\n"
             + (", ".join(disponibles) or "ninguno") + "\n")
    if agotados:
        texto += "\n### Sabores agotados hoy\n" + ", ".join(agotados) + "\n"
    texto += (
        "\nOfrecé SOLO los sabores disponibles. Si piden uno agotado o que no figura en "
        "estas listas, decí que hoy no hay y sugerí otros disponibles."
    )
    return texto


async def contexto_extraccion() -> str:
    """Lista de productos con id, para que la extracción del pedido vincule cada item."""
    productos = await listar_productos()
    if not productos:
        return ""
    return "\n".join(
        f"- id {p['id']}: {p['nombre']} ({_formatear_precio(p['precio'])})" for p in productos
    )


def _clave(texto: str) -> str:
    texto = (texto or "").replace("½", "1/2").replace("¼", "1/4").replace("¾", "3/4")
    sin_tildes = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return " ".join(sin_tildes.lower().split())


async def vincular_items(items: list[dict]) -> list[dict]:
    """Completa producto_id (y el precio, si la conversación no lo informó) en
    cada item, según el catálogo. Un id que no existe se descarta; sin id, se
    intenta por nombre exacto (sin tildes ni mayúsculas)."""
    productos = await listar_productos()
    if not productos:
        return items
    por_id = {p["id"]: p for p in productos}
    por_nombre = {_clave(p["nombre"]): p for p in productos}

    for it in items:
        try:
            pid = int(it.get("producto_id") or 0)
        except (TypeError, ValueError):
            pid = 0
        producto = por_id.get(pid) or por_nombre.get(_clave(it.get("producto", "")))
        it["producto_id"] = producto["id"] if producto else 0
        if producto:
            it["producto"] = producto["nombre"]
            if not it.get("precio_unitario"):
                it["precio_unitario"] = float(producto["precio"] or 0)
        else:
            log.info("Item sin producto del catálogo: %r", it.get("producto"))
    return items


def resumen_stock(productos: list[dict]) -> dict:
    controlados = [p for p in productos if p.get("controla_stock") and p.get("activo")]
    return {
        "sin_stock": [p["nombre"] for p in controlados if sin_stock(p)],
        "stock_bajo": [f"{p['nombre']} ({_formatear_cantidad(p['stock'])})" for p in controlados if stock_bajo(p)],
    }

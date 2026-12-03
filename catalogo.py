"""Catálogo de productos con precio, leído de Odoo.

Qué productos ve el bot se configura en knowledge/areas.json, clave "catalogo_odoo":

    "catalogo_odoo": {
      "solo_publicados": true,              # solo productos publicados en la web
      "categorias_web": [],                 # categorías de la web a incluir (vacío = todas)
      "excluir_categorias_web": [],         # categorías de la web a dejar afuera
      "iva_por_defecto": 21,                # % si el producto no tiene impuesto cargado
      "precio_minimo": 100                  # precios menores (0, 1...) se consideran sin precio
    }

Sin esa clave el bot no ve ningún producto de Odoo y usa solo precios.md.
La lista se guarda en memoria y en la tabla configuracion (para arrancar aunque
Odoo no responda) y se refresca cada 30 minutos.
"""

import json
import logging

log = logging.getLogger(__name__)

_CACHE_KEY = "catalogo_odoo:cache"
_productos: list[dict] = []


def configuracion() -> dict | None:
    import config
    cfg = config._AREAS_CONFIG.get("catalogo_odoo")
    return cfg if isinstance(cfg, dict) else None


def productos() -> list[dict]:
    return list(_productos)


def precio_final(producto: dict) -> int:
    """Precio de lista de Odoo + IVA, redondeado a pesos."""
    return round(float(producto["precio"]) * (1 + float(producto.get("iva") or 0) / 100))


def _pesos(valor: int) -> str:
    return f"${valor:,.0f}".replace(",", ".")


def texto_lista() -> str:
    """La lista de precios para el prompt, agrupada por categoría."""
    if not configuracion() or not _productos:
        return ""
    por_categoria: dict[str, list[str]] = {}
    for p in _productos:
        por_categoria.setdefault(p.get("categoria") or "Otros", []).append(
            f"- {p['nombre']} — {_pesos(precio_final(p))} IVA incluido (cód. #{p['id']})"
        )
    partes = ["Precios finales con IVA incluido, tomados de Odoo. Los códigos \"(cód. #...)\" "
              "son internos: nunca se los muestres al cliente."]
    for categoria, lineas in sorted(por_categoria.items()):
        partes.append(f"\n### {categoria}\n" + "\n".join(lineas))
    return "\n".join(partes)


async def cargar_cache() -> None:
    global _productos
    from db import obtener_config
    guardado = await obtener_config(_CACHE_KEY)
    if guardado:
        try:
            _productos = json.loads(guardado)
            log.info("Catálogo de Odoo cargado desde la base: %d productos", len(_productos))
        except json.JSONDecodeError:
            log.warning("Caché del catálogo de Odoo inválida, se ignora")


async def sincronizar() -> int | None:
    """Relee el catálogo de Odoo. Devuelve la cantidad de productos, o None si
    Odoo no respondió (en ese caso se mantiene la lista anterior)."""
    global _productos
    cfg = configuracion()
    if not cfg:
        _productos = []
        return 0
    from odoo_crm import leer_catalogo
    nuevos = await leer_catalogo(cfg)
    if nuevos is None:
        return None
    _productos = nuevos
    from db import guardar_config
    await guardar_config(_CACHE_KEY, json.dumps(nuevos, ensure_ascii=False))
    log.info("Catálogo de Odoo sincronizado: %d productos", len(nuevos))
    return len(nuevos)

"""Catálogo de productos con precio leído de Odoo (configuración catalogo_odoo)."""

from unittest.mock import patch

import catalogo
import config
import odoo_crm

_CFG = {"solo_publicados": True, "excluir_categorias_web": ["Servicios"], "iva_por_defecto": 21,
        "precio_minimo": 100}


class _SesionFalsa:
    async def __aenter__(self):
        return (None, 1)

    async def __aexit__(self, *a):
        return False


def _odoo_falso(llamadas):
    async def rpc(client, uid, model, method, args, kwargs=None):
        llamadas.append((model, method, args))
        if model == "product.public.category":
            return [{"id": 3, "name": "MDF y Materiales", "display_name": "MDF y Materiales"},
                    {"id": 5, "name": "Servicios", "display_name": "Servicios"}]
        if model == "account.tax":
            return [{"id": 27, "amount": 21.0, "amount_type": "percent", "price_include": False}]
        if model == "product.product":
            return [
                {"id": 4639, "display_name": "[20838] MDF 18 1830 X 2750 BLANCO", "default_code": "20838",
                 "lst_price": 109107.0, "taxes_id": [], "public_categ_ids": [3]},
                {"id": 4596, "display_name": "Biblioteca Minimalista", "default_code": False,
                 "lst_price": 195700.0, "taxes_id": [27], "public_categ_ids": []},
                {"id": 4653, "display_name": "Botiquin Para Armar", "default_code": False,
                 "lst_price": 1.0, "taxes_id": [27], "public_categ_ids": []},
            ]
        return []
    return rpc


async def test_leer_catalogo_filtra_y_calcula_iva():
    llamadas = []
    with patch("odoo_crm._execute_kw", new=_odoo_falso(llamadas)), \
         patch("odoo_crm._sesion", new=lambda: _SesionFalsa()):
        productos = await odoo_crm.leer_catalogo(_CFG)

    dominio = next(a[0] for m, met, a in llamadas if m == "product.product")
    assert ["is_published", "=", True] in dominio
    assert ["public_categ_ids", "not in", [5]] in dominio
    # El botiquín a $1 queda afuera por precio mínimo.
    assert [p["id"] for p in productos] == [4639, 4596]
    mdf = productos[0]
    assert mdf["nombre"] == "MDF 18 1830 X 2750 BLANCO"  # sin el [código] adelante
    assert mdf["iva"] == 21  # sin impuesto cargado → IVA por defecto
    assert catalogo.precio_final(mdf) == 132019
    assert mdf["categoria"] == "MDF y Materiales"


async def test_sincronizar_guarda_y_arma_la_lista_del_prompt():
    productos = [{"id": 4639, "nombre": "MDF Blanco", "codigo": "20838", "precio": 109107.0,
                  "iva": 21.0, "categoria": "MDF y Materiales"}]
    with patch.dict(config._AREAS_CONFIG, {"catalogo_odoo": _CFG}), \
         patch("odoo_crm.leer_catalogo", return_value=productos):
        assert await catalogo.sincronizar() == 1
        lista = catalogo.texto_lista()
        prompt = config.get_system_prompt(canal="whatsapp")
    assert "MDF Blanco — $132.019 IVA incluido (cód. #4639)" in lista
    # Con catálogo, la lista va en el prompt aunque no pregunten precio.
    assert "(cód. #4639)" in prompt


async def test_si_odoo_no_responde_se_mantiene_el_catalogo():
    catalogo._productos = [{"id": 1, "nombre": "X", "precio": 1000, "iva": 21, "categoria": "Otros"}]
    with patch.dict(config._AREAS_CONFIG, {"catalogo_odoo": _CFG}), \
         patch("odoo_crm.leer_catalogo", return_value=None):
        assert await catalogo.sincronizar() is None
    assert catalogo.productos()[0]["id"] == 1
    catalogo._productos = []


async def test_sin_configuracion_no_hay_catalogo():
    with patch.dict(config._AREAS_CONFIG, {}, clear=True):
        assert await catalogo.sincronizar() == 0
        assert catalogo.texto_lista() == ""

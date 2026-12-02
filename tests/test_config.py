"""
Tests de detección de áreas y routing Odoo contra el knowledge/areas.json
real de Clever CNC (migrado desde el _detectar_flujo hardcodeado de
groq_ai.py a config.detectar_areas()).
"""

import config


def test_detectar_areas_laqueado():
    assert config.detectar_areas("necesito lacar una pieza") == ["laqueado"]


def test_detectar_areas_corte_cnc():
    areas = config.detectar_areas("quiero cotizar un corte cnc")
    assert "corte_cnc" in areas


def test_detectar_areas_sin_match():
    assert config.detectar_areas("hola, buenos días") == []


def test_resolver_destino_odoo_default():
    # Clever es single-company: ninguna área define "odoo_destino",
    # así que siempre debe caer al destino por defecto.
    areas = config.detectar_areas("necesito laqueado")
    assert config.resolver_destino_odoo(areas) == "default"


def test_resolver_destino_odoo_sin_areas():
    assert config.resolver_destino_odoo([]) == "default"


def test_comprar_placas_no_activa_el_flujo_de_corte():
    # "placa" era keyword de corte_cnc: un pedido de placas terminaba en el flujo de corte.
    assert config.detectar_areas("quiero 6 placas de mdf crudo") == ["placas"]


def test_placas_cargan_la_lista_de_precios_sin_preguntar_precio():
    assert config.area_incluye_precios(config.detectar_areas("necesito placas de osb"))


def test_areas_a_medida_se_derivan():
    derivables = {a["id"] for a in config.areas_a_derivar()}
    assert {"corte_cnc", "laqueado", "pinturas", "carteleria", "grabado_laser", "impresion_3d"} <= derivables
    assert "placas" not in derivables and "muebles" not in derivables


def test_keywords_por_palabra_completa():
    # "placa" no debe matchear "placard" (puertas de placard → laqueado, no placas).
    assert config.detectar_areas("quiero laquear unas puertas de placard") == ["laqueado"]


def test_keywords_aceptan_plural_pero_no_otras_palabras():
    assert config._contiene_keyword("quiero lonas y vinilos", "lona")
    assert config._contiene_keyword("necesito 3 placas", "placa")
    assert not config._contiene_keyword("soy de ledesma", "led")
    assert not config._contiene_keyword("hola soy estela", "tela")

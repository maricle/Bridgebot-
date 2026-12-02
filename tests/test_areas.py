"""Detección de áreas por keyword y flags de área (incluir_precios / derivar),
con áreas de prueba — no depende del areas.json de ningún negocio."""

from unittest.mock import patch

import config

_AREAS_PRUEBA = {
    "lonas": {"id": "lonas", "nombre": "Lonas", "keywords": ["lona", "led"], "incluir_precios": True},
    "a_medida": {"id": "a_medida", "nombre": "Trabajos a medida", "keywords": ["corporea"], "derivar": True},
}


def test_keyword_acepta_plural():
    assert config._contiene_keyword("quiero 3 lonas", "lona")
    assert config._contiene_keyword("tienen vinilos?", "vinilo")


def test_keyword_no_matchea_dentro_de_otra_palabra():
    assert not config._contiene_keyword("soy de ledesma", "led")
    assert not config._contiene_keyword("hola soy estela", "tela")
    assert not config._contiene_keyword("puertas de placard", "placa")


def test_detectar_areas_y_flags():
    with patch.dict(config._AREAS, _AREAS_PRUEBA, clear=True):
        areas = config.detectar_areas("necesito lonas para el local")
        assert areas == ["lonas"]
        assert config.area_incluye_precios(areas)
        assert [a["id"] for a in config.areas_a_derivar()] == ["a_medida"]
        assert "Trabajos a medida" in config.get_system_prompt(canal="whatsapp")

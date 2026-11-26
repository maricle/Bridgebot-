from utils import id_whatsapp


def test_id_whatsapp_agrega_9_movil_argentino():
    assert id_whatsapp("+54 370 4305889") == "5493704305889"


def test_id_whatsapp_sin_codigo_de_pais():
    assert id_whatsapp("3704305889") == "5493704305889"
    assert id_whatsapp("03704305889") == "5493704305889"


def test_id_whatsapp_ya_normalizado_no_cambia():
    assert id_whatsapp("5493704305889") == "5493704305889"


def test_id_whatsapp_otros_paises_no_cambian():
    assert id_whatsapp("+1 415 555 0100") == "14155550100"
    assert id_whatsapp("+598 99 123 456") == "59899123456"

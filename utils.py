def solo_digitos(texto: str) -> str:
    """Extrae solo los dígitos de un string — normaliza teléfonos con
    distinto formato (espacios, guiones, prefijo +54, etc.)."""
    return "".join(c for c in (texto or "") if c.isdigit())


def id_whatsapp(telefono: str) -> str:
    """Normaliza un teléfono argentino al formato con el que Meta identifica al
    remitente de WhatsApp (549 + área + número, sin 0 ni 15).

    Odoo suele tener los teléfonos como "+54 370 4305889" (sin el 9 móvil), pero
    cuando ese cliente escribe, Meta lo manda como "5493704305889". Si no se
    normaliza, la orden notificada queda guardada en un usuario distinto al que
    después escribe, y sus mensajes no llegan al chatter de la orden."""
    d = solo_digitos(telefono)
    if len(d) == 12 and d.startswith("54") and not d.startswith("549"):
        return "549" + d[2:]
    if len(d) == 11 and d.startswith("0"):
        return "549" + d[1:]
    if len(d) == 10 and not d.startswith("0"):
        return "549" + d
    return d


def sufijo_telefono(telefono: str, n: int = 10) -> str:
    """Últimos `n` dígitos de un teléfono — ignora prefijos de país y
    formato, para poder matchear el mismo número guardado de formas distintas."""
    digitos = solo_digitos(telefono)
    return digitos[-n:] if len(digitos) >= n else digitos

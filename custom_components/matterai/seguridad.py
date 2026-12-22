"""Arreglos de seguridad que se pueden aplicar desde el panel central (gestión → Casas → Arreglar).

Bloqueo tras intentos fallidos: Home Assistant trae el bloqueo de IP prendido pero sin límite
(login_attempts_threshold = -1), así que nunca bloquea a nadie. El límite se lee en cada intento
fallido, por eso se puede poner con Home Assistant andando, sin tocar configuration.yaml.
Queda guardado en la casa y se vuelve a poner en cada arranque.
"""

from __future__ import annotations

import logging
import warnings

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

_LOGGER = logging.getLogger(__name__)
LIMITE_INTENTOS = 5
_STORE_KEY = "matterai_seguridad"


def _store(hass: HomeAssistant) -> Store:
    return Store(hass, 1, _STORE_KEY)


def _poner_limite(hass: HomeAssistant, limite: int) -> str | None:
    """Pone el límite de intentos. Devuelve un error legible o None si quedó puesto."""
    http = getattr(hass, "http", None)
    if http is None:
        return "Home Assistant no tiene el servidor web listo"
    from homeassistant.components.http.ban import KEY_BAN_MANAGER, KEY_LOGIN_THRESHOLD  # noqa: PLC0415

    if http.app.get(KEY_BAN_MANAGER) is None:
        return ("El bloqueo de IP está apagado en configuration.yaml (http: ip_ban_enabled: false): "
                "hay que prenderlo a mano y reiniciar")
    actual = http.app.get(KEY_LOGIN_THRESHOLD) or -1
    if actual > 0:
        return None  # ya tenía un límite propio: se respeta
    with warnings.catch_warnings():
        # aiohttp avisa que la app ya arrancó; el valor igual se lee en cada intento fallido
        warnings.simplefilter("ignore")
        try:
            http.app[KEY_LOGIN_THRESHOLD] = limite
        except Exception as err:  # noqa: BLE001 - una versión futura de aiohttp podría no dejar
            return f"Esta versión de Home Assistant no deja cambiarlo andando ({err}): poner http: login_attempts_threshold: {limite} en configuration.yaml"
    return None


async def async_arreglar(hass: HomeAssistant, fix: str) -> dict:
    if fix != "ip_ban":
        return {"command": "secure", "ok": False, "message": "Arreglo desconocido"}
    err = _poner_limite(hass, LIMITE_INTENTOS)
    if err:
        return {"command": "secure", "ok": False, "message": err}
    await _store(hass).async_save({"ip_ban": LIMITE_INTENTOS})
    return {"command": "secure", "ok": True,
            "message": f"Bloqueo prendido: una IP queda bloqueada después de {LIMITE_INTENTOS} intentos fallidos"}


async def async_reaplicar(hass: HomeAssistant) -> None:
    """Al arrancar: si se pidió el bloqueo alguna vez, se vuelve a poner."""
    data = await _store(hass).async_load() or {}
    if data.get("ip_ban"):
        err = _poner_limite(hass, int(data["ip_ban"]))
        if err:
            _LOGGER.warning("No pude volver a poner el bloqueo de intentos: %s", err)

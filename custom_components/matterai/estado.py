"""Aviso fijo con el estado de la casa (como la notificación persistente de la app de Home Assistant).

En los celulares que lo prenden (app MatterAI → Opciones → Notificaciones), queda una notificación fija mientras haya
algo para mirar: el portón o la cochera abiertos, una cerradura sin trabar, la alarma armada o disparada. Con botones
para **cerrar** o **trabar** sin abrir la app (nunca para abrir ni desarmar: eso pide la app, con huella si está puesta).
Cuando todo queda cerrado y la alarma desarmada, la notificación se saca sola.

Va por el mismo camino que los avisos (notify.mobile_app_<equipo> → panel central → Firebase): con un canal silencioso
y «avisar una sola vez», así cada cambio la actualiza sin sonar.
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import slugify

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

TAG = "mae_estado"
PREFIX = "MAEST"
ACCESS_DC = ("gate", "garage")
ALARM_TXT = {"armed_away": "armada (fuera)", "armed_home": "armada (en casa)", "armed_night": "armada (noche)",
             "armed_vacation": "armada (vacaciones)", "armed_custom_bypass": "armada", "arming": "armándose", "pending": "por dispararse"}


def _name(hass: HomeAssistant, eid: str) -> str:
    s = hass.states.get(eid)
    return str((s.attributes.get("friendly_name") if s else None) or eid.split(".", 1)[-1].replace("_", " "))


class EstadoFijo:
    """Arma el estado, lo manda a los equipos que lo tienen prendido y atiende sus botones."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._unsubs: list = []
        self._later = None
        self._sent: dict[str, str] = {}  # notify -> firma de lo último mandado ('' = nada en pantalla)

    # ── qué se muestra ──
    def _allowed(self, eid: str) -> bool:
        try:
            from .selection import is_allowed  # noqa: PLC0415

            return is_allowed(self.hass, eid)
        except Exception:  # noqa: BLE001
            return True

    def relevant(self, eid: str) -> bool:
        d = eid.split(".", 1)[0]
        if d in ("lock", "alarm_control_panel"):
            return True
        if d == "cover":
            s = self.hass.states.get(eid)
            return bool(s and s.attributes.get("device_class") in ACCESS_DC)
        return False

    def items(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for s in self.hass.states.async_all(("cover", "lock", "alarm_control_panel")):
            eid, st = s.entity_id, s.state
            if not self.relevant(eid) or not self._allowed(eid):
                continue
            n = _name(self.hass, eid)
            if eid.startswith("cover.") and st in ("open", "opening"):
                out.append({"t": f"{n} abierto", "btn": ("Cerrar " + n)[:30], "act": f"{PREFIX}|close|{eid}", "k": 1})
            elif eid.startswith("lock.") and st in ("unlocked", "open", "opening", "unlocking"):
                out.append({"t": f"{n} sin trabar", "btn": ("Trabar " + n)[:30], "act": f"{PREFIX}|lock|{eid}", "k": 2})
            elif eid.startswith("alarm_control_panel."):
                if st == "triggered":
                    out.insert(0, {"t": "¡Se disparó la alarma!", "k": 0})
                elif st in ALARM_TXT:
                    out.append({"t": f"Alarma {ALARM_TXT[st]}", "k": 3})
        return sorted(out, key=lambda x: x["k"])

    def payload(self) -> dict[str, Any] | None:
        it = self.items()
        if not it:
            return None
        actions = [{"action": x["act"], "title": x["btn"]} for x in it if x.get("act")][:2]
        actions.append({"action": "URI", "title": "Abrir la app", "uri": "/"})
        alarma = any(x["k"] == 0 for x in it)
        return {
            "title": "Tu casa" if not alarma else "¡Alarma!",
            "message": " · ".join(x["t"] for x in it),
            "data": {
                "tag": TAG, "persistent": "true", "sticky": "true", "alert_once": "false" if alarma else "true",
                "channel": "Alarma de la casa" if alarma else "Estado de la casa", "importance": "high" if alarma else "low",
                "color": "#e5484d" if alarma else "#f2b766", "actions": actions,
            },
        }

    # ── a quién ──
    def targets(self) -> list[str]:
        from .app_devices import _rt_devices, app_entries  # noqa: PLC0415

        ad = _rt_devices(self.hass)
        out = []
        for e in app_entries(self.hass):
            dev = e.data.get("device_id") or ""
            if not (ad and (ad.devices.get(dev) or {}).get("estado")):
                continue
            name = f"mobile_app_{slugify(e.data.get('device_name') or '')}"
            if self.hass.services.has_service("notify", name):
                out.append(name)
        return out

    async def _send_to(self, name: str, p: dict[str, Any] | None) -> None:
        sig = "" if p is None else repr((p["title"], p["message"], p["data"]["actions"]))
        if self._sent.get(name, "") == sig and name in self._sent:
            return
        self._sent[name] = sig
        data = {"message": "clear_notification", "data": {"tag": TAG}} if p is None else p
        try:
            await self.hass.services.async_call("notify", name, data, blocking=False)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Estado fijo a %s: %s", name, err)

    async def async_push(self, only: str | None = None, force: bool = False) -> None:
        p = self.payload()
        for name in self.targets():
            if only and name != only:
                continue
            if force:
                self._sent.pop(name, None)
            await self._send_to(name, p)

    async def async_clear(self, name: str) -> None:
        self._sent.pop(name, None)
        await self._send_to(name, None)

    # ── escuchar ──
    def start(self) -> None:
        self._unsubs.append(self.hass.bus.async_listen(EVENT_STATE_CHANGED, self._on_state))
        self._unsubs.append(self.hass.bus.async_listen("mobile_app_notification_action", self._on_action))

        # al arrancar Home Assistant: lo que haya abierto se vuelve a mandar (sin esperar a que algo cambie)
        @callback
        def _boot(_now: Any) -> None:
            self.hass.async_create_task(self.async_push())

        self._unsubs.append(async_call_later(self.hass, 60, _boot))

    def stop(self) -> None:
        for u in self._unsubs:
            u()
        self._unsubs.clear()
        if self._later:
            self._later()
            self._later = None

    @callback
    def _on_state(self, event: Event) -> None:
        eid = event.data.get("entity_id") or ""
        if not eid.startswith(("cover.", "lock.", "alarm_control_panel.")):
            return
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if old is not None and new is not None and old.state == new.state:
            return
        if not self.relevant(eid):
            return
        # varios cambios seguidos (el portón pasa por «abriendo» y «abierto») → un solo envío
        if self._later:
            self._later()

        @callback
        def _go(_now: Any) -> None:
            self._later = None
            self.hass.async_create_task(self.async_push())

        self._later = async_call_later(self.hass, 2, _go)

    @callback
    def _on_action(self, event: Event) -> None:
        parts = str((event.data or {}).get("action") or "").split("|")
        if len(parts) != 3 or parts[0] != PREFIX:
            return
        what, eid = parts[1], parts[2]
        # sólo cerrar y trabar: abrir o desarmar desde la notificación no (lo pide la app, con huella si está puesta)
        if what == "close" and eid.startswith("cover.") and self.relevant(eid):
            self.hass.async_create_task(self.hass.services.async_call("cover", "close_cover", {"entity_id": eid}, blocking=False))
        elif what == "lock" and eid.startswith("lock."):
            self.hass.async_create_task(self.hass.services.async_call("lock", "lock", {"entity_id": eid}, blocking=False))


def _rt(hass: HomeAssistant) -> EstadoFijo | None:
    return (hass.data.get(DOMAIN) or {}).get("estado")


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/app/estado", vol.Required("device_id"): str, vol.Optional("on"): bool})
@websocket_api.async_response
async def ws_app_estado(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """La app prende o apaga el aviso fijo de ESTE equipo (sin «on»: dice cómo está)."""
    from .app_devices import _rt_devices, app_entries  # noqa: PLC0415

    ad, est = _rt_devices(hass), _rt(hass)
    entry = next((e for e in app_entries(hass) if e.data.get("device_id") == msg["device_id"]), None)
    if ad is None or est is None or entry is None:
        connection.send_error(msg["id"], "not_found", "Este equipo todavía no está registrado en la casa")
        return
    # sólo el dueño del equipo (o el instalador)
    if entry.data.get("user_id") != connection.user.id and not connection.user.is_admin:
        connection.send_error(msg["id"], "unauthorized", "No es tu equipo")
        return
    p = ad.devices.setdefault(msg["device_id"], {})
    if "on" in msg:
        p["estado"] = bool(msg["on"])
        ad._save()  # noqa: SLF001
        name = f"mobile_app_{slugify(entry.data.get('device_name') or '')}"
        if p["estado"]:
            await est.async_push(only=name, force=True)
        else:
            await est.async_clear(name)
    connection.send_result(msg["id"], {"on": bool(p.get("estado"))})


WS_COMMANDS = (ws_app_estado,)

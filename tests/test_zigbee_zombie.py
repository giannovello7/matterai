"""Zigbee2MQTT «zombie»: online, sin errores, pero no llega nada de ningún equipo → se reinicia solo (con freno)."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

from homeassistant.util import dt as dt_util

from custom_components.matterai.watchdog import MANUAL, OK, RECOVERING, SERVICES, Tracked, Watchdog

BASE = "zigbee2mqtt-green2"


def _wd(hass, hours_ago: float = 3) -> tuple[Watchdog, MagicMock]:
    client = MagicMock()
    client.addons.restart_addon = AsyncMock()
    wd = Watchdog(hass, client_factory=lambda: client)
    z = next(s for s in SERVICES if s.key == "zigbee2mqtt")
    wd.tracked["zigbee2mqtt"] = Tracked(z, "45df7312_zigbee2mqtt", "Zigbee2MQTT", "zigbee2mqtt", addon_state="started")
    t0 = dt_util.utcnow() - timedelta(hours=hours_ago)
    wd.started_at = t0
    wd.bridges[BASE] = {"state": "online", "since": t0}
    wd._listen_devices(BASE)
    wd.traffic[BASE]["sub_at"] = t0
    return wd, client


def _talk(wd: Watchdog, start, n: int, every_s: int = 60) -> None:
    for i in range(n):
        wd.on_device(BASE, "Presence baño", now=start + timedelta(seconds=i * every_s))


def _steady(wd: Watchdog, until) -> None:
    """25 horas seguidas con un mensaje por minuto (sensores de presencia) hasta `until`."""
    _talk(wd, until - timedelta(hours=25), 25 * 60 + 1)


async def _run(wd: Watchdog, now) -> None:
    t = wd.tracked["zigbee2mqtt"]
    await wd._async_service(wd._client(), t, now, 1, False)


async def test_casa_que_habla_y_se_calla_se_reinicia(hass) -> None:
    wd, client = _wd(hass, hours_ago=30)
    now = dt_util.utcnow()
    _steady(wd, now - timedelta(minutes=20))  # constante hasta hace 20 min
    assert wd.talks(BASE, now)
    await _run(wd, now)
    client.addons.restart_addon.assert_awaited_once_with("45df7312_zigbee2mqtt")
    s = wd._svc("zigbee2mqtt")
    assert s["zombie_total"] == 1 and len(s["zombie_at"]) == 1
    assert "no llega nada" in s["zombie_last"]["why"]


async def test_sigue_hablando_no_se_toca(hass) -> None:
    wd, client = _wd(hass, hours_ago=30)
    now = dt_util.utcnow()
    _steady(wd, now - timedelta(minutes=2))  # el último hace 2 min
    await _run(wd, now)
    client.addons.restart_addon.assert_not_awaited()
    assert wd.tracked["zigbee2mqtt"].status == OK


async def test_casa_callada_no_se_reinicia(hass) -> None:
    wd, client = _wd(hass, hours_ago=30)
    now = dt_util.utcnow()
    _talk(wd, now - timedelta(hours=2), 5, every_s=900)  # pocos equipos a pila: silencio normal
    await _run(wd, now)
    client.addons.restart_addon.assert_not_awaited()


async def test_ordenes_y_retenidos_no_cuentan(hass) -> None:
    wd, _ = _wd(hass, hours_ago=30)
    now = dt_util.utcnow()
    for sub in ("bridge/state", "luz/set", "luz/availability", "luz/get"):
        wd.on_device(BASE, sub, now=now)
    wd.on_device(BASE, "luz", retain=True, now=now)
    assert wd.traffic[BASE]["last"] is None


async def test_no_en_los_primeros_minutos(hass) -> None:
    wd, client = _wd(hass, hours_ago=30)
    now = dt_util.utcnow()
    _steady(wd, now - timedelta(minutes=20))
    wd.started_at = now - timedelta(minutes=4)  # recién arrancó HA
    await _run(wd, now)
    client.addons.restart_addon.assert_not_awaited()


async def test_freno_30_min_y_tres_en_dos_horas(hass) -> None:
    wd, client = _wd(hass, hours_ago=30)
    now = dt_util.utcnow()
    _steady(wd, now - timedelta(minutes=20))
    t = wd.tracked["zigbee2mqtt"]
    await _run(wd, now)  # 1.º
    assert client.addons.restart_addon.await_count == 1
    await _run(wd, now + timedelta(minutes=15))  # recién reiniciado: espera
    assert client.addons.restart_addon.await_count == 1 and t.status == RECOVERING
    await _run(wd, now + timedelta(minutes=31))  # 2.º
    await _run(wd, now + timedelta(minutes=62))  # 3.º
    assert client.addons.restart_addon.await_count == 3
    await _run(wd, now + timedelta(minutes=93))  # ya van 3 en 2 horas: no más
    assert client.addons.restart_addon.await_count == 3
    assert t.status == MANUAL and "Zigbee caído, revisar el coordinador" in t.detail
    wd._svc("zigbee2mqtt")["down_since"] = (now - timedelta(minutes=93)).isoformat()  # alerts() mira la hora real
    assert any(a["level"] == "critical" for a in wd.alerts())


async def test_vuelve_y_avisa_que_se_reinicio(hass) -> None:
    wd, client = _wd(hass, hours_ago=30)
    now = dt_util.utcnow()
    _steady(wd, now - timedelta(minutes=20))
    await _run(wd, now)
    wd.on_device(BASE, "Presence baño", now=now + timedelta(minutes=2))  # volvió
    await _run(wd, now + timedelta(minutes=3))
    assert wd.tracked["zigbee2mqtt"].status == OK
    notes = [a for a in wd.alerts() if a["key"].endswith(":zombie")]
    assert notes and "se reinició solo" in notes[0]["text"] and notes[0]["level"] == "warning"
    assert wd.as_dict()["services"][0]["zombie_restarts"] == 1


async def test_casa_de_switches_de_noche_no_se_reinicia(hass) -> None:
    """Mucho uso de día (60 mensajes por hora) y a la noche nada: el silencio es normal, no se toca."""
    wd, client = _wd(hass, hours_ago=30)
    now = dt_util.utcnow()
    _talk(wd, now - timedelta(hours=8), 300)  # de 8 a 3 horas atrás: uno por minuto
    assert not wd.talks(BASE, now)
    await _run(wd, now)
    client.addons.restart_addon.assert_not_awaited()


async def test_un_silencio_normal_hace_olvidar(hass) -> None:
    """Aprendió que era constante, pero un día hubo 20 min de silencio y volvió solo: deja de vigilar."""
    wd, client = _wd(hass, hours_ago=30)
    now = dt_util.utcnow()
    _steady(wd, now - timedelta(minutes=40))
    assert wd.talks(BASE, now)
    wd.on_device(BASE, "Llave cocina", now=now - timedelta(minutes=20))  # 20 min callada y volvió sola
    assert not wd.talks(BASE, now)
    await _run(wd, now)
    client.addons.restart_addon.assert_not_awaited()

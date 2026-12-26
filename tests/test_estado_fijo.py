"""Aviso fijo con el estado de la casa: qué muestra, a quién va, cuándo se saca y qué hacen sus botones."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.matterai.estado import EstadoFijo, TAG


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


async def test_que_muestra(hass):
    est = EstadoFijo(hass)
    assert est.payload() is None  # todo cerrado: nada
    hass.states.async_set("cover.porton", "open", {"device_class": "gate", "friendly_name": "Portón"})
    hass.states.async_set("cover.living", "open", {"device_class": "curtain", "friendly_name": "Cortina"})  # una cortina no cuenta
    hass.states.async_set("lock.entrada", "unlocked", {"friendly_name": "Puerta"})
    hass.states.async_set("alarm_control_panel.casa", "armed_away", {})
    p = est.payload()
    assert p["message"] == "Portón abierto · Puerta sin trabar · Alarma armada (fuera)"
    d = p["data"]
    assert d["tag"] == TAG and d["persistent"] == "true" and d["importance"] == "low" and d["alert_once"] == "true"
    assert [a["action"] for a in d["actions"]] == ["MAEST|close|cover.porton", "MAEST|lock|lock.entrada", "URI"]
    # alarma disparada: primero, con sonido
    hass.states.async_set("alarm_control_panel.casa", "triggered", {})
    p = est.payload()
    assert p["message"].startswith("¡Se disparó la alarma!") and p["data"]["importance"] == "high"


async def test_a_quien_y_cuando_se_saca(hass):
    calls = async_mock_service(hass, "notify", "mobile_app_mi_cel")
    est = EstadoFijo(hass)
    est.targets = lambda: ["mobile_app_mi_cel"]
    hass.states.async_set("cover.porton", "open", {"device_class": "garage", "friendly_name": "Cochera"})
    await est.async_push()
    await est.async_push()  # lo mismo otra vez: no se vuelve a mandar
    await hass.async_block_till_done()
    assert len(calls) == 1 and calls[0].data["message"] == "Cochera abierto"
    hass.states.async_set("cover.porton", "closed", {"device_class": "garage", "friendly_name": "Cochera"})
    await est.async_push()
    await hass.async_block_till_done()
    assert calls[-1].data["message"] == "clear_notification" and calls[-1].data["data"]["tag"] == TAG


async def test_botones_solo_cierran_y_traban(hass):
    close = async_mock_service(hass, "cover", "close_cover")
    open_ = async_mock_service(hass, "cover", "open_cover")
    lock = async_mock_service(hass, "lock", "lock")
    est = EstadoFijo(hass)
    est.start()
    hass.states.async_set("cover.porton", "open", {"device_class": "gate"})
    hass.bus.async_fire("mobile_app_notification_action", {"action": "MAEST|close|cover.porton"})
    hass.bus.async_fire("mobile_app_notification_action", {"action": "MAEST|lock|lock.entrada"})
    hass.bus.async_fire("mobile_app_notification_action", {"action": "MAEST|open|cover.porton"})  # abrir: no
    await hass.async_block_till_done()
    est.stop()
    assert len(close) == 1 and len(lock) == 1 and not open_
    _ = SimpleNamespace

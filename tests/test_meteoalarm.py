"""Avisos de AEMET a través de MeteoAlarm, como reserva si AEMET OpenData no responde."""
from datetime import datetime, timezone

import pytest

import fetch_weather_dash as f


def _entrada(nivel_ma, evento, zona, onset, expires, msg="Alert", idioma="es-ES"):
    return {"alert": {"msgType": msg, "identifier": "x", "info": [{
        "language": idioma, "event": evento, "headline": f"{evento}. {zona}", "description": "Rachas de 80 km/h.",
        "onset": onset, "expires": expires, "severity": "Moderate",
        "parameter": [{"valueName": "awareness_level", "value": nivel_ma}, {"valueName": "awareness_type", "value": "1; Wind"}],
        "area": [{"areaDesc": zona, "geocode": [{"valueName": "EMMA_ID", "value": "ES247"}]}],
    }]}}


def test_convierte_los_avisos_de_meteoalarm():
    datos = {"warnings": [
        _entrada("3; orange; Severe", "Aviso de vientos de nivel naranja", "Litoral norte de Valencia",
                 "2027-01-02T03:00:00+01:00", "2027-01-02T17:59:59+01:00"),
        _entrada("2; yellow; Moderate", "Aviso de costeros de nivel amarillo", "Costa - Litoral norte de Valencia",
                 "2027-01-02T00:00:00+01:00", "2027-01-02T15:59:59+01:00"),
        _entrada("1; green; Minor", "Aviso de nieblas de nivel verde", "Litoral norte de Valencia",
                 "2027-01-02T00:00:00+01:00", "2027-01-02T23:59:59+01:00"),
        _entrada("3; orange; Severe", "Severe wind warning", "Litoral norte de Valencia",
                 "2027-01-02T03:00:00+01:00", "2027-01-02T17:59:59+01:00", idioma="en-GB"),
        _entrada("2; yellow; Moderate", "Aviso de lluvias de nivel amarillo", "Litoral norte de Valencia",
                 "2027-01-02T03:00:00+01:00", "2027-01-02T17:59:59+01:00", msg="Cancel"),
    ]}
    avisos = f.avisos_de_meteoalarm(datos)
    assert [(a["nivel"], a["fenomeno"]) for a in avisos] == [("naranja", "vientos"), ("amarillo", "costeros")]
    ahora = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
    zona = f.avisos_para_zona(avisos, "Litoral norte de Valencia", ahora)
    assert len(zona) == 2  # la zona costera «Costa - …» también cuenta como la de AEMET
    assert zona[0]["inicio"] == datetime.fromisoformat("2027-01-02T00:00:00+01:00")
    assert f.avisos_de_meteoalarm({}) == []


def test_reserva_si_aemet_no_responde(monkeypatch):
    monkeypatch.setattr(f, "obtener_avisos", lambda area: (_ for _ in ()).throw(RuntimeError("504 Gateway Timeout")))
    monkeypatch.setattr(f, "obtener_avisos_meteoalarm", lambda: ["aviso"])
    assert f.obtener_avisos_con_reserva("77") == (["aviso"], "MeteoAlarm")
    monkeypatch.setattr(f, "obtener_avisos", lambda area: [])
    assert f.obtener_avisos_con_reserva("77") == ([], "AEMET")
    # Si fallan los dos, se lanza el error de AEMET.
    monkeypatch.setattr(f, "obtener_avisos", lambda area: (_ for _ in ()).throw(RuntimeError("504 Gateway Timeout")))
    monkeypatch.setattr(f, "obtener_avisos_meteoalarm", lambda: (_ for _ in ()).throw(RuntimeError("caído")))
    with pytest.raises(RuntimeError, match="504"):
        f.obtener_avisos_con_reserva("77")


def test_el_recuadro_dice_de_donde_vienen():
    assert "vía MeteoAlarm" in f.construir_banner_avisos([], "Zona", fuente="MeteoAlarm")
    assert "vía MeteoAlarm" not in f.construir_banner_avisos([], "Zona")

"""Nombre propio del viento en Valencia (Llevant, Ponent, Garbí...)."""
import pandas as pd

import fetch_weather_dash as f


def _hora(texto):
    return pd.Timestamp(texto)


def test_nombres_por_sector_y_calma():
    assert f.nombre_viento("E")["nombre"] == "Llevant" and f.nombre_viento("E")["castellano"] == "levante"
    assert f.nombre_viento("O")["nombre"] == "Ponent" and f.nombre_viento("NO")["nombre"] == "Mestral"
    assert f.nombre_viento("N")["nombre"] == "Tramuntana" and f.nombre_viento("SO")["nombre"] == "Llebeig"
    assert f.nombre_viento("C")["nombre"] == "Calma" and f.nombre_viento("E", velocidad=0.5)["nombre"] == "Calma"
    assert f.nombre_viento("") is None and f.nombre_viento(None) is None


def test_garbi_es_la_brisa_marina_de_las_tardes_calidas():
    tarde_julio = _hora("2026-07-15 16:00")
    assert f.nombre_viento("SE", 14, tarde_julio)["nombre"] == "Garbí"
    assert f.nombre_viento("E", 14, tarde_julio)["nombre"] == "Garbí"
    assert f.nombre_viento("SE", 40, tarde_julio)["nombre"] == "Xaloc"  # demasiado fuerte para ser la brisa
    assert f.nombre_viento("SE", 14, _hora("2026-07-15 03:00"))["nombre"] == "Xaloc"  # de noche
    assert f.nombre_viento("E", 14, _hora("2026-12-15 16:00"))["nombre"] == "Llevant"  # en invierno
    assert f.nombre_viento("SO", 14, tarde_julio)["nombre"] == "Llebeig"  # en Valencia el garbí no es el SO


def test_ponent_calido_y_html():
    calor = f.nombre_viento("O", 30, _hora("2026-08-10 15:00"), temperatura=38)
    assert calor["nombre"] == "Ponent" and calor["nota"] == "calor seco de tierra"
    assert f.nombre_viento("O", 30, _hora("2026-01-10 15:00"), temperatura=12)["nota"] == ""
    html = f.html_nombre_viento("E")
    assert '<span class="nombre-viento" title="Levante: viento del este' in html and ">Llevant</span>" in html
    assert f.texto_nombre_viento("E") == "Llevant (levante)" and f.texto_nombre_viento("C") == "Calma"
    assert f.html_nombre_viento("X") == ""


def test_en_las_tarjetas_de_prediccion():
    hoy = pd.Timestamp.now(tz=f.ZONA_HORARIA).normalize().tz_localize(None)
    df = pd.DataFrame({"fecha": [hoy, hoy + pd.Timedelta(days=1)], "tmax": [20, 21], "tmin": [10, 11],
                       "prob_precip": [0, 0], "viento_max": [20, 5], "racha_max": [45, None], "viento_dir": ["E", "C"]})
    html = f.construir_tarjetas_pronostico(df)
    assert "20–45 km/h E · <span class=\"nombre-viento\"" in html and ">Llevant</span>" in html
    assert ">Calma</span>" in html
    assert '<p class="dia-nombre">Hoy</p>' in html and '<p class="dia-nombre">Mañana</p>' in html

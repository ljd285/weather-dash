"""Previsiones pasadas de los modelos (Open-Meteo, Previous Runs)."""
import pandas as pd
import requests

import previsiones_historicas as ph


def _crudo(horas_por_dia=24, dias=2):
    horas = pd.date_range("2026-11-01", periods=24 * dias, freq="h")
    horario = {"time": [h.strftime("%Y-%m-%dT%H:%M") for h in horas]}
    for codigo in ("ecmwf_ifs025", "icon_seamless", "meteofrance_seamless", "gfs_seamless"):
        for n in range(1, 7):
            temp = [10.0 + (h.hour == 15) * 8 - (h.hour == 5) * 3 for h in horas]  # máx 18, mín 7
            prec = [0.5 if h.hour in (3, 4) else 0.0 for h in horas]
            horario[f"temperature_2m_previous_day{n}_{codigo}"] = temp
            horario[f"precipitation_previous_day{n}_{codigo}"] = prec
    return {"hourly": horario}


def test_agrega_a_diario_y_calcula_emision():
    df = ph.a_dataframe(_crudo())
    assert list(df.columns) == ["emitida", "fuente", "fecha", "antelacion", "tmax", "tmin", "lluvia"]
    assert len(df) == 4 * 6 * 2
    fila = df[(df.fuente == "ECMWF") & (df.antelacion == 3) & (df.fecha == "2026-11-02")].iloc[0]
    assert fila.emitida == pd.Timestamp("2026-10-30")
    assert (fila.tmax, fila.tmin, fila.lluvia) == (18.0, 7.0, 1.0)


def test_descarta_dias_con_pocas_horas():
    crudo = _crudo(dias=1)
    for clave in crudo["hourly"]:
        if clave != "time":
            crudo["hourly"][clave] = [None] * 10 + crudo["hourly"][clave][10:]  # 14 horas: no llega al mínimo
    assert ph.a_dataframe(crudo).empty


def test_modelo_ausente_no_rompe():
    crudo = _crudo()
    for clave in [k for k in crudo["hourly"] if k.endswith("gfs_seamless")]:
        del crudo["hourly"][clave]
    assert set(ph.a_dataframe(crudo).fuente) == {"ECMWF", "ICON", "Météo-France"}


def test_respuesta_vacia():
    assert ph.a_dataframe({}).empty


ESTACION = {"idema": "9999", "lat": 39.5, "lon": -0.4}


def test_un_tramo_fallido_no_pierde_los_demas(monkeypatch):
    monkeypatch.setattr(ph, "PAUSA_S", 0)
    monkeypatch.setattr(ph, "DIAS_TRAMO", 2)
    pedidos = []

    def falso(lat, lon, inicio, fin):
        pedidos.append(inicio)
        if len(pedidos) == 2:
            raise requests.RequestException("tiempo agotado")
        crudo = _crudo(dias=2)
        horas = pd.date_range(str(inicio), periods=48, freq="h")
        crudo["hourly"]["time"] = [h.strftime("%Y-%m-%dT%H:%M") for h in horas]
        return crudo

    monkeypatch.setattr(ph, "descargar_tramo", falso)
    tabla, fallos = ph.descargar_estacion(ESTACION, pd.Timestamp("2026-11-01").date(), pd.Timestamp("2026-11-06").date())
    assert fallos == 1 and len(pedidos) == 3
    assert sorted(tabla.fecha.dt.strftime("%m-%d").unique()) == ["11-01", "11-02", "11-05", "11-06"]


def test_no_repite_los_tramos_ya_descargados(monkeypatch):
    monkeypatch.setattr(ph, "PAUSA_S", 0)
    monkeypatch.setattr(ph, "DIAS_TRAMO", 2)
    existente = ph.a_dataframe(_crudo(dias=2))  # 1 y 2 de noviembre
    pedidos = []

    def falso(lat, lon, inicio, fin):
        pedidos.append(inicio)
        crudo = _crudo(dias=2)
        horas = pd.date_range(str(inicio), periods=48, freq="h")
        crudo["hourly"]["time"] = [h.strftime("%Y-%m-%dT%H:%M") for h in horas]
        return crudo

    monkeypatch.setattr(ph, "descargar_tramo", falso)
    tabla, fallos = ph.descargar_estacion(ESTACION, pd.Timestamp("2026-11-01").date(), pd.Timestamp("2026-11-04").date(), existente)
    assert fallos == 0 and [str(d) for d in pedidos] == ["2026-11-03"]
    assert tabla.fecha.nunique() == 4

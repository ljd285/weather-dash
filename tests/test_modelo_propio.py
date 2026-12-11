"""Modelo propio: consenso de los modelos aprendido de sus errores pasados."""
import json

import numpy as np
import pandas as pd

import fetch_weather_dash as f
import modelo_propio as m

HOY = pd.Timestamp("2026-12-10")
SESGOS = {"ECMWF": -1.8, "ICON": -1.0, "Météo-France": -1.3, "GFS": -1.5}


def _datos(tmp_path, dias=120, sin_meteofrance_desde=4):
    """Previsiones pasadas de 4 modelos con sesgo conocido y lo medido."""
    rng = np.random.default_rng(1)
    inicio = HOY - pd.Timedelta(days=dias)
    filas, medido = [], []
    for i in range(dias - 1):
        fecha = inicio + pd.Timedelta(days=i)
        real = 20 + 8 * np.sin(i / 20)
        medido.append({"fecha": fecha.strftime("%Y-%m-%d"), "tmax": f"{real:.1f}".replace(".", ","), "tmin": f"{real - 8:.1f}".replace(".", ",")})
        for n in range(1, 7):
            for fuente, sesgo in SESGOS.items():
                if fuente == "Météo-France" and n >= sin_meteofrance_desde:
                    continue
                e = rng.normal(0, 0.8 + 0.2 * n)
                filas.append({"emitida": fecha - pd.Timedelta(days=n), "fuente": fuente, "fecha": fecha, "antelacion": n,
                              "tmax": real + sesgo + e, "tmin": real - 8 + sesgo + e, "lluvia": 0.0})
    pd.DataFrame(filas).to_csv(tmp_path / "previsiones_historicas_X.csv", index=False)
    (tmp_path / "historico_X.json").write_text(json.dumps(medido), encoding="utf-8")


def _nuevas(tmax_por_modelo, antelaciones=(1, 5)):
    filas = []
    for n in antelaciones:
        for fuente, v in tmax_por_modelo.items():
            if fuente == "Météo-France" and n >= 4:
                continue
            filas.append({"emitida": HOY, "fuente": fuente, "fecha": HOY + pd.Timedelta(days=n), "antelacion": n,
                          "tmax": v, "tmin": v - 8, "lluvia": 0.0})
    filas.append({"emitida": HOY, "fuente": "AEMET", "fecha": HOY + pd.Timedelta(days=1), "antelacion": 1,
                  "tmax": 99.0, "tmin": 99.0, "lluvia": 60.0})
    return pd.DataFrame(filas)


def test_corrige_el_sesgo_de_los_modelos(tmp_path):
    _datos(tmp_path)
    # los cuatro modelos dicen lo que dirían con una realidad de 22 °C
    nuevas = _nuevas({fuente: 22 + sesgo for fuente, sesgo in SESGOS.items()})
    propias = m.previsiones_modelo_propio("X", nuevas, None, HOY, str(tmp_path))
    assert list(propias.columns) == m.COLUMNAS
    assert set(propias["fuente"]) == {"Modelo propio"}
    # una por día previsto, también a 5 días, cuando falta Météo-France
    assert sorted(propias["antelacion"]) == [1, 5]
    assert (propias["tmax"] - 22).abs().max() < 0.6 and (propias["tmin"] - 14).abs().max() < 0.6
    assert propias["lluvia"].isna().all()  # no predice lluvia


def test_no_usa_a_aemet_y_sin_datos_no_inventa(tmp_path):
    _datos(tmp_path)
    nuevas = _nuevas({fuente: 22 + sesgo for fuente, sesgo in SESGOS.items()})
    propias = m.previsiones_modelo_propio("X", nuevas, None, HOY, str(tmp_path))
    assert propias["tmax"].max() < 30  # el 99 de AEMET no entra
    assert m.previsiones_modelo_propio("sin_datos", nuevas, None, HOY, str(tmp_path)).empty
    assert m.previsiones_modelo_propio("X", pd.DataFrame(), None, HOY, str(tmp_path)).empty
    solo_aemet = nuevas[nuevas["fuente"] == "AEMET"]
    assert m.previsiones_modelo_propio("X", solo_aemet, None, HOY, str(tmp_path)).empty


def test_pocos_datos_o_un_solo_modelo_no_dan_prevision(tmp_path):
    _datos(tmp_path, dias=8)  # menos de MIN_ENTRENO previsiones
    nuevas = _nuevas({fuente: 22 + sesgo for fuente, sesgo in SESGOS.items()})
    assert m.previsiones_modelo_propio("X", nuevas, None, HOY, str(tmp_path)).empty
    _datos(tmp_path)
    un_modelo = nuevas[nuevas["fuente"] == "ICON"]
    assert m.previsiones_modelo_propio("X", un_modelo, None, HOY, str(tmp_path)).empty


def test_no_entrena_con_dias_que_aun_no_han_pasado(tmp_path):
    _datos(tmp_path)
    tabla = m.tabla_entrenamiento("X", None, HOY, str(tmp_path))
    assert tabla["fecha"].max() < HOY and tabla["r_tmax"].notna().all()


def test_lo_medido_prefiere_lo_validado_y_completa_con_lo_provisional(tmp_path):
    (tmp_path / "historico_X.json").write_text(json.dumps([{"fecha": "2026-12-01", "tmax": "20,5", "tmin": "10,0"}]), encoding="utf-8")
    reales = pd.DataFrame({"fecha": pd.to_datetime(["2026-12-01", "2026-12-02"]), "tmax": [99.0, 21.0], "tmin": [99.0, 11.0]})
    medido = m.lo_medido("X", reales, str(tmp_path)).set_index("fecha")
    assert medido.loc["2026-12-01", "tmax"] == 20.5 and medido.loc["2026-12-02", "tmax"] == 21.0


def test_ridge_propio_recupera_una_relacion_lineal():
    rng = np.random.default_rng(0)
    X = rng.normal(size=(200, 3))
    y = 2 + X @ np.array([1.0, -0.5, 0.25])
    mx, my, w = m._ajustar(X, y, alpha=1e-9)
    assert np.allclose(w, [1.0, -0.5, 0.25], atol=1e-4) and np.isclose(my - mx @ w, 2, atol=1e-4)


def test_aparece_en_el_archivo_y_en_el_bloque_de_acierto(tmp_path, monkeypatch):
    monkeypatch.setattr(f, "CACHE_DIR", str(tmp_path))
    _datos(tmp_path)
    ayer = HOY - pd.Timedelta(days=1)
    nuevas = _nuevas({fuente: 22 + sesgo for fuente, sesgo in SESGOS.items()})
    nuevas = nuevas.assign(emitida=ayer, fecha=lambda d: d["fecha"] - pd.Timedelta(days=1), antelacion=lambda d: d["antelacion"])
    propias = m.previsiones_modelo_propio("X", nuevas, None, ayer, str(tmp_path))
    archivo = f.archivar_previsiones("X", pd.concat([nuevas, propias], ignore_index=True), ayer)
    assert "Modelo propio" in set(archivo["fuente"])
    reales = f.dias_reales(pd.DataFrame({"fecha": [HOY], "tmax": [22.0], "tmin": [14.0], "prec": [0.0]}), pd.DataFrame())
    verif = f.verificar_previsiones(archivo, reales, HOY + pd.Timedelta(days=1))
    propia = verif[verif["fuente"] == "Modelo propio"]
    assert len(propia) == 1 and abs(propia.iloc[0]["err_tmax"]) < 0.6 and pd.isna(propia.iloc[0]["acierto_lluvia"])
    bloque = f.construir_bloque_acierto(verif, reales, HOY + pd.Timedelta(days=1), ayer)
    assert "Modelo propio" in bloque

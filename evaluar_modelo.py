"""
Evalúa si un modelo propio (consenso ponderado de los modelos, con
corrección de sesgo) mejora a cada modelo por separado. Solo informa: no
toca el dashboard.

Compara las previsiones de data/previsiones_historicas_<idema>.csv (los
cuatro modelos, meses de historia) con lo medido en data/historico_<idema>.json.
Validación temporal: para cada mes se entrena solo con los anteriores.
Si existe data/previsiones_<idema>.csv, añade la comparación con AEMET en
los días que ya tiene.

    python evaluar_modelo.py   # escribe data/evaluacion_modelo.md

Necesita scikit-learn (no está en requirements.txt: solo lo usa este script).
"""
import json
import os

import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge

CACHE_DIR = "data"
MODELOS = ["ECMWF", "ICON", "Météo-France", "GFS"]
MIN_ENTRENO = 60  # filas mínimas para entrenar


def _num(serie):
    return pd.to_numeric(serie.astype(str).str.replace(",", "."), errors="coerce")


def cargar(idema):
    """Una fila por (emisión, fecha, antelación) con la previsión de cada
    fuente en columnas y lo medido (r_tmax, r_tmin, r_prec)."""
    real = pd.DataFrame(json.load(open(os.path.join(CACHE_DIR, f"historico_{idema}.json"), encoding="utf-8")))
    real = pd.DataFrame({"fecha": pd.to_datetime(real.fecha), "r_tmax": _num(real.tmax),
                         "r_tmin": _num(real.tmin), "r_prec": _num(real.prec)})
    partes = [pd.read_csv(os.path.join(CACHE_DIR, f"previsiones_historicas_{idema}.csv"), parse_dates=["emitida", "fecha"])]
    ruta_aemet = os.path.join(CACHE_DIR, f"previsiones_{idema}.csv")
    if os.path.exists(ruta_aemet):
        propias = pd.read_csv(ruta_aemet, parse_dates=["emitida", "fecha"])
        partes.append(propias[propias.fuente == "AEMET"])
    p = pd.concat(partes, ignore_index=True)
    ancho = p.pivot_table(index=["emitida", "fecha", "antelacion"], columns="fuente", values=["tmax", "tmin", "lluvia"])
    ancho.columns = [f"{v}_{f}" for v, f in ancho.columns]
    return ancho.reset_index().merge(real, on="fecha").sort_values("emitida").reset_index(drop=True)


def _sesgo(train, var, fuente):
    return float((train[f"{var}_{fuente}"] - train[f"r_{var}"]).mean())


def predecir(train, test, var, fuentes):
    """Previsiones de test para cada candidato (dict nombre -> array)."""
    cols = [f"{var}_{f}" for f in fuentes]
    sesgos = {f: _sesgo(train, var, f) for f in fuentes}
    salida = {f: test[f"{var}_{f}"].to_numpy() for f in fuentes}
    salida["Media simple"] = test[cols].mean(axis=1).to_numpy()
    corregidas = np.column_stack([test[f"{var}_{f}"].to_numpy() - sesgos[f] for f in fuentes])
    salida["Media corregida de sesgo"] = corregidas.mean(axis=1)
    media_tr = train[cols].mean(axis=1)
    X = train[cols].sub(media_tr, axis=0).assign(ant=train.antelacion)
    r = Ridge(alpha=10).fit(X, train[f"r_{var}"] - media_tr)
    media_te = test[cols].mean(axis=1)
    Xt = test[cols].sub(media_te, axis=0).assign(ant=test.antelacion)
    salida["Modelo propio (Ridge)"] = (media_te + r.predict(Xt)).to_numpy()
    return salida


def evaluar(tabla, var, fuentes):
    """MAE y sesgo de cada candidato, validando por meses (entrena con los
    anteriores). Devuelve (DataFrame, filas evaluadas)."""
    completa = tabla.dropna(subset=[f"{var}_{f}" for f in fuentes] + [f"r_{var}"]).copy()
    completa["mes"] = completa.fecha.dt.to_period("M")
    filas = []
    for mes in sorted(completa.mes.unique()):
        # solo se entrena con días ya conocidos en el momento de emitir
        test = completa[completa.mes == mes]
        train = completa[completa.fecha < test.emitida.min()]
        if len(train) < MIN_ENTRENO:
            continue
        for nombre, valores in predecir(train, test, var, fuentes).items():
            err = valores - test[f"r_{var}"].to_numpy()
            filas.append(pd.DataFrame({"modelo": nombre, "ant": test.antelacion.to_numpy(), "err": err}))
    if not filas:
        return pd.DataFrame(), 0
    todo = pd.concat(filas)
    resumen = todo.groupby("modelo").err.agg(MAE=lambda s: s.abs().mean(), sesgo="mean")
    n = int((todo.modelo == "Modelo propio (Ridge)").sum())
    return resumen.sort_values("MAE").round(2), n


def informe():
    from config import STATIONS
    md = ["# Evaluación del modelo propio", "",
          "Error medio absoluto (MAE, °C) y sesgo fuera de muestra: cada mes se predice entrenando solo con los anteriores.", ""]
    for est in STATIONS:
        idema = est["idema"]
        try:
            tabla = cargar(idema)
        except (OSError, ValueError, KeyError) as e:
            md += [f"## {est['nombre']} ({idema})", "", f"Sin datos: {e}", ""]
            continue
        md += [f"## {est['nombre']} ({idema})", "",
               f"{tabla.fecha.min().date()} → {tabla.fecha.max().date()}, {len(tabla)} previsiones comparadas con lo medido.", ""]
        grupos = [("Cuatro modelos", MODELOS)]
        if "tmax_AEMET" in tabla:
            grupos.append(("Con AEMET (solo desde que se archiva su previsión)", MODELOS + ["AEMET"]))
        for titulo, fuentes in grupos:
            for var, rotulo in (("tmax", "Máxima"), ("tmin", "Mínima")):
                res, n = evaluar(tabla, var, fuentes)
                md += [f"### {titulo} · {rotulo} (n = {n})", ""]
                md += [res.to_markdown() if not res.empty else "Datos insuficientes.", ""]
    return "\n".join(md)


if __name__ == "__main__":
    texto = informe()
    with open(os.path.join(CACHE_DIR, "evaluacion_modelo.md"), "w", encoding="utf-8") as f:
        f.write(texto)
    print(texto)

"""
Modelo propio de temperatura: un consenso ponderado de ECMWF, ICON,
Météo-France y GFS que aprende de sus errores pasados en cada estación.

Es una regresión ridge sobre la media de los modelos disponibles ese día:
parte de la media y la corrige con cuánto se separa cada modelo de ella y
con la antelación de la previsión (así corrige también el sesgo). Se
entrena en cada ejecución con:

  - data/previsiones_historicas_<idema>.csv: las previsiones pasadas de los
    modelos (workflow «Evaluar modelo propio»),
  - data/previsiones_<idema>.csv: las que se archivan cada día,

frente a lo que midió la estación (data/historico_<idema>.json y los días
provisionales). La evaluación con validación temporal está en
data/evaluacion_modelo.md. No predice lluvia: hay muy pocos días lluviosos
para aprender nada fiable.

Solo usa numpy (ya instalado con pandas); no hace falta scikit-learn.
"""
import json
import os

import numpy as np
import pandas as pd

NOMBRE = "Modelo propio"
FUENTES = ["ECMWF", "ICON", "Météo-France", "GFS"]
VARIABLES = ("tmax", "tmin")
ALPHA = 10.0  # fuerza de la regularización ridge
MIN_ENTRENO = 60  # previsiones mínimas con las que entrenar un modelo
COLUMNAS = ["emitida", "fuente", "fecha", "antelacion", "tmax", "tmin", "lluvia"]


def _num(serie):
    return pd.to_numeric(serie.astype(str).str.replace(",", "."), errors="coerce")


def lo_medido(idema, reales=None, cache_dir="data"):
    """Máxima y mínima medidas cada día: los datos diarios validados de
    AEMET guardados y, para los días que aún no tienen, `reales`."""
    partes = []
    ruta = os.path.join(cache_dir, f"historico_{idema}.json")
    if os.path.exists(ruta):
        with open(ruta, encoding="utf-8") as f:
            h = pd.DataFrame(json.load(f))
        if not h.empty:
            partes.append(pd.DataFrame({"fecha": pd.to_datetime(h["fecha"]), "tmax": _num(h["tmax"]), "tmin": _num(h["tmin"])}))
    if reales is not None and not reales.empty:
        partes.append(reales[["fecha", "tmax", "tmin"]].assign(fecha=lambda d: pd.to_datetime(d["fecha"])))
    if not partes:
        return pd.DataFrame(columns=["fecha", "tmax", "tmin"])
    return pd.concat(partes, ignore_index=True).drop_duplicates("fecha", keep="first")


def tabla_entrenamiento(idema, reales, hoy, cache_dir="data"):
    """Una fila por (emisión, fecha, antelación) con la previsión de cada
    modelo en columnas (tmax_ECMWF...) y lo medido (r_tmax, r_tmin)."""
    partes = []
    for nombre in (f"previsiones_historicas_{idema}.csv", f"previsiones_{idema}.csv"):
        ruta = os.path.join(cache_dir, nombre)
        if os.path.exists(ruta):
            d = pd.read_csv(ruta, parse_dates=["emitida", "fecha"])
            partes.append(d[d["fuente"].isin(FUENTES)])
    medido = lo_medido(idema, reales, cache_dir)
    if not partes or medido.empty:
        return pd.DataFrame()
    p = pd.concat(partes, ignore_index=True).drop_duplicates(["emitida", "fuente", "fecha"], keep="last")
    p = p[p["fecha"] < hoy]
    if p.empty:
        return pd.DataFrame()
    ancho = p.pivot_table(index=["emitida", "fecha", "antelacion"], columns="fuente", values=list(VARIABLES))
    ancho.columns = [f"{v}_{f}" for v, f in ancho.columns]
    medido = medido.rename(columns={"tmax": "r_tmax", "tmin": "r_tmin"})
    return ancho.reset_index().merge(medido, on="fecha")


def _rasgos(valores, antelacion):
    """(n, k) previsiones de los modelos + (n,) antelación -> rasgos y media."""
    media = valores.mean(axis=1)
    return np.column_stack([valores - media[:, None], antelacion]), media


def _ajustar(X, y, alpha=ALPHA):
    """Regresión ridge con término independiente (el independiente no se penaliza)."""
    mx, my = X.mean(axis=0), y.mean()
    Xc = X - mx
    w = np.linalg.solve(Xc.T @ Xc + alpha * np.eye(X.shape[1]), Xc.T @ (y - my))
    return mx, my, w


class ModeloPropio:
    """Entrena, cuando hace falta, un modelo por variable y por conjunto de
    modelos disponibles: a más antelación algunos no dan previsión."""

    def __init__(self, tabla):
        self.tabla = tabla
        self._coef = {}

    def _coeficientes(self, var, fuentes):
        clave = (var, tuple(fuentes))
        if clave not in self._coef:
            self._coef[clave] = None
            if not self.tabla.empty and all(f"{var}_{f}" in self.tabla for f in fuentes):
                cols = [f"{var}_{f}" for f in fuentes]
                t = self.tabla.dropna(subset=[*cols, f"r_{var}"])
                if len(t) >= MIN_ENTRENO:
                    X, media = _rasgos(t[cols].to_numpy(float), t["antelacion"].to_numpy(float))
                    self._coef[clave] = _ajustar(X, t[f"r_{var}"].to_numpy(float) - media)
        return self._coef[clave]

    def predecir(self, fila, var):
        """Previsión de `var` para una fila con tmax_/tmin_ de cada modelo y
        `antelacion`, o None si no hay al menos dos modelos o datos para entrenar."""
        fuentes = [f for f in FUENTES if pd.notna(fila.get(f"{var}_{f}"))]
        if len(fuentes) < 2:
            return None
        coef = self._coeficientes(var, fuentes)
        if coef is None:
            return None
        mx, my, w = coef
        valores = np.array([[float(fila[f"{var}_{f}"]) for f in fuentes]])
        X, media = _rasgos(valores, np.array([float(fila["antelacion"])]))
        return float(media[0] + my + (X[0] - mx) @ w)


def previsiones_modelo_propio(idema, nuevas, reales, hoy, cache_dir="data"):
    """Previsión del modelo propio para las previsiones de hoy (`nuevas`, en
    el formato del archivo), en ese mismo formato y sin lluvia."""
    vacia = pd.DataFrame(columns=COLUMNAS)
    if nuevas is None or nuevas.empty:
        return vacia
    modelos = nuevas[nuevas["fuente"].isin(FUENTES)]
    if modelos.empty:
        return vacia
    modelo = ModeloPropio(tabla_entrenamiento(idema, reales, hoy, cache_dir))
    ancho = modelos.pivot_table(index=["emitida", "fecha", "antelacion"], columns="fuente", values=list(VARIABLES))
    ancho.columns = [f"{v}_{f}" for v, f in ancho.columns]
    filas = []
    for fila in ancho.reset_index().to_dict("records"):
        valores = {var: modelo.predecir(fila, var) for var in VARIABLES}
        if all(v is None for v in valores.values()):
            continue
        filas.append({"emitida": fila["emitida"], "fuente": NOMBRE, "fecha": fila["fecha"], "antelacion": fila["antelacion"],
                      "tmax": None if valores["tmax"] is None else round(valores["tmax"], 1),
                      "tmin": None if valores["tmin"] is None else round(valores["tmin"], 1), "lluvia": None})
    return pd.DataFrame(filas, columns=COLUMNAS)

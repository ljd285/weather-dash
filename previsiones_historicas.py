"""
Previsiones pasadas de los modelos (ECMWF, ICON, Météo-France, GFS) para
cada estación, desde la API «Previous Runs» de Open-Meteo (gratuita, sin
clave). Para cada día previsto da lo que decía el modelo 1 a 6 días antes.

Sirve para entrenar y evaluar un modelo propio con meses de historia sin
esperar a que se acumulen, ya que data/previsiones_<idema>.csv solo empieza
el día en que se activó el archivo diario. AEMET no se puede reconstruir
así: su predicción pasada no está publicada.

Salida: data/previsiones_historicas_<idema>.csv, con las mismas columnas
que data/previsiones_<idema>.csv (emitida, fuente, fecha, antelacion,
tmax, tmin, lluvia; la lluvia en mm).

    python previsiones_historicas.py [AAAA-MM-DD]

El inicio por defecto es el primer día con datos validados de AEMET
(data/historico_<idema>.json): antes no hay con qué comparar.
"""
import json
import os
import sys
import time
from datetime import date, timedelta

import pandas as pd
import requests

from fetch_weather_dash import ANTELACIONES, COLUMNAS_PREVISIONES, MODELOS

URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
CACHE_DIR = "data"
DIAS_TRAMO = 30  # la API es lenta con tramos largos: 90 días agotaban el tiempo de espera
TIMEOUT_S = 150
PAUSA_S = 8  # entre peticiones, para no agotar el límite gratuito
HORAS_MINIMAS = 20  # horas con dato para dar el máximo/mínimo/total de un día
VARIABLES_HORARIAS = ("temperature_2m", "precipitation")


def ruta_salida(idema):
    return os.path.join(CACHE_DIR, f"previsiones_historicas_{idema}.csv")


def inicio_por_defecto(idema):
    try:
        with open(os.path.join(CACHE_DIR, f"historico_{idema}.json"), encoding="utf-8") as f:
            return min(date.fromisoformat(d["fecha"]) for d in json.load(f))
    except (OSError, ValueError, KeyError):
        return date.today() - timedelta(days=365)


def descargar_tramo(lat, lon, inicio, fin):
    """Respuesta cruda de Open-Meteo para [inicio, fin]. Reintenta con
    espera creciente si el servidor pide frenar (429) o no responde."""
    horarias = [f"{v}_previous_day{n}" for v in VARIABLES_HORARIAS for n in ANTELACIONES]
    parametros = {
        "latitude": lat, "longitude": lon, "hourly": ",".join(horarias),
        "models": ",".join(codigo for codigo, _, _ in MODELOS),
        "start_date": inicio.isoformat(), "end_date": fin.isoformat(),
        "timezone": "Europe/Madrid",
    }
    for intento in range(4):
        try:
            resp = requests.get(URL, params=parametros, timeout=TIMEOUT_S)
            if resp.status_code == 429 or (resp.status_code == 400 and "limit" in resp.text.lower()):
                raise requests.RequestException(resp.text[:200])
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as e:
            if intento == 3:
                raise
            print(f"  reintento ({e})", flush=True)
            time.sleep(30 * (intento + 1))


def a_dataframe(crudo):
    """Respuesta horaria -> filas diarias (emitida, fuente, fecha,
    antelacion, tmax, tmin, lluvia). Un día se da solo con HORAS_MINIMAS
    horas de dato; así no sale un «máximo» de medio día."""
    horario = (crudo or {}).get("hourly", {})
    horas = pd.to_datetime(horario.get("time", []))
    filas = []
    for codigo, nombre, _ in MODELOS:
        for n in ANTELACIONES:
            temp = pd.Series(pd.to_numeric(horario.get(f"temperature_2m_previous_day{n}_{codigo}", [None] * len(horas)),
                                           errors="coerce"), index=horas, dtype="float64")
            prec = pd.Series(pd.to_numeric(horario.get(f"precipitation_previous_day{n}_{codigo}", [None] * len(horas)),
                                           errors="coerce"), index=horas, dtype="float64").clip(lower=0)
            dia = temp.index.normalize()
            tabla = pd.DataFrame({
                "tmax": temp.groupby(dia).max(), "tmin": temp.groupby(dia).min(),
                "n_temp": temp.groupby(dia).count(),
                "lluvia": prec.groupby(dia).sum(min_count=1), "n_prec": prec.groupby(dia).count(),
            })
            tabla.loc[tabla.n_temp < HORAS_MINIMAS, ["tmax", "tmin"]] = None
            tabla.loc[tabla.n_prec < HORAS_MINIMAS, "lluvia"] = None
            tabla = tabla.dropna(subset=["tmax", "tmin", "lluvia"], how="all")
            for fecha, fila in tabla.iterrows():
                filas.append({"emitida": fecha - pd.Timedelta(days=n), "fuente": nombre, "fecha": fecha,
                              "antelacion": n, "tmax": fila.tmax, "tmin": fila.tmin, "lluvia": fila.lluvia})
    return pd.DataFrame(filas, columns=COLUMNAS_PREVISIONES)


def descargar_estacion(estacion, inicio, fin, existente=None):
    """Descarga por tramos y devuelve (tabla, fallos). Un tramo que falla
    no tira los demás: se cuenta y sigue. Los tramos cuyos días ya están en
    `existente` no se piden otra vez, así que al relanzar continúa por donde
    se quedó."""
    tablas = [existente] if existente is not None and not existente.empty else []
    cubiertos = set(existente.fecha.dt.date) if tablas else set()
    fallos = 0
    dia = inicio
    primera = True
    while dia <= fin:
        tramo_fin = min(dia + timedelta(days=DIAS_TRAMO - 1), fin)
        dias = {dia + timedelta(days=i) for i in range((tramo_fin - dia).days + 1)}
        if not dias <= cubiertos:
            if not primera:
                time.sleep(PAUSA_S)
            primera = False
            print(f"{estacion['idema']}: {dia} → {tramo_fin}", flush=True)
            try:
                tablas.append(a_dataframe(descargar_tramo(estacion["lat"], estacion["lon"], dia, tramo_fin)))
            except requests.RequestException as e:
                print(f"::warning::{estacion['idema']} {dia} → {tramo_fin}: {e}", flush=True)
                fallos += 1
        dia = tramo_fin + timedelta(days=1)
    tablas = [t for t in tablas if not t.empty]
    if not tablas:
        raise RuntimeError(f"{estacion['idema']}: Open-Meteo no devolvió ningún dato")
    todo = pd.concat(tablas, ignore_index=True)
    todo = todo.drop_duplicates(["fuente", "fecha", "antelacion"], keep="last").sort_values(
        ["fecha", "fuente", "antelacion"]).reset_index(drop=True)
    return todo, fallos


def main(argv):
    from config import STATIONS
    fin = date.today() - timedelta(days=1)
    fallos = 0
    for estacion in STATIONS:
        idema = estacion["idema"]
        inicio = date.fromisoformat(argv[1]) if len(argv) > 1 else inicio_por_defecto(idema)
        existente = None
        if os.path.exists(ruta_salida(idema)):
            existente = pd.read_csv(ruta_salida(idema), parse_dates=["emitida", "fecha"])
        try:
            tabla, fallos_estacion = descargar_estacion(estacion, inicio, fin, existente)
        except RuntimeError as e:
            print(f"::warning::{e}", flush=True)
            fallos += 1
            continue
        fallos += fallos_estacion
        os.makedirs(CACHE_DIR, exist_ok=True)
        tabla.to_csv(ruta_salida(idema), index=False, date_format="%Y-%m-%d", float_format="%.2f")
        print(f"{idema}: {len(tabla)} filas guardadas ({fallos_estacion} tramos sin descargar)", flush=True)
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

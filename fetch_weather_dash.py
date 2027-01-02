"""
Genera un dashboard HTML estático con datos climatológicos históricos y
predicción de AEMET OpenData para las estaciones/municipios definidos en
config.py.

Uso:
    export AEMET_API_KEY="tu_clave"
    python fetch_weather_dash.py

El resultado se escribe en docs/index.html (esa carpeta es la que se publica
como GitHub Pages, ver README.md).
"""

import calendar
import html
import io
import json
import math
import os
import re
import string
import sys
import tarfile
import time
import unicodedata
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from itertools import pairwise
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.graph_objects as go
import requests
from plotly.offline import get_plotlyjs_version

import climatologia
import modelo_propio
from config import DIAS_HISTORICO, STATIONS

BASE_URL = "https://opendata.aemet.es/opendata/api"

ZONA_HORARIA = ZoneInfo("Europe/Madrid")

# Se carga la misma versión de plotly.js que espera el paquete de Python
# instalado: si no coinciden, los gráficos pueden no dibujarse.
PLOTLY_JS_URL = f"https://cdn.plot.ly/plotly-{get_plotlyjs_version()}.min.js"

# Todos los gráficos en español: nombres de meses y días en los ejes, y coma
# decimal. El idioma "es" se registra en la propia página (ver LOCALE_ES_JS).
CONFIG_PLOTLY = {"responsive": True, "locale": "es"}
LOCALE_ES_JS = """Plotly.register({
    moduleType: 'locale', name: 'es',
    dictionary: {'Autoscale': 'Autoescalar', 'Reset axes': 'Restablecer ejes', 'Zoom in': 'Acercar',
                 'Zoom out': 'Alejar', 'Pan': 'Desplazar', 'Zoom': 'Zoom',
                 'Download plot as a png': 'Descargar gráfico como PNG'},
    format: {
        days: ['domingo', 'lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado'],
        shortDays: ['dom', 'lun', 'mar', 'mié', 'jue', 'vie', 'sáb'],
        months: ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto',
                 'septiembre', 'octubre', 'noviembre', 'diciembre'],
        shortMonths: ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sept', 'oct', 'nov', 'dic'],
        date: '%d/%m/%Y', decimal: ',', thousands: '.'
    }
});"""

# Paleta Material Design (tonos 500, salvo donde se indica)
# Paleta «Horta» de MeteoMaclet: naranja valenciano y verde de huerta.
MATERIAL = {
    "rojo": "#C2560C",
    "azul": "#2B6CA3",
    "azul_claro": "#5B9BD0",
    "indigo": "#2F5D3A",
    "morado": "#6B4F7A",
    "teal": "#2F7A47",
    "verde": "#6FA05A",
    "gris": "#6B7568",
    "ambar": "#E8A21A",
    "normal": "#8A8A8A",  # líneas de referencia; legible sobre fondo claro y oscuro
    "fondo": "#F7F1E6",
    "texto": "#1F2A24",
}


class SinDatosAEMET(Exception):
    """AEMET respondió correctamente pero no hay datos para la consulta
    (su campo 'estado' vale 404)."""


def aemet_get(endpoint, retries=5, binario=False, metadatos=False):
    """Llama a un endpoint de AEMET.

    AEMET responde primero con un JSON pequeño que contiene la URL real de
    los datos (campo 'datos'), así que hace falta una segunda petición para
    obtener el contenido de verdad. Con `binario=True` se devuelven los bytes
    tal cual (p. ej. el .tar de los avisos) en vez de interpretarlos como JSON.
    Con `metadatos=True` se devuelve la descripción de los datos (campo
    'metadatos') en vez de los datos: unidades, periodo de referencia, etc.

    AEMET limita las peticiones por minuto con la misma clave (HTTP 429).
    Si se supera el límite, se espera cada vez más tiempo antes de
    reintentar (10s, 20s, 40s, 60s...), porque el límite tarda hasta un
    minuto en liberarse.
    """
    cabeceras = {"api_key": os.environ.get("AEMET_API_KEY", ""), "Accept": "application/json"}
    espera = 10
    for intento in range(retries):
        resp = requests.get(f"{BASE_URL}{endpoint}", headers=cabeceras, timeout=30)
        if resp.status_code == 429:
            print(f"Límite de peticiones de AEMET alcanzado, esperando {espera}s (intento {intento + 1}/{retries})...")
            time.sleep(espera)
            espera = min(espera * 2, 60)
            continue
        resp.raise_for_status()
        meta = resp.json()
        if meta.get("estado") == 404:
            raise SinDatosAEMET(meta.get("descripcion", "sin datos"))
        if meta.get("estado") != 200:
            raise RuntimeError(f"AEMET devolvió un error: {meta}")
        data_resp = requests.get(meta["metadatos" if metadatos else "datos"], timeout=30)
        data_resp.raise_for_status()
        if binario:
            return data_resp.content
        data_resp.encoding = "latin-1"  # AEMET no siempre declara bien el charset
        return data_resp.json()
    raise RuntimeError(f"Demasiados reintentos (HTTP 429) para {endpoint}")


def resolver_idema(busqueda_nombre):
    """Busca el código IDEMA de una estación climatológica por su nombre."""
    estaciones = aemet_get("/valores/climatologicos/inventarioestaciones/todasestaciones")
    candidatas = [e for e in estaciones if busqueda_nombre.upper() in e["nombre"].upper()]
    if not candidatas:
        raise ValueError(f"No se encontró ninguna estación que contenga '{busqueda_nombre}'")
    if len(candidatas) > 1:
        nombres = ", ".join(f"{c['nombre']} ({c['indicativo']})" for c in candidatas)
        print(f"Aviso: varias estaciones coinciden con '{busqueda_nombre}': {nombres}. Se usa la primera.")
    return candidatas[0]["indicativo"], candidatas[0]["nombre"]


CACHE_DIR = "data"


def _ruta_cache(idema):
    return os.path.join(CACHE_DIR, f"historico_{idema}.json")


def _leer_cache(idema):
    """Lee los registros históricos guardados en ejecuciones anteriores.
    Si el archivo no existe o está corrupto, se ignora y se parte de cero
    (no es un error fatal, solo implica pedir más días a AEMET esta vez)."""
    ruta = _ruta_cache(idema)
    if not os.path.exists(ruta):
        return []
    try:
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        print(f"Aviso: no se pudo leer la caché {ruta}, se ignora: {exc}")
        return []


def _guardar_cache(idema, registros):
    """Guarda los registros históricos fusionados y ordenados por fecha."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    registros_ordenados = sorted(registros, key=lambda r: r.get("fecha", ""))
    with open(_ruta_cache(idema), "w", encoding="utf-8") as f:
        json.dump(registros_ordenados, f, ensure_ascii=False, indent=0)


def _fusionar_registros(existentes, nuevos):
    """Combina registros por fecha sin duplicados. Si una fecha aparece en
    ambos, gana el nuevo (por si AEMET corrigió un dato ya publicado)."""
    por_fecha = {r["fecha"]: r for r in existentes if "fecha" in r}
    for r in nuevos:
        if "fecha" in r:
            por_fecha[r["fecha"]] = r
    return list(por_fecha.values())


# AEMET publica los valores diarios con unos 4 días de retraso (validación);
# el histórico se pide hasta MARGEN_DIAS días antes de hoy.
MARGEN_DIAS = 5


def _ahora_utc():
    """Fecha y hora UTC actuales, sin zona (como las fechas de AEMET)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def fecha_fin_historico():
    return (_ahora_utc() - timedelta(days=MARGEN_DIAS)).date()


def inicio_anio_hidrologico(fecha):
    """El año hidrológico en España va del 1 de octubre al 30 de septiembre."""
    return date(fecha.year if fecha.month >= 10 else fecha.year - 1, 10, 1)


def obtener_historico(idema, dias, desde=None):
    """Devuelve los valores climatológicos diarios de los últimos `dias`
    días, usando una caché local (data/historico_<idema>.json) para no
    volver a pedir a AEMET los días que ya se descargaron en una ejecución
    anterior: solo se piden los días que falten.

    Los valores diarios de AEMET pasan por un proceso de validación antes de
    publicarse (AEMET indica un retardo oficial de unos 4 días), así que una
    petición cuyo rango llegue hasta "hoy" puede fallar. Por eso se aplica un
    margen de seguridad (MARGEN_DIAS) y el rango objetivo termina unos días
    antes de hoy.

    Con `desde` (una fecha) la ventana empieza como muy tarde ese día, aunque
    sea más de `dias` atrás (p. ej. el inicio del año hidrológico).
    """
    fecha_fin_objetivo = fecha_fin_historico()
    fecha_ini_objetivo = fecha_fin_objetivo - timedelta(days=dias)
    if desde:
        fecha_ini_objetivo = min(fecha_ini_objetivo, desde)

    cache = _leer_cache(idema)
    fechas_cache = {r["fecha"][:10] for r in cache if "fecha" in r}

    # Se pide desde el primer día de la ventana que falte en la caché (no
    # solo desde el último guardado): así se rellenan los huecos que dejó
    # una descarga parcial y los días nuevos si se amplía DIAS_HISTORICO.
    fechas_objetivo = [fecha_ini_objetivo + timedelta(days=i) for i in range((fecha_fin_objetivo - fecha_ini_objetivo).days + 1)]
    faltan = [f for f in fechas_objetivo if f.isoformat() not in fechas_cache]

    nuevos = []
    if not faltan:
        print(f"Caché completa para la estación {idema} (hasta {fecha_fin_objetivo}); no se pide nada nuevo a AEMET.")
    else:
        fecha_ini_peticion = faltan[0]
        print(f"Faltan {len(faltan)} día(s) en la caché de la estación {idema}, el primero {fecha_ini_peticion}.")

        if fecha_ini_peticion <= fecha_fin_objetivo:
            cursor = datetime.combine(fecha_ini_peticion, datetime.min.time())
            fecha_fin_dt = datetime.combine(fecha_fin_objetivo, datetime.min.time())
            while cursor <= fecha_fin_dt:
                # Tramos de ~6 meses: AEMET rechaza rangos demasiado largos.
                siguiente = min(cursor + timedelta(days=180), fecha_fin_dt)
                ini_str = cursor.strftime("%Y-%m-%dT00:00:00UTC")
                fin_str = siguiente.strftime("%Y-%m-%dT23:59:59UTC")
                endpoint = (
                    f"/valores/climatologicos/diarios/datos/"
                    f"fechaini/{ini_str}/fechafin/{fin_str}/estacion/{idema}"
                )
                try:
                    nuevos.extend(aemet_get(endpoint))
                except Exception as exc:
                    print(f"Aviso: no se pudo descargar el tramo {ini_str} - {fin_str}: {exc}")
                cursor = siguiente + timedelta(days=1)
            print(f"Descargados {len(nuevos)} registro(s) nuevo(s) de AEMET para la estación {idema} (desde {fecha_ini_peticion}).")

    cache_actualizada = _fusionar_registros(cache, nuevos)
    if nuevos:
        _guardar_cache(idema, cache_actualizada)

    # Solo se devuelve la ventana de días que se quiere mostrar en el dashboard.
    return [
        r for r in cache_actualizada
        if "fecha" in r and fecha_ini_objetivo.isoformat() <= r["fecha"][:10] <= fecha_fin_objetivo.isoformat()
    ]


def obtener_prediccion(municipio):
    """Descarga la predicción diaria (7 días) para un municipio."""
    data = aemet_get(f"/prediccion/especifica/municipio/diaria/{municipio}")
    return data[0]


def obtener_prediccion_horaria(municipio):
    """Descarga la predicción horaria (hoy, mañana y pasado) de un municipio."""
    data = aemet_get(f"/prediccion/especifica/municipio/horaria/{municipio}")
    return data[0]


def obtener_observaciones(idema_obs):
    """Descarga las lecturas de las últimas 24 horas de una estación
    automática (normalmente una por hora, de la más antigua a la más
    reciente)."""
    return sorted(aemet_get(f"/observacion/convencional/datos/estacion/{idema_obs}") or [], key=lambda r: r.get("fint", ""))


DIAS_OBSERVACIONES = 10  # cuántos días de lecturas horarias se conservan


def _fint_utc(valor):
    """Hora de una lectura de AEMET ("fint") como Timestamp UTC sin zona, o
    None. AEMET la da con zona ("2026-09-23T18:00:00+0000"); se aceptan
    también otras formas (+00:00, Z o sin zona, que se toma como UTC)."""
    try:
        momento = pd.Timestamp(valor)
    except (ValueError, TypeError):
        return None
    if pd.isna(momento):
        return None
    return momento.tz_convert("UTC").tz_localize(None) if momento.tzinfo is not None else momento


def acumular_observaciones(guardadas, nuevas, ahora=None):
    """Suma las lecturas nuevas a las guardadas en ejecuciones anteriores
    (sin duplicar horas) y descarta las de más de DIAS_OBSERVACIONES días.
    AEMET solo da las últimas 24 horas; acumulándolas se pueden calcular los
    días que aún no ha publicado como valores diarios validados."""
    # Se indexa por la hora ya normalizada, para no duplicar la misma lectura
    # si llega escrita de otra forma.
    por_hora = {}
    for lectura in list(guardadas or []) + list(nuevas or []):
        momento = _fint_utc(lectura.get("fint"))
        if momento is not None:
            por_hora[momento] = lectura
    ahora = ahora or _ahora_utc()
    limite = pd.Timestamp(ahora) - pd.Timedelta(days=DIAS_OBSERVACIONES)
    return [por_hora[k] for k in sorted(por_hora) if k >= limite]


def _observaciones_a_dataframe(observaciones):
    df = pd.DataFrame(observaciones or [])
    if df.empty or "fint" not in df.columns:
        return pd.DataFrame()
    df["fint"] = pd.to_datetime(df["fint"].map(_fint_utc), errors="coerce")
    for col in ["ta", "tamax", "tamin", "prec", "vmax"]:
        df[col] = pd.to_numeric(df[col], errors="coerce") if col in df.columns else float("nan")
    return df.dropna(subset=["fint"]).sort_values("fint")


def lluvia_por_dia(observaciones, ahora=None):
    """Lluvia acumulada de hoy (desde las 00 h, hora local) y de ayer (día
    natural completo) con las lecturas horarias de la estación. Cada lectura
    trae la lluvia de la hora anterior, así que cuenta para el día en que
    empezó esa hora. Devuelve {"hoy": (mm, horas), "ayer": (mm, horas)}, con
    las horas que tienen dato, o {} si no hay lecturas."""
    df = _observaciones_a_dataframe(observaciones)
    if df.empty:
        return {}
    ahora = pd.Timestamp(ahora or datetime.now(timezone.utc))
    ahora = ahora.tz_localize("UTC") if ahora.tzinfo is None else ahora
    hoy = ahora.tz_convert(ZONA_HORARIA).normalize()
    inicio_hora = (df["fint"] - pd.Timedelta(minutes=30)).dt.tz_localize("UTC").dt.tz_convert(ZONA_HORARIA)
    resultado = {}
    for clave, dia in (("hoy", hoy), ("ayer", hoy - pd.Timedelta(days=1))):
        del_dia = df.loc[inicio_hora.dt.normalize() == dia, "prec"].dropna()
        resultado[clave] = (float(del_dia.sum()), len(del_dia))
    return resultado


DIAS_TABLA = 7


def resumen_dias(observaciones, dias=DIAS_TABLA, ahora=None):
    """Un registro por día natural (hora local) de los últimos `dias` días,
    hoy incluido, con las lecturas horarias de la estación: máxima, mínima,
    lluvia, viento medio, racha máxima y su dirección, y cuántas lecturas
    hay. Cada lectura cuenta para el día en que empezó su hora."""
    df = _observaciones_a_dataframe(observaciones)
    if df.empty:
        return []
    for col in ("vv", "dmax"):
        df[col] = pd.to_numeric(df[col], errors="coerce") if col in df.columns else float("nan")
    ahora = pd.Timestamp(ahora or datetime.now(timezone.utc))
    ahora = ahora.tz_localize("UTC") if ahora.tzinfo is None else ahora
    hoy = ahora.tz_convert(ZONA_HORARIA).normalize().tz_localize(None)
    df["dia"] = (df["fint"] - pd.Timedelta(minutes=30)).dt.tz_localize("UTC").dt.tz_convert(ZONA_HORARIA) \
        .dt.normalize().dt.tz_localize(None)
    resultado = []
    for i in range(dias - 1, -1, -1):
        dia = hoy - pd.Timedelta(days=i)
        del_dia = df[df["dia"] == dia]
        if del_dia.empty:
            resultado.append({"fecha": dia, "lecturas": 0})
            continue
        maximas = del_dia["tamax"].fillna(del_dia["ta"])
        minimas = del_dia["tamin"].fillna(del_dia["ta"])
        fila_racha = del_dia.loc[del_dia["vmax"].idxmax()] if del_dia["vmax"].notna().any() else None
        resultado.append({
            "fecha": dia,
            "lecturas": len(del_dia),
            "tmax": maximas.max() if maximas.notna().any() else None,
            "tmin": minimas.min() if minimas.notna().any() else None,
            "prec": del_dia["prec"].sum() if del_dia["prec"].notna().any() else None,
            "viento": del_dia["vv"].mean() * 3.6 if del_dia["vv"].notna().any() else None,
            "racha": fila_racha["vmax"] * 3.6 if fila_racha is not None else None,
            "dir_racha": _sector_viento(fila_racha["dmax"]) if fila_racha is not None else None,
        })
    return resultado


def construir_tabla_ultimos_dias(observaciones, clima, ahora=None):
    """Tabla de los últimos 7 días (sección «Ahora»): máxima y mínima con el
    color de su percentil en su época (como el calendario de «Histórico») y
    la diferencia con la normal, lluvia, viento medio y racha; una fila con
    el resumen de los 7 días y una frase frente a lo normal."""
    dias = resumen_dias(observaciones, ahora=ahora)
    if not any(d["lecturas"] for d in dias):
        return ""
    ahora_local = pd.Timestamp(ahora or datetime.now(timezone.utc)).tz_convert(ZONA_HORARIA)
    hoy = dias[-1]["fecha"]

    def valor(v, decimales=1, sufijo=""):
        return f"{_es(v, decimales)}{sufijo}" if v is not None and not pd.isna(v) else "—"

    def celda_temp(d, var):
        v = d.get(var)
        if v is None or pd.isna(v):
            return "<td>—</td>"
        if d["fecha"] == hoy:
            return f'<td><span class="chip">{_es(v)}°</span><small class="solo-escritorio">hasta ahora</small></td>'
        comparacion = climatologia.comparar_dia(clima, var, d["fecha"], v)
        if comparacion is None:
            return f'<td><span class="chip">{_es(v)}°</span></td>'
        clase = _clase(comparacion["percentil"], CLASES_PERCENTIL)
        diferencia = v - comparacion["normal"]
        titulo = (f"Normal {_es(comparacion['normal'])} °C · percentil {comparacion['percentil']:.0f}: "
                  f"{CLASES_PERCENTIL[clase][1]}")
        return (f'<td title="{titulo}"><span class="chip t{clase}">{_es(v)}°</span>'
                f'<small>{"+" if diferencia >= 0 else ""}{_es(diferencia)}</small></td>')

    def celda_lluvia(mm):
        if mm is None or pd.isna(mm):
            return "<td>—</td>"
        return f'<td><span class="chip q{_clase(mm, CLASES_LLUVIA_DIA)}">{_es(mm)}</span></td>'

    filas = []
    for d in dias:
        if d["fecha"] == hoy:
            nombre = f"Hoy <small>hasta {ahora_local:%H} h</small>"
        else:
            nombre = f"{DIAS_SEMANA[d['fecha'].weekday()].capitalize()} {d['fecha'].day}"
            if 0 < d["lecturas"] < LECTURAS_MINIMAS_DIA:
                nombre += f' <span title="Solo {d["lecturas"]} lecturas horarias: puede faltar algún dato">*</span>'
        if not d["lecturas"]:
            filas.append(f'<tr><th>{nombre}</th><td colspan="5" class="sin-lecturas">sin lecturas</td></tr>')
            continue
        racha = valor(d.get("racha"), 0) + (
            f'<small>{d["dir_racha"]} {html_nombre_viento(d["dir_racha"], con_nota=False)}</small>' if d.get("dir_racha") else "")
        filas.append(f"<tr><th>{nombre}</th>{celda_temp(d, 'tmax')}{celda_temp(d, 'tmin')}{celda_lluvia(d.get('prec'))}"
                     f"<td>{valor(d.get('viento'), 0)}</td><td>{racha}</td></tr>")

    con_datos = [d for d in dias if d["lecturas"]]

    def extremo(var, funcion):
        valores = [d[var] for d in con_datos if d.get(var) is not None and not pd.isna(d[var])]
        return funcion(valores) if valores else None

    total = sum(d["prec"] for d in con_datos if d.get("prec") is not None and not pd.isna(d["prec"]))
    vientos = [d["viento"] for d in con_datos if d.get("viento") is not None and not pd.isna(d["viento"])]
    con_racha = [d for d in con_datos if d.get("racha") is not None and not pd.isna(d["racha"])]
    racha_max = max(con_racha, key=lambda d: d["racha"]) if con_racha else None
    medias_normales, _ = climatologia.lluvia_normal(clima, [d["fecha"] for d in dias])
    lluvia_normal = sum(m for m in medias_normales if m is not None) if any(m is not None for m in medias_normales) else None
    pie = (
        f"<tr><th>7 días</th><td>{valor(extremo('tmax', max))}°</td><td>{valor(extremo('tmin', min))}°</td>"
        f"<td>{_es(total)}" + (f"<small>normal {_es(lluvia_normal, 0)}</small>" if lluvia_normal is not None else "")
        + f"</td><td>{valor(sum(vientos) / len(vientos) if vientos else None, 0)}</td>"
        f"<td>{valor(racha_max['racha'] if racha_max else None, 0)}"
        + (f"<small>{racha_max['dir_racha']} {html_nombre_viento(racha_max['dir_racha'], con_nota=False)}</small>"
           if racha_max and racha_max.get("dir_racha") else "") + "</td></tr>"
    )

    # Frase: lluvia frente a lo normal y anomalía media de las máximas (días completos).
    frases = []
    if lluvia_normal is not None:
        frases.append(f"<strong>{_es(total)} mm</strong> de lluvia (lo normal para estos 7 días, unos {_es(lluvia_normal, 0)} mm)")
    anomalias = []
    for d in con_datos:
        if d["fecha"] != hoy and d.get("tmax") is not None and not pd.isna(d["tmax"]):
            comparacion = climatologia.comparar_dia(clima, "tmax", d["fecha"], d["tmax"])
            if comparacion:
                anomalias.append(d["tmax"] - comparacion["normal"])
    if anomalias:
        media = sum(anomalias) / len(anomalias)
        frases.append(f"máximas <strong>{_es(abs(media))} °C</strong> {'por encima' if media >= 0 else 'por debajo'} "
                      "de lo normal de media")
    resumen = f'<p class="resumen-dias">Últimos 7 días: {" · ".join(frases)}.</p>' if frases else ""
    return (
        '<div class="scroll-tabla"><table class="tabla-dias">'
        "<thead><tr><th>Día</th><th>Máx. <small>°C<span class=\"solo-escritorio\"> · vs normal</span></small></th>"
        "<th>Mín. <small>°C<span class=\"solo-escritorio\"> · vs normal</span></small></th>"
        "<th>Lluvia <small>mm</small></th><th>Viento <small>medio<span class=\"solo-escritorio\">, km/h</span></small></th>"
        "<th>Racha <small>km/h</small></th></tr></thead>"
        f"<tbody>{''.join(filas)}</tbody><tfoot>{pie}</tfoot></table></div>{resumen}"
        '<p class="aviso">Con las lecturas horarias de la estación (días naturales, hora local; hoy, hasta la última '
        "lectura). El color de la máxima y la mínima es el del calendario de «Histórico»: dónde queda el día entre los "
        "de su época en 1991–2020.</p>"
    )


LECTURAS_MINIMAS_DIA = 20  # horas con dato necesarias para dar por bueno un día


def dias_provisionales(observaciones, desde):
    """Valores diarios provisionales, calculados con las lecturas horarias,
    para los días posteriores a `desde` (el último día con dato diario
    validado de AEMET) que ya han terminado.

    Se imitan los criterios de AEMET: máxima y mínima del día UTC, y
    precipitación de 07 a 07 UTC (la de AEMET para el día D va de las 07 del
    día D a las 07 del día D+1). Un día solo se incluye si tiene al menos
    LECTURAS_MINIMAS_DIA lecturas; así un hueco de horas no da un valor
    engañoso."""
    df = _observaciones_a_dataframe(observaciones)
    if df.empty:
        return pd.DataFrame()
    filas = []
    dia = pd.Timestamp(desde) + pd.Timedelta(days=1)
    ultimo = df["fint"].max()
    while dia + pd.Timedelta(days=1) <= ultimo:
        del_dia = df[(df["fint"] > dia) & (df["fint"] <= dia + pd.Timedelta(days=1))]
        if len(del_dia) >= LECTURAS_MINIMAS_DIA:
            fila = {
                "fecha": dia,
                "tmax": del_dia["tamax"].fillna(del_dia["ta"]).max(),
                "tmin": del_dia["tamin"].fillna(del_dia["ta"]).min(),
                "racha": del_dia["vmax"].max() * 3.6,
            }
            ventana = dia + pd.Timedelta(hours=7)
            de_la_lluvia = df[(df["fint"] > ventana) & (df["fint"] <= ventana + pd.Timedelta(days=1))]
            if len(de_la_lluvia) >= LECTURAS_MINIMAS_DIA and ventana + pd.Timedelta(days=1) <= ultimo:
                fila["prec"] = de_la_lluvia["prec"].fillna(0).sum()
            filas.append(fila)
        dia += pd.Timedelta(days=1)
    return pd.DataFrame(filas)


def construir_minigrafico(observaciones, horas=24):
    """Pequeño gráfico (SVG en línea) de la temperatura de las últimas
    `horas` horas, y el texto de la diferencia con hace 24 horas."""
    df = _observaciones_a_dataframe(observaciones)
    if df.empty or df["ta"].notna().sum() < 3:
        return "", ""
    df = df[df["fint"] >= df["fint"].max() - pd.Timedelta(hours=horas + 1)].dropna(subset=["ta"])
    if len(df) < 3:
        return "", ""
    ancho, alto, margen = 120, 32, 3
    t0, t1 = df["fint"].min(), df["fint"].max()
    vmin, vmax = df["ta"].min(), df["ta"].max()
    rango_t = max((t1 - t0).total_seconds(), 1)
    rango_v = max(vmax - vmin, 1)
    puntos = [
        (margen + (ancho - 2 * margen) * (t - t0).total_seconds() / rango_t,
         alto - margen - (alto - 2 * margen) * (v - vmin) / rango_v)
        for t, v in zip(df["fint"], df["ta"], strict=True)
    ]
    trazo = " ".join(f"{x:.1f},{y:.1f}" for x, y in puntos)
    ultimo_x, ultimo_y = puntos[-1]
    svg = (
        f'<svg class="minigrafico" viewBox="0 0 {ancho} {alto}" role="img" '
        f'aria-label="Temperatura de las últimas {horas} horas: mínima {_es(vmin)} °C, máxima {_es(vmax)} °C">'
        f'<polyline points="{trazo}" fill="none" stroke="{MATERIAL["rojo"]}" stroke-width="2" '
        f'stroke-linejoin="round" stroke-linecap="round"/>'
        f'<circle cx="{ultimo_x:.1f}" cy="{ultimo_y:.1f}" r="2.5" fill="{MATERIAL["rojo"]}"/></svg>'
    )
    diferencia = ""
    objetivo = t1 - pd.Timedelta(hours=24)
    cercanas = df[(df["fint"] - objetivo).abs() <= pd.Timedelta(hours=1)]
    if not cercanas.empty:
        hace_24 = cercanas.loc[(cercanas["fint"] - objetivo).abs().idxmin(), "ta"]
        cambio = df["ta"].iloc[-1] - hace_24
        diferencia = f"{'+' if cambio >= 0 else ''}{_es(cambio)} °C que hace 24 h"
    return svg, diferencia

def obtener_normales(idema):
    """Descarga los valores climatológicos normales (la media histórica de
    largo plazo, mes a mes) de una estación. Estos valores no cambian nunca,
    así que se guardan en una caché PERMANENTE (sin fecha de caducidad,
    a diferencia de la caché del histórico diario): una vez descargados
    para una estación, no se vuelven a pedir a AEMET."""
    ruta = os.path.join(CACHE_DIR, f"normales_{idema}.json")
    if os.path.exists(ruta):
        try:
            with open(ruta, encoding="utf-8") as f:
                registros_cache = json.load(f)
            print(f"Normales de {idema} leídos de caché: {len(registros_cache)} registro(s).")
            return registros_cache
        except (json.JSONDecodeError, OSError) as exc:
            print(f"Aviso: no se pudo leer la caché de normales {ruta}, se vuelve a descargar: {exc}")

    registros = aemet_get(f"/valores/climatologicos/normales/estacion/{idema}")
    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(registros, f, ensure_ascii=False, indent=0)
    print(f"Normales descargados para {idema}: {len(registros)} registro(s).")
    return registros


def periodo_normales(idema):
    """Periodo de referencia de los valores normales (p. ej. "1981–2010"),
    leído de los metadatos que AEMET publica junto a los datos, o None si no
    se puede saber. No se da por hecho: la web de AEMET usa ya 1991–2020,
    pero la descripción de este servicio de OpenData hablaba de 1981–2010.
    Los metadatos se guardan en caché permanente, como los normales."""
    ruta = os.path.join(CACHE_DIR, f"normales_{idema}_metadatos.json")
    metadatos = None
    if os.path.exists(ruta):
        try:
            with open(ruta, encoding="utf-8") as f:
                metadatos = json.load(f)
        except (json.JSONDecodeError, OSError):
            metadatos = None
    if metadatos is None:
        try:
            metadatos = aemet_get(f"/valores/climatologicos/normales/estacion/{idema}", metadatos=True)
            os.makedirs(CACHE_DIR, exist_ok=True)
            with open(ruta, "w", encoding="utf-8") as f:
                json.dump(metadatos, f, ensure_ascii=False, indent=0)
        except Exception as exc:
            print(f"Aviso: no se pudieron obtener los metadatos de los normales de {idema}: {exc}")
            return None
    texto = json.dumps(metadatos, ensure_ascii=False)
    encontrado = re.search(r"\b(19\d\d|20\d\d)\s*(?:-|–|/|a|al|y)\s*(19\d\d|20\d\d)\b", texto)
    if not encontrado or int(encontrado.group(2)) - int(encontrado.group(1)) < 10:
        print(f"Diagnóstico normales: no se encontró el periodo en los metadatos de {idema}: {texto[:500]}")
        return None
    periodo = f"{encontrado.group(1)}–{encontrado.group(2)}"
    print(f"Periodo de los normales de {idema}: {periodo}.")
    return periodo


# --- Récords de la estación (valores extremos) ---------------------------

DIAS_REFRESCO_EXTREMOS = 30  # los récords pueden batirse: se renuevan cada mes

#: Por parámetro de AEMET (T temperatura, P precipitación): los récords
#: que se muestran, como (clave interna, campo del valor, campo del día,
#: campo del año, unidad). Los nombres de campo son los que usa AEMET en esta
#: respuesta; si alguno no llega, ese récord se omite y el log lo indica.
#: El viento no se incluye: AEMET no deja claro en qué unidad da su récord
#: y un récord con la unidad equivocada sería peor que no mostrarlo.
CAMPOS_EXTREMOS = {
    "T": [
        ("tmax", "temMax", "diaMax", "anioMax", "°C"),
        ("tmin", "temMin", "diaMin", "anioMin", "°C"),
    ],
    "P": [
        ("prec", "precMaxDia", "diaMaxDia", "anioMaxDia", "mm"),
    ],
}


def obtener_extremos(idema):
    """Descarga los valores extremos (récords) de temperatura, precipitación
    y viento de la estación y los devuelve como
    {clave: [ {valor, dia, anio} por mes 1..12 ]}. Caché en
    data/extremos_<idema>.json, renovada cada DIAS_REFRESCO_EXTREMOS días."""
    ruta = os.path.join(CACHE_DIR, f"extremos_{idema}.json")
    crudos = {}
    try:
        with open(ruta, encoding="utf-8") as f:
            guardado = json.load(f)
        edad = datetime.now(timezone.utc) - datetime.fromisoformat(guardado["guardado"])
        if edad < timedelta(days=DIAS_REFRESCO_EXTREMOS):
            crudos = guardado["datos"]
    except (OSError, json.JSONDecodeError, KeyError, ValueError):
        pass

    if not crudos:
        for parametro in CAMPOS_EXTREMOS:
            try:
                datos = aemet_get(f"/valores/climatologicos/valoresextremos/parametro/{parametro}/estacion/{idema}")
                crudos[parametro] = datos[0] if isinstance(datos, list) else datos
            except Exception as exc:
                print(f"Aviso: no se pudieron obtener los extremos '{parametro}' de {idema}: {exc}")
            time.sleep(2)
        if crudos:
            os.makedirs(CACHE_DIR, exist_ok=True)
            with open(ruta, "w", encoding="utf-8") as f:
                json.dump({"guardado": datetime.now(timezone.utc).isoformat(), "datos": crudos}, f, ensure_ascii=False, indent=0)
    return extremos_por_mes(crudos)


def extremos_por_mes(crudos):
    """Interpreta la respuesta de valores extremos de AEMET: listas de 13
    valores (12 meses + el anual) por campo. AEMET da las cifras en décimas
    (de °C o de mm). Se comprueba con la temperatura, que en décimas siempre
    tiene algún valor por encima de 60; la precipitación sigue el mismo
    criterio (o, sin temperatura, se toma en décimas si pasa de 1000)."""
    en_decimas = None
    resultado = {}
    for parametro, campos in CAMPOS_EXTREMOS.items():
        datos = crudos.get(parametro) or {}
        if not datos:
            continue
        for clave, c_valor, c_dia, c_anio, unidad in campos:
            valores, dias, anios = datos.get(c_valor), datos.get(c_dia), datos.get(c_anio)
            if not all(isinstance(x, list) and len(x) >= 12 for x in (valores, dias, anios)):
                print(f"Diagnóstico extremos: falta '{c_valor}'/'{c_dia}'/'{c_anio}' en '{parametro}'. Campos recibidos: {sorted(datos.keys())}")
                continue
            numeros = [_num(v) for v in valores[:12]]
            validos = [abs(v) for v in numeros if v is not None]
            if not validos:
                continue
            if parametro == "T" and en_decimas is None:
                en_decimas = max(validos) > 60
            decimas = en_decimas if en_decimas is not None else max(validos) > 1000
            escala = 10 if decimas else 1
            resultado[clave] = [
                {"valor": v / escala if v is not None else None, "dia": _num(d), "anio": _num(a), "unidad": unidad}
                for v, d, a in zip(numeros, dias[:12], anios[:12], strict=True)
            ]
    return resultado


# Última predicción y última observación descargadas con éxito. Si en una
# ejecución AEMET falla, se muestran estas (avisando de su antigüedad) en
# vez de publicar la página sin datos. No se suben al repositorio (ver
# .gitignore): el workflow las conserva entre ejecuciones con actions/cache.
ULTIMO_DIR = os.path.join(CACHE_DIR, "ultimo")


def _guardar_ultimo(clave, datos):
    try:
        os.makedirs(ULTIMO_DIR, exist_ok=True)
        with open(os.path.join(ULTIMO_DIR, f"{clave}.json"), "w", encoding="utf-8") as f:
            json.dump({"guardado": datetime.now(timezone.utc).isoformat(), "datos": datos}, f, ensure_ascii=False)
    except OSError as exc:
        print(f"Aviso: no se pudo guardar la copia de {clave}: {exc}")


def _leer_ultimo(clave):
    """Devuelve (datos, fecha_guardado) de la última copia buena, o (None, None)."""
    ruta = os.path.join(ULTIMO_DIR, f"{clave}.json")
    try:
        with open(ruta, encoding="utf-8") as f:
            contenido = json.load(f)
        return contenido["datos"], datetime.fromisoformat(contenido["guardado"])
    except (OSError, json.JSONDecodeError, KeyError, ValueError):
        return None, None


def _hora_local(momento, formato="%d/%m %H:%M"):
    return momento.astimezone(ZONA_HORARIA).strftime(formato)


# --- Temperatura del mar --------------------------------------------------

URL_MAR = "https://marine-api.open-meteo.com/v1/marine"


def obtener_temperatura_mar(lat, lon):
    """Temperatura superficial del mar (°C) en un punto frente a la costa,
    de los análisis del servicio marino de Copernicus que distribuye
    Open-Meteo (gratuito, sin clave). Es un valor de modelo, no de una boya.
    Devuelve {"ahora": °C, "hace_semana": °C o None, "hora": datetime}."""
    resp = requests.get(URL_MAR, params={
        "latitude": lat, "longitude": lon, "hourly": "sea_surface_temperature",
        "past_days": 7, "forecast_days": 1, "timezone": "Europe/Madrid",
    }, timeout=30)
    resp.raise_for_status()
    horario = resp.json().get("hourly", {})
    serie = pd.Series(
        pd.to_numeric(pd.Series(horario.get("sea_surface_temperature", [])), errors="coerce").values,
        index=pd.to_datetime(horario.get("time", [])),
    ).dropna()
    if serie.empty:
        raise ValueError(f"respuesta sin temperatura del mar: {list(horario.keys())}")
    ahora = pd.Timestamp(datetime.now(ZONA_HORARIA).replace(tzinfo=None))
    pasado = serie[serie.index <= ahora]
    actual = pasado if not pasado.empty else serie
    hora = actual.index[-1]
    semana = serie[serie.index <= hora - pd.Timedelta(days=7)]
    return {
        "ahora": float(actual.iloc[-1]),
        "hace_semana": float(semana.iloc[-1]) if not semana.empty else None,
        "hora": hora.isoformat(),
    }


# --- Otros modelos (Open-Meteo) -------------------------------------------

URL_MODELOS = "https://api.open-meteo.com/v1/forecast"
#: Modelos de otros servicios meteorológicos públicos que se comparan con
#: AEMET: (código en Open-Meteo, nombre, organismo).
MODELOS = [
    ("ecmwf_ifs025", "ECMWF", "Centro Europeo"),
    ("icon_seamless", "ICON", "Alemania (DWD)"),
    ("meteofrance_seamless", "Météo-France", "Francia (AROME/ARPEGE)"),
    ("gfs_seamless", "GFS", "EE. UU. (NOAA)"),
]
VARIABLES_MODELOS = {"temperature_2m_max": "tmax", "temperature_2m_min": "tmin", "precipitation_sum": "prec"}
#: Lluvia (mm) a partir de la que se considera que un modelo «da lluvia».
LLUVIA_MODELO = 1
#: Separación entre modelos (°C) a partir de la que hay «alguna duda» y
#: «dudas». La mínima pide más: depende mucho de lo cerca del mar o de la
#: ciudad que caiga el punto de cada modelo, y varía más entre ellos.
SEPARACION_DUDA = {"tmax": (3, 5), "tmin": (5, 7)}


def obtener_modelos(lat, lon, dias=7):
    """Predicción diaria (máxima, mínima, lluvia) de cada modelo de MODELOS
    para un punto, en una sola petición a Open-Meteo (gratuito, sin clave).
    Devuelve la respuesta tal cual. Si no responde a tiempo, lo reintenta
    una vez."""
    parametros = {
        "latitude": lat, "longitude": lon, "daily": ",".join(VARIABLES_MODELOS),
        "models": ",".join(codigo for codigo, _, _ in MODELOS),
        "forecast_days": dias, "timezone": "Europe/Madrid",
    }
    for intento in range(2):
        try:
            resp = requests.get(URL_MODELOS, params=parametros, timeout=45)
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException:
            if intento == 1:
                raise
            time.sleep(5)


HORAS_MODELOS = 72


def obtener_modelos_horas(lat, lon, horas=HORAS_MODELOS):
    """Predicción por horas (temperatura y lluvia) de cada modelo de MODELOS
    para las próximas `horas` horas desde la hora actual, en una petición
    aparte de la diaria (si falla, la diaria no se pierde). Reintenta una vez."""
    parametros = {
        "latitude": lat, "longitude": lon, "hourly": "temperature_2m,precipitation",
        "models": ",".join(codigo for codigo, _, _ in MODELOS),
        "forecast_hours": horas, "timezone": "Europe/Madrid",
    }
    for intento in range(2):
        try:
            resp = requests.get(URL_MODELOS, params=parametros, timeout=45)
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException:
            if intento == 1:
                raise
            time.sleep(5)


def modelos_horas_a_dataframe(crudo):
    """Respuesta de obtener_modelos_horas -> DataFrame (hora, modelo, temp,
    prec), sin las horas en que un modelo no da nada (p. ej. más allá de su
    alcance)."""
    horario = (crudo or {}).get("hourly", {})
    horas = pd.to_datetime(horario.get("time", []))
    tablas = []
    for codigo, nombre, _ in MODELOS:
        tabla = pd.DataFrame({"hora": horas, "modelo": nombre})
        for variable, columna in (("temperature_2m", "temp"), ("precipitation", "prec")):
            valores = horario.get(f"{variable}_{codigo}", [None] * len(horas))
            tabla[columna] = pd.to_numeric(pd.Series(valores, dtype="object"), errors="coerce").values
        tabla["prec"] = tabla["prec"].clip(lower=0)  # algún modelo da a veces lluvias negativas minúsculas
        tablas.append(tabla.dropna(subset=["temp", "prec"], how="all"))
    tablas = [t for t in tablas if not t.empty]
    return pd.concat(tablas, ignore_index=True) if tablas else pd.DataFrame(columns=["hora", "modelo", "temp", "prec"])


def modelos_a_dataframe(crudo):
    """Respuesta de obtener_modelos -> DataFrame (fecha, modelo, tmax, tmin,
    prec), sin las filas de un modelo que no trae ningún dato."""
    diario = (crudo or {}).get("daily", {})
    fechas = pd.to_datetime(diario.get("time", []))
    tablas = []
    for codigo, nombre, _ in MODELOS:
        tabla = pd.DataFrame({"fecha": fechas, "modelo": nombre})
        for variable, columna in VARIABLES_MODELOS.items():
            valores = diario.get(f"{variable}_{codigo}", [None] * len(fechas))
            tabla[columna] = pd.to_numeric(pd.Series(valores, dtype="object"), errors="coerce").values
        tablas.append(tabla.dropna(subset=list(VARIABLES_MODELOS.values()), how="all"))
    if not tablas or all(t.empty for t in tablas):
        return pd.DataFrame(columns=["fecha", "modelo", *VARIABLES_MODELOS.values()])
    return pd.concat([t for t in tablas if not t.empty], ignore_index=True)


def acuerdo_modelos(df_pred, df_modelos):
    """Para cada día de la predicción de AEMET, cuánto coinciden los modelos
    (AEMET incluida en las temperaturas; solo los demás en la lluvia, porque
    AEMET da probabilidad y no mm). Devuelve una lista de dicts con fecha,
    rangos de máxima y mínima, lluvias de los modelos y el nivel de acuerdo:
    "si" (coinciden), "algo" (alguna duda) o "dudas"."""
    if df_pred.empty or df_modelos.empty:
        return []
    dias = []
    for fila in df_pred.itertuples():
        del_dia = df_modelos[df_modelos["fecha"] == fila.fecha]
        if del_dia.empty:
            continue
        maximas = [v for v in [fila.tmax, *del_dia["tmax"]] if pd.notna(v)]
        minimas = [v for v in [fila.tmin, *del_dia["tmin"]] if pd.notna(v)]
        lluvias = [v for v in del_dia["prec"] if pd.notna(v)]
        con_lluvia = [v for v in lluvias if v >= LLUVIA_MODELO]
        separaciones = {"tmax": max(maximas) - min(maximas) if maximas else 0,
                        "tmin": max(minimas) - min(minimas) if minimas else 0}
        lluvia_dividida = 0 < len(con_lluvia) < len(lluvias)
        if (any(separaciones[v] >= SEPARACION_DUDA[v][1] for v in separaciones)
                or (lluvia_dividida and max(con_lluvia) >= 5)):
            nivel = "dudas"
        elif any(separaciones[v] >= SEPARACION_DUDA[v][0] for v in separaciones) or lluvia_dividida:
            nivel = "algo"
        else:
            nivel = "si"
        dias.append({
            "fecha": fila.fecha, "nivel": nivel,
            "tmax": (min(maximas), max(maximas)) if maximas else None,
            "tmin": (min(minimas), max(minimas)) if minimas else None,
            "con_lluvia": con_lluvia, "modelos_lluvia": len(lluvias),
        })
    return dias


# --- Boya de Puertos del Estado (Portus) ----------------------------------

URL_BOYA = "https://poem.puertos.es/portus/StationData"
PARAMETROS_BOYA = ["WaterTemp", "Hm0", "Tp", "MeanDir"]
HORAS_BOYA = 72
# Una lectura de la boya más antigua que esto no se muestra como "ahora".
HORAS_BOYA_ANTIGUA = 6


def obtener_boya(codigo, ahora=None):
    """Lecturas horarias de las últimas HORAS_BOYA horas de una boya de
    Puertos del Estado: temperatura del agua (°C), altura significativa del
    oleaje Hm0 (m), periodo de pico Tp (s) y dirección media de procedencia
    del oleaje (°). Es el servicio que usa la web de Portus para sus gráficas
    (no está documentado como API pública: si cambia, el dashboard sigue con
    el modelo de temperatura del mar). Devuelve la respuesta tal cual."""
    ahora = ahora or datetime.now(timezone.utc)
    desde = ahora - timedelta(hours=HORAS_BOYA)
    resp = requests.get(URL_BOYA, params={
        "code": codigo, "params": ",".join(PARAMETROS_BOYA),
        "from": f"{desde:%Y%m%d@%H}00", "to": f"{ahora:%Y%m%d@%H}00",
    }, timeout=30, headers={"User-Agent": "weather-dash (dashboard personal en GitHub Pages)"})
    resp.raise_for_status()
    return resp.json()


def boya_a_dataframe(crudo):
    """Convierte la respuesta de Portus en un DataFrame con 'fecha' (UTC,
    sin zona) y una columna por parámetro. La respuesta es
    [["UTC", "Hm0 (m)", ...], [[segundos, [valor, calidad], ...], ...]]; solo
    se conservan los valores con calidad 1 (dato bueno)."""
    try:
        cabecera, filas = crudo[0], crudo[1]
    except (TypeError, IndexError, KeyError):
        raise ValueError(f"respuesta de la boya con formato inesperado: {str(crudo)[:200]}") from None
    nombres = [str(c).split(" (")[0] for c in cabecera[1:]]
    registros = []
    for fila in filas:
        registro = {"fecha": pd.Timestamp(fila[0], unit="s")}
        for nombre, dato in zip(nombres, fila[1:], strict=True):
            valor = None
            if isinstance(dato, (list, tuple)) and len(dato) >= 2 and dato[1] == 1:
                valor = _num(dato[0])
            registro[nombre] = valor
        registros.append(registro)
    df = pd.DataFrame(registros, columns=["fecha", *nombres])
    for nombre in nombres:
        df[nombre] = pd.to_numeric(df[nombre], errors="coerce")
    return df.sort_values("fecha").reset_index(drop=True)


def resumen_boya(df, ahora=None):
    """Última lectura válida (de menos de HORAS_BOYA_ANTIGUA horas) de cada
    variable, y la temperatura del agua 24 horas antes. None si no hay nada."""
    if df is None or df.empty:
        return None
    ahora = pd.Timestamp(ahora or _ahora_utc())
    reciente = df[df["fecha"] >= ahora - pd.Timedelta(hours=HORAS_BOYA_ANTIGUA)]
    resumen = {}
    for columna in PARAMETROS_BOYA:
        if columna in reciente.columns and reciente[columna].notna().any():
            fila = reciente[reciente[columna].notna()].iloc[-1]
            resumen[columna] = float(fila[columna])
            resumen[f"{columna}_hora"] = fila["fecha"]
    if not resumen:
        return None
    if "WaterTemp_hora" in resumen:
        objetivo = resumen["WaterTemp_hora"] - pd.Timedelta(hours=24)
        cercanas = df[df["WaterTemp"].notna() & ((df["fecha"] - objetivo).abs() <= pd.Timedelta(hours=1))]
        if not cercanas.empty:
            resumen["WaterTemp_24h"] = float(cercanas.loc[(cercanas["fecha"] - objetivo).abs().idxmin(), "WaterTemp"])
    return resumen


# --- Avisos meteorológicos (Meteoalerta) --------------------------------

NS_CAP = {"cap": "urn:oasis:names:tc:emergency:cap:1.2"}
NIVELES_AVISO = {"amarillo": 1, "naranja": 2, "rojo": 3}
# Por si algún aviso no trae el parámetro "AEMET-Meteoalerta nivel".
NIVEL_POR_SEVERIDAD = {"moderate": "amarillo", "severe": "naranja", "extreme": "rojo"}
DIAS_SEMANA = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]


def _normalizar(texto):
    """Minúsculas y sin acentos, para comparar nombres de zona."""
    texto = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in texto if not unicodedata.combining(c)).lower().strip()


def fenomeno_de_evento(evento):
    """Fenómeno de un aviso a partir de su nombre, sin el nivel: "Aviso de
    temperaturas máximas de nivel amarillo" y "Aviso amarillo por lluvias"
    dan "temperaturas máximas" y "lluvias". Sirve para agrupar los tramos
    de un mismo episodio aunque cambien de nivel."""
    texto = (evento or "").lower()
    texto = re.sub(r"\b(aviso|avisos|de nivel|nivel|amarillo|naranja|rojo)\b", " ", texto)
    texto = re.sub(r"\s+", " ", texto).strip()
    texto = re.sub(r"^(de|por|del)\s+", "", texto)
    texto = re.sub(r"\s+(de|por|del)$", "", texto)
    return texto or "fenómeno sin especificar"


def _ficheros_cap(contenido):
    """AEMET entrega los avisos de un área como un .tar con un XML (formato
    CAP) por aviso; si solo hay uno puede llegar el XML suelto."""
    try:
        with tarfile.open(fileobj=io.BytesIO(contenido), mode="r:*") as tar:
            return [tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()]
    except tarfile.TarError:
        return [contenido]


def _avisos_de_cap(raiz):
    """Extrae los avisos (en español, de nivel amarillo o superior) de un
    documento CAP de AEMET."""
    def texto(nodo, etiqueta):
        return (nodo.findtext(f"cap:{etiqueta}", default="", namespaces=NS_CAP) or "").strip()

    if texto(raiz, "msgType").lower() == "cancel":
        return []

    avisos = []
    for info in raiz.findall("cap:info", NS_CAP):
        if not texto(info, "language").lower().startswith("es"):
            continue
        nivel, probabilidad = None, ""
        for param in info.findall("cap:parameter", NS_CAP):
            nombre_param = texto(param, "valueName").lower()
            if "nivel" in nombre_param:
                nivel = _normalizar(texto(param, "value"))
            elif "probabilidad" in nombre_param:
                probabilidad = texto(param, "value")  # p. ej. "40%-70%"
        if nivel is None:
            nivel = NIVEL_POR_SEVERIDAD.get(texto(info, "severity").lower())
        if nivel not in NIVELES_AVISO:
            continue  # "verde" = sin aviso

        def fecha(etiqueta, info=info):
            valor = texto(info, etiqueta)
            try:
                return datetime.fromisoformat(valor) if valor else None
            except ValueError:
                return None

        avisos.append({
            "nivel": nivel,
            "evento": texto(info, "event"),
            "fenomeno": fenomeno_de_evento(texto(info, "event")),
            "titular": texto(info, "headline"),
            "descripcion": texto(info, "description"),
            "probabilidad": probabilidad,
            "inicio": fecha("onset") or fecha("effective"),
            "fin": fecha("expires"),
            "zonas": [
                (texto(area, "areaDesc"), [texto(g, "value") for g in area.findall("cap:geocode", NS_CAP)])
                for area in info.findall("cap:area", NS_CAP)
            ],
        })
    return avisos


def obtener_avisos(area):
    """Descarga los últimos avisos elaborados por AEMET para un área
    (comunidad autónoma, p. ej. "77" = Comunitat Valenciana)."""
    try:
        contenido = aemet_get(f"/avisos_cap/ultimoelaborado/area/{area}", binario=True)
    except SinDatosAEMET:
        return []
    avisos = []
    for xml in _ficheros_cap(contenido):
        try:
            avisos.extend(_avisos_de_cap(ET.fromstring(xml)))
        except ET.ParseError as exc:
            print(f"Aviso: se ignora un fichero de avisos que no es XML válido: {exc}")
    print(f"Avisos descargados para el área {area}: {len(avisos)} aviso(s) de nivel amarillo o superior en total.")
    return avisos


URL_METEOALARM = "https://feeds.meteoalarm.org/api/v1/warnings/feeds-spain"
#: Nivel de MeteoAlarm (segundo campo de «awareness_level», p. ej. "2; yellow; Moderate").
NIVEL_METEOALARM = {"yellow": "amarillo", "orange": "naranja", "red": "rojo"}


def avisos_de_meteoalarm(datos):
    """Los avisos de AEMET tal como los publica MeteoAlarm (la red europea de
    avisos) -> los mismos dicts que _avisos_de_cap. MeteoAlarm solo guarda
    los vigentes (los sustituidos por una actualización ya no están). Sus
    zonas costeras se llaman «Costa - Litoral norte de Valencia»: se añade
    también el nombre sin el prefijo, que es el de AEMET."""
    avisos = []
    for entrada in (datos or {}).get("warnings", []):
        alerta = entrada.get("alert", {})
        if (alerta.get("msgType") or "").lower() == "cancel":
            continue
        for info in alerta.get("info", []):
            if not (info.get("language") or "").lower().startswith("es"):
                continue
            nivel, con_nivel = None, False
            for param in info.get("parameter", []):
                if param.get("valueName") == "awareness_level":
                    con_nivel = True  # si lo trae, manda (verde = sin aviso, aunque la gravedad diga otra cosa)
                    partes = [t.strip().lower() for t in (param.get("value") or "").split(";")]
                    nivel = NIVEL_METEOALARM.get(partes[1]) if len(partes) > 1 else None
            if not con_nivel:
                nivel = NIVEL_POR_SEVERIDAD.get((info.get("severity") or "").lower())
            if nivel not in NIVELES_AVISO:
                continue  # verde = sin aviso

            def fecha(clave, info=info):
                try:
                    return datetime.fromisoformat(info[clave]) if info.get(clave) else None
                except ValueError:
                    return None

            zonas = []
            for area in info.get("area", []):
                nombre = area.get("areaDesc") or ""
                codigos = [g.get("value", "") for g in area.get("geocode", [])]
                zonas.append((nombre, codigos))
                if nombre.startswith("Costa - "):
                    zonas.append((nombre[len("Costa - "):], codigos))
            evento = info.get("event") or ""
            avisos.append({
                "nivel": nivel, "evento": evento, "fenomeno": fenomeno_de_evento(evento),
                "titular": info.get("headline") or "", "descripcion": info.get("description") or "",
                "probabilidad": "", "inicio": fecha("onset") or fecha("effective"), "fin": fecha("expires"),
                "zonas": zonas,
            })
    return avisos


def obtener_avisos_meteoalarm():
    """Avisos de AEMET a través de MeteoAlarm (de toda España; la zona se
    filtra después con avisos_para_zona). Reintenta una vez."""
    for intento in range(2):
        try:
            resp = requests.get(URL_METEOALARM, timeout=60, headers={"User-Agent": "weather-dash (github.com/ljd285/weather-dash)"})
            resp.raise_for_status()
            avisos = avisos_de_meteoalarm(resp.json())
            print(f"Avisos descargados de MeteoAlarm: {len(avisos)} aviso(s) de nivel amarillo o superior en España.")
            return avisos
        except (requests.RequestException, ValueError):
            if intento == 1:
                raise
            time.sleep(5)


def obtener_avisos_con_reserva(area):
    """Avisos de AEMET OpenData y, si no responde, los mismos avisos a través
    de MeteoAlarm. Devuelve (avisos, fuente), con fuente "AEMET" o
    "MeteoAlarm". Si fallan los dos, lanza la excepción de AEMET."""
    try:
        return obtener_avisos(area), "AEMET"
    except Exception as exc_aemet:
        print(f"Aviso: AEMET no dio los avisos del área {area} ({exc_aemet}); se prueba MeteoAlarm.")
        try:
            return obtener_avisos_meteoalarm(), "MeteoAlarm"
        except Exception as exc_meteoalarm:
            print(f"Aviso: MeteoAlarm tampoco respondió: {exc_meteoalarm}")
            raise exc_aemet from exc_meteoalarm


def avisos_para_zona(avisos, zona, ahora=None):
    """Filtra los avisos que afectan a `zona` (nombre de la zona de aviso,
    p. ej. "Litoral norte de Valencia", o su código numérico) y que aún no
    han caducado. Ordenados por inicio y, a igualdad, por gravedad."""
    ahora = ahora or datetime.now(timezone.utc)
    zona_norm = _normalizar(zona)
    vistos, resultado = set(), []
    for aviso in avisos:
        afecta = any(
            zona_norm in codigos or zona_norm == _normalizar(nombre)
            for nombre, codigos in aviso["zonas"]
        )
        if not afecta or (aviso["fin"] and aviso["fin"] <= ahora):
            continue
        clave = (aviso["nivel"], aviso["evento"], aviso["inicio"], aviso["fin"])
        if clave not in vistos:
            vistos.add(clave)
            resultado.append(aviso)
    lejano = datetime.max.replace(tzinfo=timezone.utc)
    return sorted(resultado, key=lambda a: (a["inicio"] or ahora, -NIVELES_AVISO[a["nivel"]], a["fin"] or lejano))


def _momento_aviso(momento):
    local = momento.astimezone(ZONA_HORARIA)
    return f"{DIAS_SEMANA[local.weekday()].capitalize()} {local:%d/%m %H:%M}"


ICONOS_FENOMENO = [("costero", "🌊"), ("tormenta", "⛈️"), ("lluvia", "🌧️"), ("precipitac", "🌧️"), ("nieve", "🌨️"),
                   ("viento", "💨"), ("máxima", "🌡️"), ("mínima", "🥶"), ("niebla", "🌫️"), ("polvo", "🌫️"),
                   ("aludes", "🏔️"), ("deshielo", "💧")]
DIAS_LINEA_AVISOS = 4  # como mucho, los días que abarca la línea de tiempo de los avisos


def _duracion(delta):
    """«7 h», «menos de 1 h», «2 días y 3 h»."""
    horas = int(delta.total_seconds() // 3600)
    if horas < 1:
        return "menos de 1 h"
    if horas < 48:
        return f"{horas} h"
    dias, resto = divmod(horas, 24)
    return f"{dias} días" + (f" y {resto} h" if resto else "")


def construir_linea_avisos(avisos, ahora):
    """Línea de tiempo de los avisos: una fila por fenómeno y una barra por
    aviso, del color de su nivel, sobre las horas de los días con aviso
    (desde hoy a las 00:00). Una línea marca «ahora» y lo ya pasado sale
    rayado. Se ve de un vistazo qué dura cuánto y qué coincide con qué."""
    con_fecha = [a for a in avisos if a.get("inicio") or a.get("fin")]
    if not con_fecha:
        return ""
    local = ahora.astimezone(ZONA_HORARIA)
    inicio = datetime.combine(local.date(), datetime.min.time(), tzinfo=ZONA_HORARIA)
    ultimo = max((a["fin"] - timedelta(microseconds=1)) if a.get("fin") else (a["inicio"] or ahora)
                 for a in con_fecha).astimezone(ZONA_HORARIA).date()
    dias = min(max((ultimo - local.date()).days + 1, 1), DIAS_LINEA_AVISOS)
    fin = inicio + timedelta(days=dias)
    total = (fin - inicio).total_seconds()

    def pos(momento):
        return 100 * min(max((momento - inicio).total_seconds(), 0), total) / total

    filas = {}
    for aviso in sorted(con_fecha, key=lambda a: (a.get("inicio") or ahora)):
        filas.setdefault(fenomeno_de_evento(aviso["evento"] or aviso["titular"]), []).append(aviso)
    # Primero el fenómeno con el aviso de nivel más alto.
    orden = sorted(filas, key=lambda f: -max(NIVELES_AVISO[a["nivel"]] for a in filas[f]))
    separadores = "".join(f'<span class="linea-sep" style="left:{100 * d / dias:.2f}%"></span>' for d in range(1, dias))
    pasado = f'<span class="linea-pasado" style="width:{pos(ahora):.2f}%"></span>'
    filas_html = []
    for fenomeno in orden:
        icono = next((i for clave, i in ICONOS_FENOMENO if clave in fenomeno), "⚠️")
        barras = []
        # Del nivel más bajo al más alto: si dos avisos coinciden, el más alto queda encima.
        for aviso in sorted(filas[fenomeno], key=lambda a: NIVELES_AVISO[a["nivel"]]):
            desde, hasta = aviso.get("inicio") or inicio, aviso.get("fin") or fin
            if hasta <= inicio or desde >= fin:
                continue
            izquierda, derecha = pos(desde), pos(hasta)
            texto = (f"{fenomeno.capitalize()}, nivel {aviso['nivel']}: {_hora_local(desde, '%a %d %H:%M')} – "
                     f"{_hora_local(hasta, '%a %d %H:%M') if aviso.get('fin') else 'sin fin indicado'}")
            barras.append(f'<span class="linea-barra nivel-{aviso["nivel"]}" style="left:{izquierda:.2f}%;'
                          f'width:{max(derecha - izquierda, 0.8):.2f}%" title="{html.escape(texto)}"></span>')
        if barras:
            filas_html.append(f'<div class="linea-fila"><span class="linea-nombre">{icono} {html.escape(fenomeno.capitalize())}</span>'
                              f'<div class="linea-pista">{separadores}{"".join(barras)}{pasado}</div></div>')
    if not filas_html:
        return ""
    nombres_dias = "".join(
        f'<span class="linea-dia" style="left:{100 * d / dias:.2f}%;width:{100 / dias:.2f}%">'
        f'{"Hoy" if d == 0 else "Mañana" if d == 1 else DIAS_SEMANA[(local.date() + timedelta(days=d)).weekday()].capitalize() + " " + str((local.date() + timedelta(days=d)).day)}</span>'
        for d in range(dias))
    marcas = "".join(f'<span class="linea-hora" style="left:{100 * (d * 24 + h) / (dias * 24):.2f}%">{h:02d}</span>'
                     for d in range(dias) for h in (6, 12, 18))
    return (
        f'<div class="linea-avisos" role="img" aria-label="Duración de los avisos en los próximos días">'
        f'<div class="linea-fila linea-cab"><span></span><div class="linea-escala">{nombres_dias}</div></div>'
        f'<div class="linea-cuerpo">{"".join(filas_html)}'
        f'<div class="linea-capa"><span></span><div><span class="linea-ahora" style="left:{pos(ahora):.2f}%" '
        f'title="Ahora ({_hora_local(ahora, "%H:%M")})"></span></div></div></div>'
        f'<div class="linea-fila"><span></span><div class="linea-escala">{marcas}</div></div></div>'
    )


def construir_banner_avisos(avisos, zona, error=False, ahora=None, fuente="AEMET"):
    """Recuadro de avisos de la zona de la estación, siempre bien visible
    arriba: en verde si no hay ninguno y, si los hay, agrupados por día (un
    aviso que abarca varios días sale en cada uno, con las horas de ese día)
    y ordenados dentro de cada día del nivel más alto al más bajo, un bloque
    por aviso del color de su nivel."""
    enlace = '<a href="https://www.aemet.es/es/eltiempo/prediccion/avisos" target="_blank" rel="noopener">Ver en aemet.es</a>'
    zona_html = html.escape(zona)
    # Si AEMET OpenData no respondió, los avisos (los mismos de AEMET) llegan por MeteoAlarm: se dice.
    origen = "AEMET Meteoalerta" + (" · vía MeteoAlarm (AEMET OpenData no responde)" if fuente == "MeteoAlarm" else "")

    def recuadro(clase, icono, titulo, detalle, contenido=""):
        return (
            f'<div class="avisos {clase}" role="status"><div class="avisos-resumen">'
            f'<span class="avisos-icono" aria-hidden="true">{icono}</span>'
            f'<div><p class="avisos-titulo">{titulo}</p><p class="avisos-detalle">{detalle}</p></div></div>'
            f"{contenido}</div>"
        )

    if error:
        return recuadro("avisos-error", "?", "No se pudieron consultar los avisos de AEMET",
                        f"en esta actualización · {enlace}")
    if not avisos:
        return recuadro("avisos-ninguno", "✓", "Sin avisos meteorológicos",
                        f"{zona_html} · {origen} · {enlace}")

    ahora = ahora or datetime.now(timezone.utc)
    hoy = ahora.astimezone(ZONA_HORARIA).date()

    def a_local(momento):
        return momento.astimezone(ZONA_HORARIA)

    def medianoche(dia):
        return datetime.combine(dia, datetime.min.time(), tzinfo=ZONA_HORARIA)

    def tramos_por_dia(aviso):
        """(día, inicio, fin) de cada día local que abarca el aviso, desde hoy:
        un aviso de jueves a viernes sale en los dos días, cada uno con sus
        horas. Uno que acaba justo a las 00:00 no pasa al día siguiente."""
        inicio = max(aviso["inicio"] or ahora, ahora)
        fin = aviso["fin"]
        primero = a_local(inicio).date()
        ultimo = a_local(fin - timedelta(microseconds=1)).date() if fin else primero
        dia, resultado = primero, []
        while dia <= ultimo:
            desde = max(inicio, medianoche(dia))
            hasta = min(fin, medianoche(dia + timedelta(days=1))) if fin else None
            resultado.append((dia, desde, hasta))
            dia += timedelta(days=1)
        return resultado

    def cuando(aviso, dia, desde, hasta):
        """«De 18:00 a 24:00 · sigue el viernes», «Hasta las 09:00 · viene del
        jueves», «Todo el día»... para el tramo de un aviso en un día."""
        en_vigor = desde <= ahora
        empieza_hoy = en_vigor or a_local(desde) > medianoche(dia)  # no viene del día anterior
        if aviso["inicio"] and a_local(aviso["inicio"]).date() == dia and not en_vigor:
            empieza_hoy = True
        sigue = aviso["fin"] is not None and hasta is not None and aviso["fin"] > hasta
        hasta_medianoche = hasta is not None and hasta >= medianoche(dia + timedelta(days=1))
        fin_txt = "24:00" if sigue or hasta_medianoche else (f"{a_local(hasta):%H:%M}" if hasta else "")
        if en_vigor:
            texto = f"En vigor hasta las {fin_txt}" if fin_txt else "En vigor"
        elif empieza_hoy:
            texto = f"De {a_local(desde):%H:%M} a {fin_txt}" if fin_txt else f"Desde las {a_local(desde):%H:%M}"
        elif sigue:
            texto = "Todo el día"
        else:
            texto = f"Hasta las {fin_txt}"
        if not empieza_hoy:
            texto += f" · viene del {NOMBRES_DIA[(dia - timedelta(days=1)).weekday()]}"
        if sigue:
            texto += f" · sigue el {NOMBRES_DIA[(dia + timedelta(days=1)).weekday()]}"
        # Cuánto falta: en el día en que está en vigor, lo que le queda (hasta
        # el final del aviso, no del día); en el día en que empieza, cuándo.
        if en_vigor and aviso["fin"]:
            texto += f" · quedan {_duracion(aviso['fin'] - ahora)}"
        elif empieza_hoy and not en_vigor and aviso["inicio"] and aviso["inicio"] > ahora:
            texto += f" · empieza en {_duracion(aviso['inicio'] - ahora)}"
        return texto

    def titulo_dia(dia):
        texto = f"{NOMBRES_DIA[dia.weekday()]} {dia.day} de {NOMBRES_MES[dia.month]}"
        diferencia = (dia - hoy).days
        return f"Hoy, {texto}" if diferencia == 0 else f"Mañana, {texto}" if diferencia == 1 else texto.capitalize()

    # Agrupados por día (un aviso de varios días sale en cada uno) y, dentro
    # de cada día, del nivel más alto al más bajo.
    por_dia = {}
    for aviso in avisos:
        for dia, desde, hasta in tramos_por_dia(aviso):
            por_dia.setdefault(dia, []).append((aviso, desde, hasta))
    lejano = datetime.max.replace(tzinfo=timezone.utc)
    items = []
    for dia in sorted(por_dia):
        items.append(f'<p class="avisos-dia">{titulo_dia(dia)}</p>')
        del_dia = sorted(por_dia[dia], key=lambda t: (-NIVELES_AVISO[t[0]["nivel"]], t[1], t[0]["fin"] or lejano))
        for aviso, desde, hasta in del_dia:
            titulo = aviso["evento"] or aviso["titular"] or f"Aviso {aviso['nivel']}"
            descripcion = f'<p>{html.escape(aviso["descripcion"])}</p>' if aviso["descripcion"] else ""
            items.append(
                f'<div class="aviso-meteo nivel-{aviso["nivel"]}">'
                f'<div class="aviso-cabecera"><strong>{html.escape(titulo)}</strong>'
                f'<span class="aviso-cuando">{cuando(aviso, dia, desde, hasta)}</span></div>'
                f"{descripcion}</div>"
            )
    peor = max((a["nivel"] for a in avisos), key=NIVELES_AVISO.get)
    numero = f"{len(avisos)} aviso{'s' if len(avisos) > 1 else ''} meteorológico{'s' if len(avisos) > 1 else ''}"
    return recuadro(f"avisos-activos avisos-{peor}", "⚠", numero,
                    f"{zona_html} · {origen} · {enlace}", construir_linea_avisos(avisos, ahora) + "".join(items))


def normales_por_mes(registros):
    """Convierte los registros de valores normales en un diccionario
    {mes: registro} (mes de 1 a 12), descartando la fila anual (mes 13).

    El mes viene en el campo 'mes' (texto de dos dígitos, p. ej. '01' para
    enero); confirmado directamente contra una respuesta real de AEMET."""
    por_mes = {}
    for r in registros or []:
        try:
            mes = int(r.get("mes", ""))
        except (ValueError, TypeError):
            continue
        if 1 <= mes <= 12:
            por_mes[mes] = r
    return por_mes


def _num(valor):
    """Convierte un valor de AEMET (string, posiblemente con coma decimal)
    a float, o None si no es un número válido."""
    if valor is None or valor == "":
        return None
    try:
        return float(str(valor).replace(",", "."))
    except ValueError:
        return None


def _es(valor, decimales=1):
    """Número con coma decimal, como se escribe en español (26,3)."""
    return f"{valor:.{decimales}f}".replace(".", ",")


def _html_grafico(fig):
    """HTML de un gráfico de Plotly, dentro de un contenedor con su título
    como descripción para lectores de pantalla (el SVG de Plotly no la tiene)."""
    titulo = fig.layout.title.text or "Gráfico"
    return (
        f'<div role="figure" aria-label="{html.escape(titulo)}">'
        + fig.to_html(full_html=False, include_plotlyjs=False, config=CONFIG_PLOTLY)
        + "</div>"
    )


def _rango_eje(series, minimo, maximo, holgura):
    """Rango del eje Y: el habitual [minimo, maximo], ampliado (con
    `holgura` de margen) si algún dato se sale. Así los ejes de gráficos
    parecidos se pueden comparar a simple vista, pero un episodio extremo
    (p. ej. una DANA con más de 100 mm en un día) nunca queda cortado."""
    valores = pd.concat([pd.Series(s, dtype="float64") for s in series]).dropna()
    if valores.empty:
        return [minimo, maximo]
    bajo, alto = valores.min(), valores.max()
    return [minimo if bajo >= minimo else bajo - holgura, maximo if alto <= maximo else alto + holgura]


def normales_diarios(fechas, normales_registros, campos):
    """Valores normales día a día para las fechas dadas, interpolando
    linealmente los normales mensuales (cada uno situado a mitad de su mes).
    Devuelve un DataFrame con 'fecha' y una columna por campo, o vacío."""
    por_mes = normales_por_mes(normales_registros)
    if not por_mes or len(fechas) == 0:
        return pd.DataFrame()

    ini, fin = pd.Timestamp(fechas.min()).normalize(), pd.Timestamp(fechas.max()).normalize()
    anclas = pd.date_range(
        (ini - pd.DateOffset(months=1)).replace(day=1),
        (fin + pd.DateOffset(months=1)).replace(day=1),
        freq="MS",
    ) + pd.Timedelta(days=14)
    df_anclas = pd.DataFrame(
        [[_num(por_mes.get(a.month, {}).get(c)) for c in campos] for a in anclas],
        index=anclas, columns=campos, dtype="float64",
    )
    dias = pd.date_range(ini, fin, freq="D")
    df = df_anclas.reindex(df_anclas.index.union(dias)).interpolate(method="time").loc[dias]
    if df.isna().all().all():
        return pd.DataFrame()
    return df.rename_axis("fecha").reset_index()


def historico_a_dataframe(registros):
    """Convierte los registros diarios de AEMET en un DataFrame limpio.

    Campos usados (ver metadatos de AEMET): tmax/tmin (°C), prec (mm),
    velmedia/racha (m/s -> se convierten a km/h), hrmedia/hrmax/hrmin (%).
    """
    df = pd.DataFrame(registros)
    if df.empty:
        return df
    df.columns = [c.lower() for c in df.columns]
    df["fecha"] = pd.to_datetime(df["fecha"])

    columnas_numericas = [
        "tmax", "tmin", "tmed", "prec", "velmedia", "racha", "hrmedia", "hrmax", "hrmin",
        "pintmax", "presmax", "presmin", "sol",
    ]
    for col in columnas_numericas:
        if col in df.columns:
            serie = df[col].astype(str).str.replace(",", ".", regex=False)
            if col == "prec":
                # "Ip" = precipitación inapreciable (< 0,1 mm)
                serie = serie.str.replace("Ip", "0", regex=False)
            df[col] = pd.to_numeric(serie, errors="coerce")

    # AEMET da la velocidad del viento en m/s; se pasa a km/h para que
    # coincida con las unidades de la predicción y con lo habitual en AEMET.
    for col in ["velmedia", "racha"]:
        if col in df.columns:
            df[col] = df[col] * 3.6

    return df.sort_values("fecha")


def _max_valor(lista, campo):
    """Extrae el valor numérico máximo de una lista de dicts de AEMET
    (p. ej. 'viento' o 'rachaMax' dentro de la predicción diaria)."""
    valores = []
    for item in lista or []:
        v = item.get(campo)
        if v is None or v == "":
            continue
        try:
            valores.append(float(str(v).replace(",", ".")))
        except (TypeError, ValueError):
            continue
    return max(valores) if valores else None


def _dato_del_dia(lista, campo):
    """De una lista de AEMET por periodos, el elemento del día completo
    ("00-24") o, si no lo hay, el primero con `campo` relleno."""
    candidatos = [item for item in lista or [] if item.get(campo) not in (None, "")]
    for item in candidatos:
        if item.get("periodo") in ("00-24", None, ""):
            return item
    return candidatos[0] if candidatos else None


def prediccion_a_dataframe(prediccion):
    """Convierte la predicción diaria (7 días) de AEMET en un DataFrame.

    Por cada día se extrae: temperatura máx/mín, probabilidad de
    precipitación, viento (velocidad y racha máximas del día) y humedad
    relativa máx/mín.
    """
    filas = []
    for dia in prediccion.get("prediccion", {}).get("dia", []):
        fecha = dia["fecha"][:10]
        tmax = dia.get("temperatura", {}).get("maxima")
        tmin = dia.get("temperatura", {}).get("minima")

        probs = dia.get("probPrecipitacion", []) or []
        valores_precip = [p.get("value") for p in probs if p.get("value") is not None]
        prob_precip = max(valores_precip) if valores_precip else None

        humedad = dia.get("humedadRelativa", {}) or {}
        sensacion = dia.get("sensTermica", {}) or {}
        cielo = _dato_del_dia(dia.get("estadoCielo"), "value")
        viento = _dato_del_dia(dia.get("viento"), "direccion")

        filas.append({
            "fecha": fecha,
            "tmax": tmax,
            "tmin": tmin,
            "prob_precip": prob_precip,
            "hum_max": humedad.get("maxima"),
            "hum_min": humedad.get("minima"),
            "viento_max": _max_valor(dia.get("viento"), "velocidad"),
            "racha_max": _max_valor(dia.get("rachaMax"), "value"),
            "sens_max": sensacion.get("maxima"),
            "sens_min": sensacion.get("minima"),
            "uv_max": dia.get("uvMax"),  # AEMET solo lo da para los primeros días
            "cielo": (cielo or {}).get("value"),
            "cielo_texto": (cielo or {}).get("descripcion"),
            "viento_dir": (viento or {}).get("direccion"),
        })

    df = pd.DataFrame(filas)
    if not df.empty:
        df["fecha"] = pd.to_datetime(df["fecha"])
        for col in ["tmax", "tmin", "prob_precip", "hum_max", "hum_min", "sens_max", "sens_min", "uv_max"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


# Fechas en orden español ("6 sept") en ejes y ventanas emergentes.
FORMATO_FECHAS = dict(tickformat="%-d %b", hoverformat="%-d %b %Y")


def _rangeselector():
    """Botones de rango rápido (7d/30d/90d/Todo) para el eje de fechas de
    los gráficos históricos. No pide nada nuevo a AEMET: solo recorta la
    vista sobre los datos que ya están cargados en el gráfico."""
    return dict(
        buttons=[
            dict(count=7, label="7d", step="day", stepmode="backward"),
            dict(count=30, label="30d", step="day", stepmode="backward"),
            dict(count=90, label="90d", step="day", stepmode="backward"),
            dict(step="all", label="Todo"),
        ],
        bgcolor="#EEEEEE",
        activecolor=MATERIAL["indigo"],
        font=dict(color=MATERIAL["texto"], size=11),
    )


def construir_graficos_historico(df, normales_registros=None, df_provisional=None):
    """Devuelve una lista de fragmentos HTML, uno por variable (temperatura,
    precipitación, viento, humedad), cada uno pensado para ocupar el ancho
    completo de la página (en vez de un único gráfico con 4 paneles). Cada
    uno incluye botones de rango rápido (7d/30d/90d/Todo). La temperatura
    lleva además la banda de valores normales de la estación, si los hay."""
    if df.empty:
        return ['<p class="aviso">No se pudieron cargar datos históricos en esta ejecución.</p>']

    graficos = []
    layout_comun = dict(template="plotly_white", height=360, margin=dict(t=70, b=40, l=50, r=20))

    # Temperatura, sobre la banda normal (media de las máximas y de las
    # mínimas del periodo de referencia para cada época del año). Un día por encima o por
    # debajo de la banda se ve de un vistazo como cálido o frío.
    fig = go.Figure()
    series_rango = [df["tmax"], df["tmin"]]
    df_normal = normales_diarios(df["fecha"], normales_registros, ["tm_max_md", "tm_min_md"])
    if not df_normal.empty:
        fig.add_trace(go.Scatter(
            x=df_normal["fecha"], y=df_normal["tm_max_md"], name="Máx. normal",
            line=dict(color=MATERIAL["rojo"], width=1, dash="dash"), opacity=0.6,
            hovertemplate="%{y:.1f} °C",
        ))
        fig.add_trace(go.Scatter(
            x=df_normal["fecha"], y=df_normal["tm_min_md"], name="Mín. normal",
            line=dict(color=MATERIAL["azul"], width=1, dash="dash"), opacity=0.6,
            fill="tonexty", fillcolor="rgba(96,125,139,0.15)",
            hovertemplate="%{y:.1f} °C",
        ))
        series_rango += [df_normal["tm_max_md"], df_normal["tm_min_md"]]
    fig.add_trace(go.Scatter(x=df["fecha"], y=df["tmax"], name="Máxima", line=dict(color=MATERIAL["rojo"], width=2)))
    fig.add_trace(go.Scatter(x=df["fecha"], y=df["tmin"], name="Mínima", line=dict(color=MATERIAL["azul"], width=2)))
    # Días aún sin dato validado de AEMET, calculados con las lecturas
    # horarias: línea discontinua que continúa desde el último día validado.
    hay_provisional = df_provisional is not None and not df_provisional.empty
    if hay_provisional:
        enlace = df.iloc[[-1]][["fecha", "tmax", "tmin"]]
        prov = pd.concat([enlace, df_provisional[["fecha", "tmax", "tmin"]]], ignore_index=True)
        for col, color, nombre in [("tmax", MATERIAL["rojo"], "Máxima provisional"), ("tmin", MATERIAL["azul"], "Mínima provisional")]:
            fig.add_trace(go.Scatter(x=prov["fecha"], y=prov[col], name=nombre, line=dict(color=color, width=2, dash="dot")))
            series_rango.append(prov[col])
    fig.update_xaxes(rangeselector=_rangeselector(), **FORMATO_FECHAS)
    fig.update_yaxes(range=_rango_eje(series_rango, 5, 45, 2), title="°C")
    fig.update_layout(hovermode="x unified")
    fig.update_layout(title="Temperatura", legend=dict(orientation="h", y=-0.25, traceorder="normal"), **layout_comun)
    graficos.append(_html_grafico(fig))
    if hay_provisional:
        graficos.append(
            '<p class="aviso">Los últimos días (línea de puntos y barras claras) son provisionales: están '
            'calculados con las observaciones de cada hora, porque AEMET publica los datos diarios '
            'validados con unos 5 días de retraso. Pueden cambiar un poco cuando lleguen los definitivos.</p>'
        )

    # Precipitación
    if "prec" in df.columns:
        fig = go.Figure()
        fig.add_trace(go.Bar(x=df["fecha"], y=df["prec"], name="Precipitación", marker_color=MATERIAL["azul_claro"]))
        series_prec = [df["prec"]]
        if hay_provisional and "prec" in df_provisional.columns:
            fig.add_trace(go.Bar(x=df_provisional["fecha"], y=df_provisional["prec"], name="Provisional",
                                 marker=dict(color=MATERIAL["azul_claro"], opacity=0.45)))
            series_prec.append(df_provisional["prec"])
        fig.update_xaxes(rangeselector=_rangeselector(), **FORMATO_FECHAS)
        fig.update_yaxes(range=_rango_eje(series_prec, 0, 50, 5), title="mm")
        fig.update_layout(title="Precipitación", showlegend=False, **layout_comun)
        graficos.append(_html_grafico(fig))

    # Intensidad máxima de la lluvia: dice si fue torrencial mejor que el total.
    if "pintmax" in df.columns and (df["pintmax"] > 0).any():
        graficos.append(_grafico_intensidad_lluvia(df, layout_comun))

    # Viento
    fig = go.Figure()
    if "velmedia" in df.columns:
        fig.add_trace(go.Scatter(x=df["fecha"], y=df["velmedia"], name="Vel. media", line=dict(color=MATERIAL["indigo"], width=2)))
    if "racha" in df.columns:
        fig.add_trace(go.Scatter(x=df["fecha"], y=df["racha"], name="Racha máx.", line=dict(color=MATERIAL["morado"], width=1.5, dash="dot")))
    fig.update_xaxes(rangeselector=_rangeselector(), **FORMATO_FECHAS)
    fig.update_yaxes(range=_rango_eje([df.get("velmedia"), df.get("racha")], 0, 80, 5), title="km/h")
    fig.update_layout(title="Viento", legend=dict(orientation="h", y=-0.25), **layout_comun)
    graficos.append(_html_grafico(fig))

    # Humedad
    fig = go.Figure()
    if "hrmax" in df.columns:
        fig.add_trace(go.Scatter(x=df["fecha"], y=df["hrmax"], name="Humedad máx.", line=dict(color=MATERIAL["teal"], width=2)))
    if "hrmin" in df.columns:
        fig.add_trace(go.Scatter(x=df["fecha"], y=df["hrmin"], name="Humedad mín.", line=dict(color=MATERIAL["verde"], width=2)))
    fig.update_xaxes(rangeselector=_rangeselector(), **FORMATO_FECHAS)
    fig.update_yaxes(range=[0, 100], title="%")
    fig.update_layout(title="Humedad relativa", legend=dict(orientation="h", y=-0.25), **layout_comun)
    graficos.append(_html_grafico(fig))

    # Presión: banda entre la mínima y la máxima de cada día, sobre la presión
    # media normal de la estación. Las bajadas marcadas anuncian borrascas y
    # DANAs. AEMET la da a la altura de la estación (no reducida al nivel del
    # mar), igual que el valor normal, así que son comparables entre sí.
    if {"presmax", "presmin"} <= set(df.columns) and df["presmin"].notna().any():
        fig = go.Figure()
        series = [df["presmax"], df["presmin"]]
        fig.add_trace(go.Scatter(
            x=df["fecha"], y=df["presmax"], name="Máxima", line=dict(color=MATERIAL["gris"], width=1.5),
            hovertemplate="%{y:.1f} hPa",
        ))
        fig.add_trace(go.Scatter(
            x=df["fecha"], y=df["presmin"], name="Mínima", line=dict(color=MATERIAL["indigo"], width=1.5),
            fill="tonexty", fillcolor="rgba(63,81,181,0.12)", hovertemplate="%{y:.1f} hPa",
        ))
        df_normal = normales_diarios(df["fecha"], normales_registros, ["q_med_md"])
        if not df_normal.empty:
            fig.add_trace(go.Scatter(
                x=df_normal["fecha"], y=df_normal["q_med_md"], name="Media normal",
                line=dict(color=MATERIAL["normal"], width=1.5, dash="dash"),
                hovertemplate="%{y:.1f} hPa",
            ))
            series.append(df_normal["q_med_md"])
        fig.update_xaxes(rangeselector=_rangeselector(), **FORMATO_FECHAS)
        fig.update_yaxes(range=_rango_eje(series, 1000, 1025, 2), title="hPa")
        fig.update_layout(
            title="Presión atmosférica (a la altura de la estación)", hovermode="x unified",
            legend=dict(orientation="h", y=-0.25, traceorder="normal"), **layout_comun,
        )
        graficos.append(_html_grafico(fig))

    # Horas de sol, frente a la media normal de horas de sol diarias.
    if "sol" in df.columns and df["sol"].notna().any():
        fig = go.Figure()
        fig.add_trace(go.Bar(
            x=df["fecha"], y=df["sol"], name="Horas de sol", marker_color=MATERIAL["ambar"],
            hovertemplate="%{y:.1f} h<extra></extra>",
        ))
        df_normal = normales_diarios(df["fecha"], normales_registros, ["inso_md"])
        if not df_normal.empty:
            fig.add_trace(go.Scatter(
                x=df_normal["fecha"], y=df_normal["inso_md"], name="Media normal",
                line=dict(color=MATERIAL["normal"], width=1.5, dash="dash"),
                hovertemplate="%{y:.1f} h<extra>Media normal</extra>",
            ))
        fig.update_xaxes(rangeselector=_rangeselector(), **FORMATO_FECHAS)
        fig.update_yaxes(range=[0, 15], title="h")
        fig.update_layout(title="Horas de sol", legend=dict(orientation="h", y=-0.25), **layout_comun)
        graficos.append(_html_grafico(fig))
        faltan = int(df["sol"].isna().sum())
        if faltan:
            graficos.append(f'<p class="aviso">La estación no tiene dato de horas de sol en {faltan} de los {len(df)} días.</p>')

    return graficos


#: Clasificación de AEMET de la intensidad de la lluvia (mm/h):
#: (límite superior incluido, nombre).
CLASES_INTENSIDAD_LLUVIA = [(2, "débil"), (15, "moderada"), (30, "fuerte"), (60, "muy fuerte"), (None, "torrencial")]


def clase_intensidad_lluvia(mm_h):
    for limite, nombre in CLASES_INTENSIDAD_LLUVIA:
        if limite is None or mm_h <= limite:
            return nombre


def _grafico_intensidad_lluvia(df, layout_comun):
    """Intensidad máxima de la lluvia de cada día ('pintMax' de AEMET: la
    lluvia de los 10 minutos más intensos, expresada en mm/h). Las líneas
    marcan los umbrales de AEMET de lluvia fuerte, muy fuerte y torrencial."""
    datos = df[df["pintmax"] > 0]
    hora = datos["horapintmax"] if "horapintmax" in datos.columns else pd.Series("", index=datos.index)
    textos = [
        f"{clase_intensidad_lluvia(v).capitalize()}" + (f" · a las {h}" if isinstance(h, str) and ":" in h else "")
        for v, h in zip(datos["pintmax"], hora, strict=True)
    ]
    fig = go.Figure()
    fig.add_trace(go.Bar(
        x=datos["fecha"], y=datos["pintmax"], name="Intensidad máxima", marker_color=MATERIAL["azul"],
        customdata=textos, hovertemplate="%{y:.1f} mm/h<br>%{customdata}<extra></extra>",
    ))
    for umbral, nombre in [(15, "fuerte"), (30, "muy fuerte"), (60, "torrencial")]:
        fig.add_hline(
            y=umbral, line_width=1, line_dash="dot", line_color=MATERIAL["gris"],
            annotation_text=nombre, annotation_position="top left",
            annotation_font=dict(size=10, color=MATERIAL["gris"]),
        )
    fig.update_xaxes(rangeselector=_rangeselector(), **FORMATO_FECHAS, range=[df["fecha"].min(), df["fecha"].max() + pd.Timedelta(days=1)])
    fig.update_yaxes(range=_rango_eje([datos["pintmax"]], 0, 70, 10), title="mm/h")
    fig.update_layout(title="Intensidad máxima de la lluvia", showlegend=False, **layout_comun)
    return (
        _html_grafico(fig)
        + '<p class="aviso">Lluvia de los 10 minutos más intensos de cada día, en mm/h. Según AEMET, '
        'la lluvia es fuerte por encima de 15 mm/h, muy fuerte por encima de 30 y torrencial por encima de 60.</p>'
    )


HORAS_PREDICCION_HORARIA = 48


def _por_hora(lista):
    """{hora: valor} de una lista de AEMET con periodos de una hora ("08")."""
    resultado = {}
    for item in lista or []:
        periodo = str(item.get("periodo", ""))
        if len(periodo) == 2 and periodo.isdigit() and "value" in item:
            resultado[int(periodo)] = item["value"]
    return resultado


def _por_tramo(lista, hora):
    """Valor del tramo de varias horas ("0814" = de 8 a 14) que contiene `hora`."""
    for item in lista or []:
        periodo = str(item.get("periodo", ""))
        if len(periodo) == 4 and periodo.isdigit():
            inicio, fin = int(periodo[:2]), int(periodo[2:])
            dentro = inicio <= hora < fin if inicio < fin else hora >= inicio
            if dentro:
                return item.get("value")
    return None


def prediccion_horaria_a_dataframe(prediccion, ahora=None):
    """Convierte la predicción horaria de AEMET en (DataFrame, noches).

    El DataFrame tiene una fila por hora (hora oficial española) desde la
    hora actual hasta HORAS_PREDICCION_HORARIA horas después: temperatura,
    sensación térmica, precipitación (mm), probabilidad de precipitación y
    de tormenta (%, por tramos de 6 horas), humedad, viento, racha y
    dirección. `noches` es una lista de (inicio, fin) entre la puesta y la
    salida del sol, para sombrear la noche en los gráficos."""
    filas, soles = [], []
    for dia in prediccion.get("prediccion", {}).get("dia", []):
        fecha = pd.Timestamp(dia["fecha"][:10])
        temperatura = _por_hora(dia.get("temperatura"))
        sensacion = _por_hora(dia.get("sensTermica"))
        precipitacion = _por_hora(dia.get("precipitacion"))
        humedad = _por_hora(dia.get("humedadRelativa"))
        velocidad, direccion, racha = {}, {}, {}
        for item in dia.get("vientoAndRachaMax") or []:
            periodo = str(item.get("periodo", ""))
            if not (len(periodo) == 2 and periodo.isdigit()):
                continue
            if "velocidad" in item:
                velocidad[int(periodo)] = (item.get("velocidad") or [None])[0]
                direccion[int(periodo)] = (item.get("direccion") or [None])[0]
            elif "value" in item:
                racha[int(periodo)] = item["value"]
        for hora in sorted(temperatura):
            filas.append({
                "fecha": fecha + pd.Timedelta(hours=hora),
                "temp": temperatura.get(hora),
                "sens": sensacion.get(hora),
                "prec": precipitacion.get(hora),
                "prob_precip": _por_tramo(dia.get("probPrecipitacion"), hora),
                "prob_tormenta": _por_tramo(dia.get("probTormenta"), hora),
                "hum": humedad.get(hora),
                "viento": velocidad.get(hora),
                "racha": racha.get(hora),
                "dir": direccion.get(hora),
            })
        orto, ocaso = dia.get("orto"), dia.get("ocaso")
        if orto and ocaso and ":" in orto and ":" in ocaso:
            soles.append((fecha + pd.Timedelta(orto + ":00"), fecha + pd.Timedelta(ocaso + ":00")))

    df = pd.DataFrame(filas)
    if df.empty:
        return df, []
    for col in ["temp", "sens", "prec", "prob_precip", "prob_tormenta", "hum", "viento", "racha"]:
        # "Ip" = precipitación inapreciable.
        df[col] = pd.to_numeric(df[col].astype(str).str.replace("Ip", "0", regex=False).str.replace(",", "."), errors="coerce")
    ahora = ahora or pd.Timestamp(datetime.now(ZONA_HORARIA).replace(tzinfo=None)).floor("h")
    df = df[(df["fecha"] >= ahora) & (df["fecha"] <= ahora + pd.Timedelta(hours=HORAS_PREDICCION_HORARIA))]
    df = df.drop_duplicates("fecha").reset_index(drop=True)

    noches = []
    for (_, ocaso), (orto_siguiente, _) in zip(soles, soles[1:] + [(None, None)], strict=True):
        fin = orto_siguiente if orto_siguiente is not None else ocaso + pd.Timedelta(hours=11)
        noches.append((ocaso, fin))
    if soles:
        noches.insert(0, (soles[0][0].normalize(), soles[0][0]))  # madrugada del primer día
    return df, noches


HORAS_EVOLUCION = 72


def construir_graficos_estacion(observaciones, horas=HORAS_EVOLUCION, ahora=None):
    """Gráficos de las últimas `horas` horas medidas por la estación, en hora
    local: temperatura (con la máxima y la mínima de cada hora), lluvia de
    cada hora con el acumulado, viento medio y racha (con su dirección al
    pasar el ratón) y humedad. Las noches van separadas por días."""
    df = _observaciones_a_dataframe(observaciones)
    if df.empty:
        return []
    for col in ("vv", "hr", "dv"):
        df[col] = pd.to_numeric(df[col], errors="coerce") if col in df.columns else float("nan")
    fin = pd.Timestamp(ahora).tz_convert("UTC").tz_localize(None) if ahora is not None else df["fint"].max()
    df = df[df["fint"] > fin - pd.Timedelta(hours=horas)].copy()
    if df.empty:
        return []
    df["hora"] = df["fint"].dt.tz_localize("UTC").dt.tz_convert(ZONA_HORARIA).dt.tz_localize(None)
    layout_comun = dict(template="plotly_white", height=280, margin=dict(t=50, b=40, l=50, r=20), hovermode="x unified")
    formato_x = dict(tickformat="%a %-d", hoverformat="%a %-d, %H h", dtick=24 * 3600 * 1000, tickangle=0)
    graficos = []

    def terminar(fig, titulo, eje, rango, leyenda=False):
        for dia in pd.date_range(df["hora"].min().normalize() + pd.Timedelta(days=1), df["hora"].max(), freq="D"):
            fig.add_vline(x=dia, line_width=1, line_dash="dot", line_color=MATERIAL["gris"], opacity=0.4)
        fig.update_xaxes(**formato_x)
        fig.update_layout(yaxis_range=rango, yaxis_title=eje)  # solo el eje principal (la lluvia tiene otro)
        fig.update_layout(title=titulo, showlegend=leyenda, legend=dict(orientation="h", y=-0.25), **layout_comun)
        graficos.append(_html_grafico(fig))

    if df["ta"].notna().any():
        fig = go.Figure()
        if df["tamax"].notna().any() and df["tamin"].notna().any():
            fig.add_trace(go.Scatter(x=df["hora"], y=df["tamax"], mode="lines", line=dict(width=0), showlegend=False, hoverinfo="skip"))
            fig.add_trace(go.Scatter(x=df["hora"], y=df["tamin"], mode="lines", line=dict(width=0), fill="tonexty",
                                     fillcolor="rgba(244,67,54,0.15)", name="Máx. y mín. de cada hora", hoverinfo="skip"))
        fig.add_trace(go.Scatter(x=df["hora"], y=df["ta"], name="Temperatura", line=dict(color=MATERIAL["rojo"], width=2),
                                 hovertemplate="%{y:.1f} °C"))
        terminar(fig, "Temperatura", "°C", _rango_eje([df["ta"], df["tamax"], df["tamin"]], 10, 30, 1))

    if df["prec"].notna().any():
        total = df["prec"].fillna(0).sum()
        fig = go.Figure()
        fig.add_trace(go.Bar(x=df["hora"], y=df["prec"], name="Lluvia de la hora", marker_color=MATERIAL["azul"],
                             hovertemplate="%{y:.1f} mm"))
        fig.add_trace(go.Scatter(x=df["hora"], y=df["prec"].fillna(0).cumsum(), name="Acumulada", yaxis="y2",
                                 line=dict(color=MATERIAL["indigo"], width=1.5, dash="dot"), hovertemplate="%{y:.1f} mm acumulados"))
        fig.update_layout(yaxis2=dict(overlaying="y", side="right", showgrid=False, rangemode="tozero", title="acum."))
        terminar(fig, f"Lluvia ({_es(total)} mm en {horas} h)", "mm/h", _rango_eje([df["prec"]], 0, 2, 0.5), leyenda=True)

    if df["vv"].notna().any() or df["vmax"].notna().any():
        direcciones = []
        for d, v, hora, t in zip(df["dv"], df["vv"] * 3.6, df["hora"], df["ta"], strict=True):
            sector = _sector_viento(d) if pd.notna(d) else None
            if pd.notna(v) and v < CALMA_KMH:
                direcciones.append("· calma")
            elif sector:
                direcciones.append(f"del {sector} · {texto_nombre_viento(sector, v, hora, t)}")
            else:
                direcciones.append("")
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=df["hora"], y=df["vv"] * 3.6, name="Viento medio", line=dict(color=MATERIAL["indigo"], width=2),
                                 customdata=direcciones, hovertemplate="%{y:.0f} km/h %{customdata}"))
        fig.add_trace(go.Scatter(x=df["hora"], y=df["vmax"] * 3.6, name="Racha", mode="markers",
                                 marker=dict(color=MATERIAL["morado"], size=5), hovertemplate="racha %{y:.0f} km/h"))
        terminar(fig, "Viento", "km/h", _rango_eje([df["vv"] * 3.6, df["vmax"] * 3.6], 0, 40, 5), leyenda=True)

    if df["hr"].notna().any():
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=df["hora"], y=df["hr"], name="Humedad", line=dict(color=MATERIAL["teal"], width=2),
                                 hovertemplate="%{y:.0f} %"))
        terminar(fig, "Humedad relativa", "%", [0, 100])
    return graficos


def construir_graficos_boya(df, nombre_boya):
    """Gráficos de las últimas HORAS_BOYA horas de la boya: temperatura del
    agua y altura significativa del oleaje (con periodo y dirección al pasar
    el ratón). Las horas se muestran en hora local."""
    if df is None or df.empty:
        return []
    datos = df.copy()
    datos["hora"] = datos["fecha"].dt.tz_localize("UTC").dt.tz_convert(ZONA_HORARIA).dt.tz_localize(None)
    layout_comun = dict(template="plotly_white", height=280, margin=dict(t=50, b=40, l=50, r=20), hovermode="x unified")
    formato_x = dict(tickformat="%a %-d", hoverformat="%a %-d, %H h", dtick=24 * 3600 * 1000, tickangle=0)
    graficos = []

    if "WaterTemp" in datos.columns and datos["WaterTemp"].notna().any():
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=datos["hora"], y=datos["WaterTemp"], name="Temperatura del agua",
                                 line=dict(color=MATERIAL["azul"], width=2), hovertemplate="%{y:.1f} °C"))
        valores = datos["WaterTemp"].dropna()
        fig.update_xaxes(**formato_x)
        fig.update_yaxes(range=[valores.min() - 0.5, valores.max() + 0.5], title="°C")
        # El nombre de la boya ya está en el título del bloque; aquí, títulos cortos para el móvil.
        fig.update_layout(title="Temperatura del agua", showlegend=False, **layout_comun)
        graficos.append(_html_grafico(fig))

    if "Hm0" in datos.columns and datos["Hm0"].notna().any():
        detalles = [
            " · ".join(t for t in (
                f"periodo {tp:.0f} s" if pd.notna(tp) else "",
                f"del {_sector_viento(d)}" if pd.notna(d) and _sector_viento(d) else "",
            ) if t) or "—"
            for tp, d in zip(datos.get("Tp", pd.Series(index=datos.index)), datos.get("MeanDir", pd.Series(index=datos.index)), strict=True)
        ]
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=datos["hora"], y=datos["Hm0"], name="Altura significativa",
                                 line=dict(color=MATERIAL["teal"], width=2), fill="tozeroy",
                                 fillcolor="rgba(0,150,136,0.12)", customdata=detalles,
                                 hovertemplate="%{y:.2f} m · %{customdata}"))
        fig.update_xaxes(**formato_x)
        fig.update_yaxes(range=_rango_eje([datos["Hm0"]], 0, 2, 0.3), title="m")
        fig.update_layout(title="Oleaje: altura significativa", showlegend=False, **layout_comun)
        graficos.append(_html_grafico(fig))
    return graficos


#: Iconos por código de estado del cielo de AEMET (sin la "n" de noche).
#: Códigos: 11 despejado, 12 poco nuboso, 13 intervalos nubosos, 14 nuboso,
#: 15 muy nuboso, 16 cubierto, 17 nubes altas; 2x lluvia, 3x nieve, 4x lluvia
#: escasa, 5x tormenta, 6x tormenta con lluvia escasa, 7x nieve escasa,
#: 81 niebla, 82 bruma, 83 calima.
ICONOS_CIELO = {"11": "☀️", "12": "🌤️", "13": "⛅", "14": "🌥️", "15": "☁️", "16": "☁️", "17": "🌤️"}
ICONOS_GRUPO_CIELO = {"2": "🌧️", "3": "🌨️", "4": "🌦️", "5": "⛈️", "6": "⛈️", "7": "🌨️", "8": "🌫️"}


def icono_cielo(codigo):
    codigo = str(codigo or "").rstrip("n")
    if codigo in ICONOS_CIELO:
        return ICONOS_CIELO[codigo]
    return ICONOS_GRUPO_CIELO.get(codigo[:1], "🌡️")


#: Escala de color de temperatura (°C, color), de frío a calor. Solo
#: acompaña a los números (nunca los sustituye): la barra de cada día.
ESCALA_TEMPERATURA = [
    (-5, (57, 73, 171)), (5, (30, 136, 229)), (12, (38, 166, 154)), (18, (156, 204, 101)),
    (24, (255, 202, 40)), (30, (251, 140, 0)), (36, (229, 57, 53)), (42, (136, 14, 79)),
]


#: Escala de color del viento (km/h, color): de verde claro (flojo) a
#: verde oscuro y marrón (fuerte). Igual que la de temperatura, solo
#: acompaña a los números: la barra de viento de cada día.
ESCALA_VIENTO = [
    (0, (217, 240, 163)), (20, (120, 198, 121)), (40, (35, 132, 67)), (60, (140, 81, 10)), (80, (84, 48, 5)),
]
#: Velocidad (km/h) que llena la barra de viento, salvo que la semana traiga más.
TOPE_BARRA_VIENTO = 60


def _color_escala(escala, v):
    """Color de una escala [(valor, (r, g, b)), ...], interpolando entre sus puntos."""
    if v <= escala[0][0]:
        r, g, b = escala[0][1]
    elif v >= escala[-1][0]:
        r, g, b = escala[-1][1]
    else:
        for (v0, c0), (v1, c1) in pairwise(escala):
            if v0 <= v <= v1:
                k = (v - v0) / (v1 - v0)
                r, g, b = (round(a + (z - a) * k) for a, z in zip(c0, c1, strict=True))
                break
    return f"#{r:02X}{g:02X}{b:02X}"


def color_temperatura(t):
    """Color de la escala de temperatura, interpolando entre sus puntos."""
    return _color_escala(ESCALA_TEMPERATURA, t)


def color_viento(v):
    """Color de la escala de viento, interpolando entre sus puntos."""
    return _color_escala(ESCALA_VIENTO, v)


def _barra_viento(medio, racha, tope):
    """Barra del viento de un día, en una escala de 0 a `tope` km/h: se
    llena desde 0 hasta el valor más alto previsto (la racha máxima o, si
    AEMET no la da, el viento medio), con el color de la escala de viento."""
    if medio is None or pd.isna(medio):
        return ""
    fuerte = racha if racha is not None and pd.notna(racha) and racha > medio else medio
    ancho = min(max(100 * fuerte / tope, 4), 100)
    return (
        f'<div class="rango-semana rango-viento" aria-hidden="true"><span style="left:0%;width:{ancho:.0f}%;'
        f'background:linear-gradient(90deg,{color_viento(0)},{color_viento(fuerte)});"></span></div>'
    )


#: Categorías del índice UV de la OMS: (hasta, nombre, color).
CATEGORIAS_UV = [
    (2, "bajo", "#289500"), (5, "moderado", "#F7E400"), (7, "alto", "#F85900"),
    (10, "muy alto", "#D8001D"), (None, "extremo", "#6B49C8"),
]


def categoria_uv(valor):
    for limite, nombre, color in CATEGORIAS_UV:
        if limite is None or valor <= limite:
            return nombre, color


#: Etiqueta corta de cada récord para las tarjetas de la predicción.
ETIQUETAS_RECORD = {"tmax": "de calor", "tmin": "de frío", "prec": "de lluvia"}


def construir_tarjetas_pronostico(df, extremos=None):
    """Una tarjeta por día de la predicción: estado del cielo, máxima y
    mínima, probabilidad de lluvia y viento, y una etiqueta si ese día
    podría batir (o rozar) un récord mensual de la estación. En pantallas
    estrechas cada tarjeta se convierte en una fila."""
    if df.empty:
        return ""
    records = {}
    for fecha, resultado, clave, texto in _records_en(df, extremos, prevision=True):
        records.setdefault(fecha, []).append((resultado, clave, texto))
    hoy = pd.Timestamp(datetime.now(ZONA_HORARIA).date())
    # Rango de toda la semana, para situar la barra de cada día dentro de él.
    semana_min, semana_max = df["tmin"].min(), df["tmax"].max()
    amplitud = max((semana_max - semana_min) if pd.notna(semana_max) and pd.notna(semana_min) else 0, 1)
    # La barra de viento va de 0 a TOPE_BARRA_VIENTO km/h (o a la racha más fuerte de la semana).
    vientos = [df[c].max() for c in ("viento_max", "racha_max") if c in df.columns]
    tope_viento = max([TOPE_BARRA_VIENTO, *(v for v in vientos if pd.notna(v))])
    tarjetas = []
    for fila in df.itertuples():
        dias = (fila.fecha - hoy).days
        nombre = "Hoy" if dias == 0 else "Mañana" if dias == 1 else f"{DIAS_SEMANA[fila.fecha.weekday()].capitalize()} {fila.fecha.day}"
        texto_cielo = html.escape(str(getattr(fila, "cielo_texto", "") or ""))
        icono = icono_cielo(getattr(fila, "cielo", None))
        temps = " / ".join(
            f'<span class="{clase}">{v:.0f}°</span>'
            for v, clase in ((fila.tmax, "t-max"), (fila.tmin, "t-min")) if pd.notna(v)
        )
        barra = ""
        if pd.notna(fila.tmax) and pd.notna(fila.tmin):
            izquierda = 100 * (fila.tmin - semana_min) / amplitud
            ancho = max(100 * (fila.tmax - fila.tmin) / amplitud, 4)
            barra = (
                f'<div class="rango-semana" aria-hidden="true"><span style="left:{izquierda:.0f}%;width:{ancho:.0f}%;'
                f'background:linear-gradient(90deg,{color_temperatura(fila.tmin)},{color_temperatura(fila.tmax)});"></span></div>'
            )
        lluvia = (f'<span aria-hidden="true">💧</span><span class="solo-lector">Probabilidad de lluvia:</span> {fila.prob_precip:.0f} %'
                  if pd.notna(fila.prob_precip) else "")
        uv = getattr(fila, "uv_max", None)
        if uv is not None and pd.notna(uv):  # AEMET solo lo da para los primeros días
            nombre_uv, color_uv = categoria_uv(uv)
            texto_uv = "#1A1A1A" if nombre_uv == "moderado" else "#FFFFFF"
            lluvia += (f' <span class="uv-tarjeta" style="background:{color_uv};color:{texto_uv}" '
                       f'title="Índice UV máximo: {uv:.0f} ({nombre_uv})">UV {uv:.0f}'
                       f'<span class="solo-lector"> ({nombre_uv})</span></span>')
        viento = barra_viento = ""
        medio, racha = getattr(fila, "viento_max", None), getattr(fila, "racha_max", None)
        if pd.notna(medio):
            direccion = getattr(fila, "viento_dir", None)
            if racha is not None and pd.notna(racha) and racha > medio:
                cifras = (f'<span class="solo-lector">Viento medio y racha máxima:</span> '
                          f'{medio:.0f}–{racha:.0f} km/h')
            else:
                cifras = f'<span class="solo-lector">Viento:</span> {medio:.0f} km/h'
            nombre_v = html_nombre_viento(str(direccion), medio) if direccion else ""  # «nombre» es el del día
            sector_txt = f" {html.escape(str(direccion))}" if direccion and direccion != "C" else ""
            viento = f'<span aria-hidden="true">💨</span>{cifras}{sector_txt}' + (f" · {nombre_v}" if nombre_v else "")
            barra_viento = _barra_viento(medio, racha, tope_viento)
        etiquetas = "".join(
            f'<span class="etiqueta-record record-{resultado}" title="{html.escape(texto)}">'
            f'{"🏆 Récord" if resultado == "supera" else "Casi récord"} {ETIQUETAS_RECORD[clave]}'
            f'<span class="solo-lector">. {html.escape(texto)}</span></span>'
            for resultado, clave, texto in records.get(fila.fecha, [])
        )
        tarjetas.append(
            f'<div class="dia-pronostico">'
            f'<p class="dia-nombre">{nombre}</p>'
            f'<p class="dia-icono" role="img" aria-label="{texto_cielo or "estado del cielo"}">{icono}</p>'
            f'<p class="dia-cielo">{texto_cielo}</p>'
            f'<p class="dia-temps">{temps}</p>'
            f"{barra}"
            f'<p class="dia-detalle">{lluvia}</p>'
            f'<p class="dia-detalle">{viento}</p>'
            f"{barra_viento}"
            + (f'<p class="dia-records">{etiquetas}</p>' if etiquetas else "")
            + "</div>"
        )
    return f'<div class="dias-pronostico">{"".join(tarjetas)}</div>'


ETIQUETAS_ACUERDO = {"si": "Coinciden", "algo": "Alguna duda", "dudas": "Hay dudas"}
#: Color de cada fuente en «Comparar modelos» y «¿Cuánto aciertan?».
COLORES_MODELOS = {"AEMET": "#F57C00", "ECMWF": "#1E63C4", "ICON": "#E8B500", "Météo-France": "#D32F2F", "GFS": "#2E9E44",
                   modelo_propio.NOMBRE: "#7B3FA0"}


def _nombre_dia_corto(fecha, hoy):
    """Como en las tarjetas: Hoy, Mañana, Mié 7..."""
    dias = (fecha - hoy).days
    return "Hoy" if dias == 0 else "Mañana" if dias == 1 else f"{DIAS_SEMANA[fecha.weekday()].capitalize()} {fecha.day}"


def _unir_es(partes):
    """["a", "b", "c"] -> "a, b y c"."""
    return partes[0] if len(partes) == 1 else ", ".join(partes[:-1]) + " y " + partes[-1]


def _rango_mm(valores):
    a, b = min(valores), max(valores)
    return f"{a:.0f} mm" if round(a) == round(b) else f"{a:.0f}–{b:.0f} mm"


def resumen_modelos(acuerdo, hoy=None):
    """Frase con lo que dicen los modelos: qué días coinciden y, en los que
    no, en qué difieren (temperatura o lluvia)."""
    if not acuerdo:
        return ""
    hoy = hoy if hoy is not None else pd.Timestamp(datetime.now(ZONA_HORARIA).date())
    if all(d["nivel"] == "si" for d in acuerdo):
        return "Los modelos coinciden todos los días."
    frases = []
    coinciden = [_nombre_dia(d["fecha"], hoy) for d in acuerdo if d["nivel"] == "si"]
    if coinciden:
        frases.append(f"Coinciden {_unir_es(coinciden)}.")
    for d in acuerdo:
        if d["nivel"] == "si":
            continue
        detalles = []
        for clave, palabra in (("tmax", "máxima"), ("tmin", "mínima")):
            if d[clave] and d[clave][1] - d[clave][0] >= SEPARACION_DUDA[clave][0]:
                detalles.append(f"{palabra} entre {d[clave][0]:.0f}° y {d[clave][1]:.0f}°")
        if 0 < len(d["con_lluvia"]) < d["modelos_lluvia"]:
            n = len(d["con_lluvia"])
            detalles.append(f"{n} de {d['modelos_lluvia']} modelos {'da' if n == 1 else 'dan'} lluvia ({_rango_mm(d['con_lluvia'])})")
        texto = f"{ETIQUETAS_ACUERDO[d['nivel']]} {_nombre_dia(d['fecha'], hoy)}"
        frases.append(f"{texto}: {'; '.join(detalles)}." if detalles else f"{texto}.")
    return " ".join(frases)


def _chip_temperatura(t):
    claro = t < 8 or t >= 36  # en los extremos de la escala el fondo es oscuro
    return (f'<span class="chip-temp" style="background:{color_temperatura(t)};'
            f'color:{"#FFFFFF" if claro else "#1A1A1A"}">{t:.0f}°</span>')


def construir_tabla_modelos(df_pred, df_modelos, acuerdo, hoy=None):
    """Tabla «Comparar modelos»: una fila por modelo (AEMET la primera) y
    una columna por día, con máxima / mínima y, debajo, la lluvia (AEMET da
    probabilidad; los demás, mm). La última fila, el acuerdo de cada día."""
    if not acuerdo:
        return ""
    hoy = hoy if hoy is not None else pd.Timestamp(datetime.now(ZONA_HORARIA).date())
    fechas = [d["fecha"] for d in acuerdo]
    cabecera = "".join(f"<th>{_nombre_dia_corto(f, hoy)}</th>" for f in fechas)

    def celda(tmax, tmin, abajo):
        if pd.isna(tmax) and pd.isna(tmin):
            return '<td class="sin-dato">–</td>'
        temps = (_chip_temperatura(tmax) if pd.notna(tmax) else "–") + (f"/{tmin:.0f}°" if pd.notna(tmin) else "")
        return f"<td>{temps}<small>{abajo}</small></td>"

    filas = []
    aemet = df_pred.set_index("fecha")
    celdas = []
    for f in fechas:
        prob = aemet.at[f, "prob_precip"] if "prob_precip" in aemet.columns else None
        celdas.append(celda(aemet.at[f, "tmax"], aemet.at[f, "tmin"], f"{prob:.0f} %" if pd.notna(prob) else "–"))
    filas.append(f'<tr class="fila-aemet"><th>AEMET<small class="solo-escritorio">España</small></th>{"".join(celdas)}</tr>')
    for _, nombre, organismo in MODELOS:
        del_modelo = df_modelos[df_modelos["modelo"] == nombre].set_index("fecha")
        if del_modelo.empty:
            continue
        celdas = []
        for f in fechas:
            if f not in del_modelo.index:
                celdas.append('<td class="sin-dato">–</td>')
                continue
            mm = del_modelo.at[f, "prec"]
            if pd.isna(mm):
                lluvia = "–"
            elif mm < LLUVIA_MODELO:
                lluvia = "sin lluvia" if mm < 0.05 else "&lt; 1 mm"
            else:
                lluvia = f'<span class="chip q{_clase(mm, CLASES_LLUVIA_DIA)}">{_es(mm, 0)} mm</span>'
            celdas.append(celda(del_modelo.at[f, "tmax"], del_modelo.at[f, "tmin"], lluvia))
        filas.append(f'<tr><th>{html.escape(nombre)}<small class="solo-escritorio">{html.escape(organismo)}</small></th>{"".join(celdas)}</tr>')
    pie = "".join(f'<td><span class="acuerdo acuerdo-{d["nivel"]}">{ETIQUETAS_ACUERDO[d["nivel"]]}</span></td>' for d in acuerdo)
    return (
        f'<div class="scroll-tabla"><table class="tabla-modelos"><thead><tr><th></th>{cabecera}</tr></thead>'
        f'<tbody>{"".join(filas)}</tbody><tfoot><tr><th>Acuerdo</th>{pie}</tr></tfoot></table></div>'
    )


#: Nombres cortos para el eje del mapa de lluvia (en el móvil no caben los largos).
NOMBRES_CORTOS_MODELOS = {"Météo-France": "Météo-Fr."}
#: Tramos de la lluvia por horas (mm/h) como los del calendario: (desde,
#: color, etiqueta). Hasta 0,1 mm no cuenta como lluvia.
TRAMOS_LLUVIA_HORA = [(0, "#EBEDF0", "&lt; 0,1"), (0.1, "#BDD7EE", "0,1–1"), (1, "#6BAED6", "1–5"),
                      (5, "#3182BD", "5–15"), (15, "#54278F", "15–30"), (30, "#2D004B", "≥ 30")]


def _tramo_lluvia_hora(mm):
    if mm is None or pd.isna(mm):
        return None
    # Algún modelo da a veces valores negativos minúsculos: cuentan como el primer tramo (sin lluvia).
    return max((i for i, (desde, _, _) in enumerate(TRAMOS_LLUVIA_HORA) if mm >= desde), default=0)


def construir_graficos_horas_modelos(df_horas):
    """Próximas HORAS_MODELOS horas según cada modelo: temperatura en líneas
    y la lluvia como mapa (una fila por modelo, cada hora coloreada por su
    cantidad) o, con la casilla, en líneas. Devuelve el HTML del bloque."""
    if df_horas is None or df_horas.empty:
        return ""
    layout_comun = dict(template="plotly_white", margin=dict(t=45, b=40, l=50, r=20))
    formato_x = dict(tickformat="%H h<br>%a %-d", hoverformat="%a %-d, %H h", dtick=12 * 3600 * 1000, tickangle=0)
    modelos = [n for _, n, _ in MODELOS if (df_horas["modelo"] == n).any()]
    dias = pd.date_range(df_horas["hora"].min().normalize() + pd.Timedelta(days=1), df_horas["hora"].max(), freq="D")

    def separar_dias(fig):
        for dia in dias:
            fig.add_vline(x=dia, line_width=1, line_dash="dot", line_color=MATERIAL["gris"], opacity=0.5)

    def lineas(columna, titulo, eje, unidad, rango, forma="linear"):
        fig = go.Figure()
        for nombre in modelos:
            sub = df_horas[df_horas["modelo"] == nombre]
            fig.add_trace(go.Scatter(x=sub["hora"], y=sub[columna], name=nombre, line=dict(color=COLORES_MODELOS[nombre], width=2, shape=forma),
                                     hovertemplate=f"%{{y:.1f}} {unidad}"))
        separar_dias(fig)
        fig.update_xaxes(**formato_x)
        fig.update_yaxes(range=rango, title=eje)
        fig.update_layout(title=titulo, height=300, hovermode="x unified", legend=dict(orientation="h", y=-0.3), **layout_comun)
        return _html_grafico(fig)

    temperatura = lineas("temp", "Temperatura por horas", "°C", "°C", _rango_eje([df_horas["temp"]], 10, 30, 1))
    tabla = df_horas.pivot_table(index="modelo", columns="hora", values="prec", aggfunc="first").reindex(modelos)
    # El color va por tramos (como el calendario): z es el tramo y la cantidad va aparte, para el texto.
    tramos = [[_tramo_lluvia_hora(v) for v in fila] for fila in tabla.values]
    n = len(TRAMOS_LLUVIA_HORA)
    escala = [p for i, (_, color, _) in enumerate(TRAMOS_LLUVIA_HORA) for p in ([i / n, color], [(i + 1) / n, color])]
    textos = [[f"{nombre}: {_es(v)} mm" if pd.notna(v) else f"{nombre}: sin dato" for v in fila]
              for nombre, fila in zip(modelos, tabla.values, strict=True)]
    fig = go.Figure(go.Heatmap(
        z=tramos, x=tabla.columns, y=[NOMBRES_CORTOS_MODELOS.get(nm, nm) for nm in modelos], customdata=textos,
        colorscale=escala, zmin=-0.5, zmax=n - 0.5, ygap=3,
        colorbar=dict(title="mm/h", thickness=10, tickvals=list(range(n)), ticktext=[t for _, _, t in TRAMOS_LLUVIA_HORA]),
        hovertemplate="%{customdata}<extra>%{x|%a %-d, %H h}</extra>",
    ))
    separar_dias(fig)
    fig.update_xaxes(**formato_x)
    fig.update_yaxes(autorange="reversed")
    fig.update_layout(title="Lluvia por horas en cada modelo", height=110 + 38 * len(modelos), **layout_comun)
    mapa = _html_grafico(fig)
    lluvia_lineas = lineas("prec", "Lluvia por horas (mm en cada hora)", "mm/h", "mm",
                           _rango_eje([df_horas["prec"]], 0, 5, 1), forma="hvh")
    return (
        f'<div class="graficos-apilados horas-modelos">{temperatura}'
        '<label class="cal-modo modo-lluvia"><input type="checkbox" class="lluvia-en-lineas"> Lluvia en líneas</label>'
        f'<div class="vista-lluvia" data-vista="mapa">{mapa}</div>'
        f'<div class="vista-lluvia" data-vista="lineas" hidden>{lluvia_lineas}</div></div>'
    )


def construir_graficos_modelos(df_pred, df_modelos):
    """Gráfico de abanico: máxima y mínima de cada modelo (AEMET, más
    gruesa) con la franja entre el más alto y el más bajo sombreada
    (estrecha: coinciden; ancha: dudas); y la lluvia de cada modelo."""
    if df_pred.empty or df_modelos.empty:
        return []
    fechas = df_pred["fecha"]
    df_modelos = df_modelos[df_modelos["fecha"].isin(fechas)]
    series = {"AEMET": df_pred.set_index("fecha")[["tmax", "tmin"]]}
    for _, nombre, _ in MODELOS:
        del_modelo = df_modelos[df_modelos["modelo"] == nombre].set_index("fecha")
        if not del_modelo.empty:
            series[nombre] = del_modelo.reindex(fechas)[["tmax", "tmin", "prec"]]
    layout_comun = dict(template="plotly_white", height=340, margin=dict(t=50, b=40, l=50, r=20))
    graficos = []

    fig = go.Figure()
    for columna, relleno in (("tmax", "rgba(244,81,30,0.18)"), ("tmin", "rgba(30,136,229,0.18)")):
        tabla = pd.concat({n: s[columna] for n, s in series.items()}, axis=1)
        fig.add_trace(go.Scatter(x=tabla.index, y=tabla.max(axis=1), mode="lines", line=dict(width=0),
                                 showlegend=False, hoverinfo="skip"))
        fig.add_trace(go.Scatter(x=tabla.index, y=tabla.min(axis=1), mode="lines", line=dict(width=0),
                                 fill="tonexty", fillcolor=relleno, showlegend=False, hoverinfo="skip"))
    for nombre, s in series.items():
        ancho = 3 if nombre == "AEMET" else 1.5
        for columna, palabra in (("tmax", "máx."), ("tmin", "mín.")):
            fig.add_trace(go.Scatter(
                x=s.index, y=s[columna], name=nombre, legendgroup=nombre, showlegend=columna == "tmax",
                mode="lines+markers", marker=dict(size=5 if nombre == "AEMET" else 3),
                line=dict(color=COLORES_MODELOS[nombre], width=ancho),
                hovertemplate=f"{nombre} {palabra}: %{{y:.0f}} °C<extra></extra>",
            ))
    fig.update_xaxes(tickformat="%a %-d", hoverformat="%A %-d de %B")
    fig.update_yaxes(range=_rango_eje([df_pred["tmax"], df_pred["tmin"], df_modelos["tmax"], df_modelos["tmin"]], 10, 35, 2), title="°C")
    fig.update_layout(title="Máxima y mínima según cada modelo", hovermode="x unified",
                      legend=dict(orientation="h", y=-0.2), **layout_comun)
    graficos.append(_html_grafico(fig))

    fig = go.Figure()
    for nombre, s in series.items():
        if "prec" in s.columns:
            fig.add_trace(go.Bar(x=s.index, y=s["prec"], name=nombre, marker_color=COLORES_MODELOS[nombre],
                                 hovertemplate=f"{nombre}: %{{y:.1f}} mm<extra></extra>"))
    fig.update_xaxes(tickformat="%a %-d", hoverformat="%A %-d de %B")
    fig.update_yaxes(range=_rango_eje([df_modelos["prec"]], 0, 10, 2), title="mm")
    fig.update_layout(title="Lluvia según cada modelo", barmode="group", hovermode="x unified",
                      legend=dict(orientation="h", y=-0.2), **layout_comun)
    graficos.append(_html_grafico(fig))
    return graficos


# --- ¿Cuánto aciertan? -----------------------------------------------------
# Cada día se guarda lo que dice cada fuente (AEMET y los modelos) para los
# próximos días, en data/previsiones_<idema>.csv (se sube al repositorio con
# la caché del histórico), y se compara con lo que midió la estación.

FUENTES_PREVISION = ["AEMET", *(nombre for _, nombre, _ in MODELOS), modelo_propio.NOMBRE]
ANTELACIONES = range(1, 7)  # días entre la previsión y el día previsto
PLAZOS_ACIERTO = (1, 3, 5)  # los que se pueden elegir en el resumen
DIAS_ACIERTO = 30  # días que entran en el resumen
DIAS_ARCHIVO = 75  # se conservan algo más, por si los datos validados se retrasan
PROB_LLUVIA_SI = 50  # % a partir del cual AEMET «dice» que lloverá
COLUMNAS_PREVISIONES = ["emitida", "fuente", "fecha", "antelacion", "tmax", "tmin", "lluvia"]


def _ruta_previsiones(idema):
    return os.path.join(CACHE_DIR, f"previsiones_{idema}.csv")


def previsiones_del_dia(df_pred, df_modelos, hoy):
    """Lo que dice cada fuente hoy para los próximos días (antelación 1-6):
    máxima, mínima y lluvia (probabilidad en % para AEMET; mm para los
    modelos). Las fuentes que no se hayan podido descargar hoy no se pasan."""
    filas = []
    for df, fuente_fija, col_lluvia in ((df_pred, "AEMET", "prob_precip"), (df_modelos, None, "prec")):
        if df is None or df.empty:
            continue
        for fila in df.itertuples():
            antelacion = (fila.fecha - hoy).days
            if antelacion not in ANTELACIONES:
                continue
            filas.append({
                "emitida": hoy, "fuente": fuente_fija or fila.modelo, "fecha": fila.fecha, "antelacion": antelacion,
                "tmax": fila.tmax, "tmin": fila.tmin, "lluvia": getattr(fila, col_lluvia, None),
            })
    return pd.DataFrame(filas, columns=COLUMNAS_PREVISIONES)


def leer_previsiones(idema):
    ruta = _ruta_previsiones(idema)
    if not os.path.exists(ruta):
        return pd.DataFrame(columns=COLUMNAS_PREVISIONES)
    return pd.read_csv(ruta, parse_dates=["emitida", "fecha"])


def archivar_previsiones(idema, nuevas, hoy):
    """Añade al archivo las previsiones de hoy que no estuvieran ya: se
    guarda la primera de cada día, así el archivo cambia una vez al día y
    no en cada ejecución. Devuelve el archivo completo."""
    archivo = leer_previsiones(idema)
    if not nuevas.empty:
        ya = set(zip(archivo["emitida"], archivo["fuente"], archivo["fecha"], strict=True))
        nuevas = nuevas[[(e, f, d) not in ya for e, f, d in zip(nuevas["emitida"], nuevas["fuente"], nuevas["fecha"], strict=True)]]
        if not nuevas.empty:
            archivo = pd.concat([archivo, nuevas], ignore_index=True) if not archivo.empty else nuevas.copy()
            archivo = archivo[archivo["fecha"] >= hoy - pd.Timedelta(days=DIAS_ARCHIVO)]
            archivo = archivo.sort_values(["emitida", "fuente", "fecha"]).reset_index(drop=True)
            try:
                os.makedirs(CACHE_DIR, exist_ok=True)
                archivo.to_csv(_ruta_previsiones(idema), index=False, date_format="%Y-%m-%d", float_format="%.1f")
            except OSError as exc:
                print(f"Aviso: no se pudo guardar el archivo de previsiones de {idema}: {exc}")
    return archivo


def dias_reales(df_hist_completo, df_provisional):
    """Lo medido cada día por la estación: los datos diarios validados de
    AEMET y, para los días que aún no tienen, los calculados con las
    lecturas horarias."""
    partes = [d[[c for c in ("fecha", "tmax", "tmin", "prec") if c in d.columns]]
              for d in (df_hist_completo, df_provisional) if d is not None and not d.empty]
    if not partes:
        return pd.DataFrame(columns=["fecha", "tmax", "tmin", "prec"])
    reales = pd.concat(partes, ignore_index=True).drop_duplicates("fecha", keep="first")
    return reales.sort_values("fecha").reset_index(drop=True)


def verificar_previsiones(archivo, reales, hoy):
    """Une cada previsión archivada con lo medido ese día: error de máxima y
    mínima (previsto - real) y si acertó si llovería (llovió = ≥ 1 mm)."""
    if archivo.empty or reales.empty:
        return pd.DataFrame()
    df = archivo[archivo["fecha"] < hoy].merge(reales, on="fecha", how="inner", suffixes=("", "_real"))
    if df.empty:
        return df
    df["err_tmax"] = df["tmax"] - df["tmax_real"]
    df["err_tmin"] = df["tmin"] - df["tmin_real"]
    umbral = df["fuente"].map(lambda f: PROB_LLUVIA_SI if f == "AEMET" else LLUVIA_MODELO)
    dice = df["lluvia"] >= umbral
    llovio = df["prec"] >= LLUVIA_MODELO
    valido = df["lluvia"].notna() & df["prec"].notna()
    df["dice_lluvia"] = dice.where(df["lluvia"].notna())
    df["acierto_lluvia"] = (dice == llovio).where(valido)
    return df


def _clase_error(e):
    return 0 if abs(e) < 1.5 else 1 if abs(e) < 2.5 else 2


def _spark_error(errores, color):
    """Mini línea del error medio de la máxima según la antelación (1-6 días)."""
    puntos = [(4 + 82 * (k - 1) / 5, v) for k, v in errores if v is not None]
    if len(puntos) < 2:
        return ""
    tope = max(3.5, max(v for _, v in puntos))
    puntos = [(x, 22 - 18 * v / tope) for x, v in puntos]
    return ('<svg class="spark-acierto" viewBox="0 0 90 24" aria-hidden="true"><polyline points="'
            + " ".join(f"{x:.0f},{y:.0f}" for x, y in puntos)
            + f'" fill="none" stroke="{color}" stroke-width="2"/>'
            + "".join(f'<circle cx="{x:.0f}" cy="{y:.0f}" r="2.5" fill="{color}"/>' for x, y in (puntos[0], puntos[-1]))
            + "</svg>")


def _nombre_fuente(fuente):
    """En el móvil, «Météo-France» se acorta a «Météo»."""
    nombre = 'Météo<span class="solo-escritorio-inline">-France</span>' if fuente == "Météo-France" else html.escape(fuente)
    return f'<span class="fuente-acierto"><i style="background:{COLORES_MODELOS[fuente]}"></i><span>{nombre}</span></span>'


def construir_bloque_acierto(verif, reales, hoy, desde=None):
    """Bloque «¿Cuánto aciertan?»: resumen de los últimos DIAS_ACIERTO días
    (error medio de máxima y mínima, su tendencia, % de aciertos de lluvia y
    cómo crece el error con la antelación), con botones para la previsión
    hecha 1, 3 o 5 días antes; y la última semana día a día (la previsión
    de la víspera). Las fuentes, siempre en el mismo orden."""
    inicio = hoy - pd.Timedelta(days=DIAS_ACIERTO)
    recientes = verif[verif["fecha"] >= inicio] if not verif.empty else verif
    if recientes.empty:
        cuando = f" desde el {desde.day} de {NOMBRES_MES[desde.month]}" if desde is not None else ""
        return ('<p class="aviso">Aún no hay días que comparar: las previsiones se guardan'
                f'{cuando} y cada día se comparan con lo que mide la estación. '
                'Los primeros resultados aparecen cuando termina el primer día previsto, '
                'unos dos días después de empezar.</p>')

    def media(serie):
        serie = serie.dropna()
        return serie.mean() if len(serie) else None

    def signo(v):
        return f"{'+' if v >= 0 else '−'}{_es(abs(v))}"

    def celda_temp(sub, col):
        error = media(sub[col].abs())
        if error is None:
            return "<td>–</td>"
        return f'<td class="valor-acierto">±{_es(error)}°<small>{signo(media(sub[col]))}</small></td>'

    botones, tablas = [], []
    for plazo in PLAZOS_ACIERTO:
        del_plazo = recientes[recientes["antelacion"] == plazo]
        filas = []
        for fuente in FUENTES_PREVISION:
            sub = del_plazo[del_plazo["fuente"] == fuente]
            aciertos = sub["acierto_lluvia"].dropna()
            lluvia = "<td>–</td>"
            if len(aciertos):
                pct = 100 * aciertos.astype(float).mean()
                lluvia = (f'<td><span class="lluvia-acierto"><b>{pct:.0f} %</b><span class="barra-acierto solo-escritorio">'
                          f'<span style="width:{pct:.0f}%"></span></span></span></td>')
            por_antelacion = []
            for k in ANTELACIONES:
                e = media(recientes[(recientes["fuente"] == fuente) & (recientes["antelacion"] == k)]["err_tmax"].abs())
                por_antelacion.append((k, e))
            validos = [e for _, e in por_antelacion if e is not None]
            spark = _spark_error(por_antelacion, COLORES_MODELOS[fuente])
            extremos = f"<small>{_es(validos[0])}° → {_es(validos[-1])}°</small>" if len(validos) >= 2 else ""
            filas.append(f"<tr><th>{_nombre_fuente(fuente)}</th>{celda_temp(sub, 'err_tmax')}{celda_temp(sub, 'err_tmin')}"
                         f'{lluvia}<td class="solo-escritorio">{spark}{extremos}</td></tr>')
        dias = del_plazo["fecha"].nunique()
        texto = "1 día antes" if plazo == 1 else f"{plazo} días"
        activo = plazo == PLAZOS_ACIERTO[0]
        botones.append(f'<button type="button" class="boton-plazo{" activo" if activo else ""}" data-plazo="{plazo}" '
                       f'aria-pressed="{"true" if activo else "false"}">{texto}</button>')
        tablas.append(
            f'<div class="vista-plazo" data-plazo="{plazo}"{"" if activo else " hidden"}><div class="scroll-tabla"><table class="tabla-acierto">'
            '<thead><tr><th></th><th>Máxima</th><th>Mínima</th><th>Lluvia<span class="solo-escritorio-inline"> sí/no</span></th>'
            '<th class="solo-escritorio">Error de la máxima<br>de 1 a 6 días antes</th></tr></thead>'
            f'<tbody>{"".join(filas)}</tbody></table></div><p class="nota-acierto">{dias} día{"s" if dias != 1 else ""} con dato en los '
            f'últimos {DIAS_ACIERTO}. «±0,9°»: lo que falla de media; el número pequeño, si tiende a pasarse (+) o quedarse corta (−).</p></div>'
        )

    # Última semana, día a día (previsión de la víspera).
    semana = [hoy - pd.Timedelta(days=d) for d in range(7, 0, -1)]
    vispera = verif[verif["antelacion"] == 1].set_index(["fuente", "fecha"]) if not verif.empty else pd.DataFrame()
    reales_idx = reales.set_index("fecha")
    cab, fila_real = [], []
    for dia in semana:
        cab.append(f"<th>{'LMXJVSD'[dia.weekday()]} {dia.day}</th>")
        if dia in reales_idx.index:
            r = reales_idx.loc[dia]
            icono = "" if pd.isna(r.get("prec")) else ("🌧️" if r["prec"] >= LLUVIA_MODELO else "☀️")
            temps = "/".join(f"{v:.0f}°" for v in (r["tmax"], r["tmin"]) if pd.notna(v))
            fila_real.append(f'<td><b>{temps}</b><br>{icono}</td>')
        else:
            fila_real.append("<td>–</td>")
    filas = [f'<tr class="fila-real"><th>Real</th>{"".join(fila_real)}</tr>']
    for fuente in FUENTES_PREVISION:
        celdas = []
        for dia in semana:
            if (fuente, dia) not in vispera.index:
                celdas.append("<td></td>")
                continue
            v = vispera.loc[(fuente, dia)]
            cuadros = "".join(
                f'<s class="e{_clase_error(v[col])}"></s>' if pd.notna(v[col]) else "<s></s>" for col in ("err_tmax", "err_tmin"))
            lluvia = ""
            if pd.notna(v["acierto_lluvia"]):
                lluvia = '<b class="ok">✓</b>' if v["acierto_lluvia"] else '<b class="ko">✗</b>'
            previsto = "/".join(f"{x:.0f}°" for x in (v["tmax"], v["tmin"]) if pd.notna(x))
            dijo = "" if pd.isna(v["dice_lluvia"]) else (", con lluvia" if v["dice_lluvia"] else ", sin lluvia")
            celdas.append(f'<td title="Previsto la víspera: {previsto}{dijo}"><span class="dia-acierto">{cuadros}{lluvia}</span></td>')
        filas.append(f"<tr><th>{_nombre_fuente(fuente)}</th>{''.join(celdas)}</tr>")
    tabla_semana = (
        f'<div class="scroll-tabla"><table class="tabla-acierto tabla-semana-acierto"><thead><tr><th></th>{"".join(cab)}</tr></thead>'
        f'<tbody>{"".join(filas)}</tbody></table></div>'
        '<p class="nota-acierto leyenda-acierto">Cuadros: máxima y mínima previstas la víspera — <span><s class="e0"></s>falló ≤ 1°</span>'
        '<span><s class="e1"></s>2°</span><span><s class="e2"></s>≥ 3°</span> · ✓/✗: acertó si llovería. '
        f'Lluvia: AEMET «dice sí» con ≥ {PROB_LLUVIA_SI} % y los modelos con ≥ {LLUVIA_MODELO} mm; llovió = ≥ {LLUVIA_MODELO} mm.</p>'
    )
    return (
        '<div class="bloque-acierto"><p class="intro-acierto">Lo previsto por cada fuente frente a lo que midió la estación. '
        'El «Modelo propio» combina los cuatro modelos aprendiendo de sus errores pasados en esta estación; solo da temperaturas.</p>'
        f'<div class="botones-plazo">Previsión hecha {"".join(botones)}</div>{"".join(tablas)}'
        f'<p class="subtitulo-acierto">Última semana, día a día</p>{tabla_semana}</div>'
    )


def _slug(texto):
    """Convierte un nombre de estación en un identificador simple (sin
    acentos ni espacios) para usarlo en atributos HTML y en JavaScript."""
    texto = texto.lower()
    for original, sin_acento in {"á": "a", "é": "e", "í": "i", "ó": "o", "ú": "u", "ñ": "n", "ü": "u"}.items():
        texto = texto.replace(original, sin_acento)
    texto = re.sub(r"[^a-z0-9]+", "-", texto).strip("-")
    return texto or "estacion"


def punto_de_rocio(t, hr):
    """Punto de rocío (°C) con la fórmula de Magnus, a partir de la
    temperatura (°C) y la humedad relativa (%)."""
    if t is None or hr is None or hr <= 0:
        return None
    a, b = 17.62, 243.12
    g = math.log(hr / 100) + a * t / (b + t)
    return b * g / (a - g)


def sensacion_termica(t, hr, viento_kmh):
    """Temperatura aparente (°C): índice de calor (fórmula de Rothfusz, NOAA)
    con calor y humedad, sensación por viento (fórmula de Environment
    Canada/NOAA) con frío y viento, y la propia temperatura en otro caso."""
    if t is None:
        return None
    if hr is not None and t >= 27 and hr >= 40:
        f = t * 9 / 5 + 32
        hi = (-42.379 + 2.04901523 * f + 10.14333127 * hr - 0.22475541 * f * hr
              - 0.00683783 * f * f - 0.05481717 * hr * hr + 0.00122874 * f * f * hr
              + 0.00085282 * f * hr * hr - 0.00000199 * f * f * hr * hr)
        return (hi - 32) * 5 / 9
    if viento_kmh is not None and t <= 10 and viento_kmh > 4.8:
        v = viento_kmh ** 0.16
        return 13.12 + 0.6215 * t - 11.37 * v + 0.3965 * t * v
    return t


#: Sensación de humedad según el punto de rocío (°C): (límite superior, texto).
CONFORT_ROCIO = [(10, "aire seco"), (16, "agradable"), (18, "algo húmedo"), (21, "bochornoso"), (24, "muy bochornoso"), (None, "opresivo")]


def confort_rocio(td):
    for limite, texto in CONFORT_ROCIO:
        if limite is None or td < limite:
            return texto


SECTORES_VIENTO = ["N", "NE", "E", "SE", "S", "SO", "O", "NO"]


#: Nombre propio de cada viento en Valencia, por el sector del que sopla:
#: (valenciano, castellano, cómo es). Ver nombre_viento() para el Garbí
#: (la brisa marina, que no depende solo de la dirección) y el Ponent cálido.
VIENTOS_VALENCIA = {
    "N": ("Tramuntana", "tramontana", "viento del norte, frío y seco"),
    "NE": ("Gregal", "gregal", "viento del nordeste, húmedo y fresco; con borrascas trae temporales y lluvia"),
    "E": ("Llevant", "levante", "viento del este, del mar y húmedo; el temporal de levante trae las lluvias fuertes de otoño"),
    "SE": ("Xaloc", "siroco o jaloque", "viento del sureste, cálido y húmedo, a veces con calima"),
    "S": ("Migjorn", "mediodía", "viento del sur, templado o cálido"),
    "SO": ("Llebeig", "lebeche", "viento del suroeste, cálido"),
    "O": ("Ponent", "poniente", "viento de tierra del oeste, seco: cálido en verano y frío en invierno"),
    "NO": ("Mestral", "mistral", "viento del noroeste, seco, frío y racheado"),
}
#: Garbí: la brisa marina de las tardes de primavera y verano (no el viento
#: del suroeste, como en Cataluña): flojo, del E o SE, de abril a octubre,
#: entre las 11 y las 20 h.
GARBI = {"sectores": ("E", "SE"), "meses": range(4, 11), "horas": range(11, 21), "max_kmh": 25}
PONENT_CALIDO = {"meses": range(5, 10), "min_temp": 30}  # el Ponent que trae los golpes de calor
CALMA_KMH = 1  # por debajo, como AEMET, viento en calma


def nombre_viento(sector, velocidad=None, momento=None, temperatura=None):
    """Nombre propio del viento en Valencia: dict con «nombre» (valenciano),
    «castellano», «descripcion» y «nota» (p. ej. «calor seco de tierra»), o
    None si no se sabe. `sector` es el de AEMET (N, NE... O, NO; «C» es
    calma); `velocidad` en km/h; `momento`, la hora local (para el Garbí);
    `temperatura` en °C (para el Ponent cálido)."""
    if sector == "C" or (velocidad is not None and not pd.isna(velocidad) and velocidad < CALMA_KMH):
        return {"nombre": "Calma", "castellano": "calma", "descripcion": "viento en calma", "nota": ""}
    if sector not in VIENTOS_VALENCIA:
        return None
    if (momento is not None and sector in GARBI["sectores"] and momento.month in GARBI["meses"]
            and momento.hour in GARBI["horas"] and velocidad is not None and not pd.isna(velocidad)
            and velocidad < GARBI["max_kmh"]):
        return {"nombre": "Garbí", "castellano": "brisa marina",
                "descripcion": "brisa del mar, flojita, de las tardes de primavera y verano", "nota": "brisa marina"}
    nombre, castellano, descripcion = VIENTOS_VALENCIA[sector]
    nota = ""
    if (sector == "O" and momento is not None and momento.month in PONENT_CALIDO["meses"]
            and temperatura is not None and not pd.isna(temperatura) and temperatura >= PONENT_CALIDO["min_temp"]):
        nota = "calor seco de tierra"
    return {"nombre": nombre, "castellano": castellano, "descripcion": descripcion, "nota": nota}


def html_nombre_viento(sector, velocidad=None, momento=None, temperatura=None, con_nota=True):
    """El nombre en valenciano, con el castellano y la descripción al pasar el ratón."""
    viento = nombre_viento(sector, velocidad, momento, temperatura)
    if not viento:
        return ""
    titulo = f"{viento['castellano'].capitalize()}: {viento['descripcion']}"
    nota = f" ({viento['nota']})" if con_nota and viento["nota"] else ""
    return f'<span class="nombre-viento" title="{html.escape(titulo)}">{viento["nombre"]}</span>{html.escape(nota)}'


def texto_nombre_viento(sector, velocidad=None, momento=None, temperatura=None):
    """«Llevant (levante)», para textos sin HTML (gráficos, correo)."""
    viento = nombre_viento(sector, velocidad, momento, temperatura)
    if not viento:
        return ""
    return viento["nombre"] if viento["nombre"] == "Calma" else f"{viento['nombre']} ({viento['castellano']})"


def _sector_viento(grados):
    """Sector de 8 rumbos (N, NE, E...) para una dirección en grados, o None."""
    try:
        grados = float(grados)
    except (TypeError, ValueError):
        return None
    if not 0 <= grados <= 360:
        return None
    return SECTORES_VIENTO[int(((grados % 360) + 22.5) // 45) % 8]


HORAS_OBSERVACION_ANTIGUA = 3


def construir_tarjetas_kpi(lectura, mar=None, observaciones=None, boya=None, nombre_boya="la boya"):
    """Tarjetas destacadas con las condiciones observadas más recientes:
    temperatura, viento, humedad y precipitación de la última hora, y la
    temperatura del mar y el oleaje. La temperatura del mar sale de la boya
    (`boya`, ver resumen_boya) y, si no la hay, del modelo (`mar`, ver
    obtener_temperatura_mar)."""
    if not lectura and not mar and not boya:
        return ""
    lectura = lectura or {}

    # AEMET da la hora de la observación en UTC; se muestra en hora local.
    hora, aviso_antiguedad = None, ""
    if lectura.get("fint"):
        try:
            momento = _fint_utc(lectura["fint"]).to_pydatetime().replace(tzinfo=timezone.utc)
            hora = _hora_local(momento, "%d/%m a las %H:%M")
            horas = (datetime.now(timezone.utc) - momento).total_seconds() / 3600
            if horas > HORAS_OBSERVACION_ANTIGUA:
                aviso_antiguedad = (
                    f'<p class="aviso aviso-antiguo">⚠ La última observación de la estación es de hace '
                    f"{horas:.0f} horas: los valores de «ahora» pueden no reflejar el tiempo actual.</p>"
                )
        except (ValueError, AttributeError):  # AttributeError: _fint_utc devolvió None
            hora = lectura["fint"]

    def fmt(valor, unidad, decimales=1):
        return f"{_es(valor, decimales)} {unidad}" if valor is not None else "sin datos"

    vv = lectura.get("vv")
    viento_kmh = vv * 3.6 if vv is not None else None

    # Dirección (de dónde sopla) y racha máxima de la última hora.
    detalles_viento = []
    sector = _sector_viento(lectura.get("dv"))
    momento_lectura = None
    if _fint_utc(lectura.get("fint")) is not None:
        momento_lectura = _fint_utc(lectura.get("fint")).tz_localize("UTC").tz_convert(ZONA_HORARIA)
    if viento_kmh is not None and viento_kmh < CALMA_KMH:
        detalles_viento.append(html_nombre_viento("C"))
    elif sector and viento_kmh:
        detalles_viento.append(f"del {sector} · {html_nombre_viento(sector, viento_kmh, momento_lectura, lectura.get('ta'))}")
    vmax = lectura.get("vmax")
    if vmax is not None:
        detalles_viento.append(f"racha {vmax * 3.6:.0f} km/h")

    # Sensación térmica (solo si se aparta de la temperatura) y punto de
    # rocío, que dice mejor que la humedad relativa si hay bochorno.
    ta, hr = lectura.get("ta"), lectura.get("hr")
    detalle_temperatura = ""
    sensacion = sensacion_termica(ta, hr, viento_kmh)
    if sensacion is not None and abs(sensacion - ta) >= 1:
        detalle_temperatura = f"sensación {sensacion:.0f} °C"
    minigrafico, cambio_24h = construir_minigrafico(observaciones)
    if cambio_24h:
        detalle_temperatura = " · ".join(t for t in (detalle_temperatura, cambio_24h) if t)
    rocio = lectura.get("tpr")
    if rocio is None:
        rocio = punto_de_rocio(ta, hr)
    detalle_humedad = f"rocío {rocio:.0f} °C · {confort_rocio(rocio)}" if rocio is not None else ""

    # Lluvia: el dato principal es el acumulado de hoy (desde las 00 h, hora
    # local), con la última hora y el total de ayer debajo. Sale de las
    # lecturas horarias; si faltan horas, un asterisco avisa de que el total
    # podría ser mayor. Sin lecturas, se muestra solo la de la última hora.
    def aviso_faltan(horas, esperadas):
        if horas >= esperadas - 1:
            return ""
        return f' <span title="Faltan lecturas de {esperadas - horas} h: el total puede ser mayor">*</span>'

    tarjeta_lluvia = ("Lluvia (última hora)", MATERIAL["azul_claro"], fmt(lectura.get("prec"), "mm"), "")
    acumulados = lluvia_por_dia(observaciones)
    if acumulados:
        local = datetime.now(ZONA_HORARIA)
        horas_hoy = local.hour  # horas completas desde medianoche
        mm_hoy, n_hoy = acumulados["hoy"]
        mm_ayer, n_ayer = acumulados["ayer"]
        detalles_lluvia = [f"última hora {fmt(lectura.get('prec'), 'mm')}"]
        if n_ayer:
            detalles_lluvia.append(f"ayer {_es(mm_ayer)} mm{aviso_faltan(n_ayer, 24)}")
        tarjeta_lluvia = ("Lluvia hoy", MATERIAL["azul_claro"], f"{_es(mm_hoy)} mm{aviso_faltan(n_hoy, horas_hoy)}",
                          " · ".join(detalles_lluvia))
    kpis_aire = [
        ("Temperatura", MATERIAL["rojo"], fmt(lectura.get("ta"), "°C"), detalle_temperatura + minigrafico),
        ("Viento", MATERIAL["indigo"], fmt(viento_kmh, "km/h"), " · ".join(detalles_viento)),
        ("Humedad", MATERIAL["teal"], fmt(lectura.get("hr"), "%", 0), detalle_humedad),
        tarjeta_lluvia,
    ]
    kpis = []  # las del mar
    fuente_mar = None
    boya = boya or {}
    if "WaterTemp" in boya:
        fuente_mar = "boya"
        detalle_mar = ""
        if "WaterTemp_24h" in boya:
            cambio = boya["WaterTemp"] - boya["WaterTemp_24h"]
            detalle_mar = f"{'+' if cambio >= 0 else ''}{_es(cambio)} °C que hace 24 h"
        kpis.append(("Temperatura del agua", MATERIAL["azul"], fmt(boya["WaterTemp"], "°C"), detalle_mar))
    elif mar:
        fuente_mar = "modelo"
        detalle_mar = ""
        if mar.get("hace_semana") is not None:
            detalle_mar = f"hace una semana {_es(mar['hace_semana'])} °C"
        kpis.append(("Temperatura del agua", MATERIAL["azul"], fmt(mar["ahora"], "°C"), detalle_mar))
    if "Hm0" in boya:
        detalles_ola = []
        if "Tp" in boya:
            detalles_ola.append(f"periodo {boya['Tp']:.0f} s")
        sector = _sector_viento(boya.get("MeanDir"))
        if sector:
            detalles_ola.append(f"del {sector}")
        kpis.append(("Oleaje (altura significativa)", MATERIAL["teal"], fmt(boya["Hm0"], "m"), " · ".join(detalles_ola)))

    def grupo(nombre, clase, lista):
        """Tarjetas agrupadas (aire o mar), con su rótulo encima."""
        if not lista:
            return ""
        tarjetas = "".join(
            f'<div class="tarjeta-kpi" style="border-top-color:{color};">'
            f"<h3>{etiqueta}</h3>"
            f'<p class="valor-kpi">{valor}</p>'
            + (f'<p class="detalle-kpi">{detalle}</p>' if detalle else "")
            + "</div>"
            for etiqueta, color, valor, detalle in lista
        )
        return (f'<div class="grupo-kpi {clase}"><p class="rotulo-grupo">{nombre}</p>'
                f'<div class="tarjetas-kpi">{tarjetas}</div></div>')
    nota_hora = f"Última observación: {hora} (hora local)." if hora else ""
    if boya:
        hora_boya = max(v for k, v in boya.items() if k.endswith("_hora"))
        momento = hora_boya.to_pydatetime().replace(tzinfo=timezone.utc)
        nota_hora += (
            f" Mar: {html.escape(nombre_boya)} (Puertos del Estado), mar abierto frente a la costa, "
            f"lectura de las {_hora_local(momento, '%H:%M')}."
        )
        if fuente_mar == "modelo":
            nota_hora += " La boya no da ahora temperatura del agua: se muestra la del modelo de Copernicus (Open-Meteo)."
    elif fuente_mar == "modelo":
        nota_hora += " Mar: análisis del modelo de Copernicus (vía Open-Meteo) frente a la costa, no una medición."
    nota_hora = f'<p class="aviso">{nota_hora.strip()}</p>' if nota_hora else ""
    grupos = grupo("Aire", "grupo-aire", kpis_aire) + grupo("Mar", "grupo-mar", kpis)
    return f'{aviso_antiguedad}<div class="grupos-kpi">{grupos}</div>{nota_hora}'


#: (etiqueta, color, columna para el valor máximo, columna para el valor
#: mínimo, unidad). Cuando max y min vienen de la misma columna (p. ej.
#: precipitación) se repite la columna en ambos huecos.
VARIABLES_EXTREMOS_HISTORICO = [
    ("Temperatura", MATERIAL["rojo"], "tmax", "tmin", "°C"),
    ("Viento", MATERIAL["indigo"], "racha", "velmedia", "km/h"),
    ("Humedad", MATERIAL["teal"], "hrmax", "hrmin", "%"),
    ("Precipitación", MATERIAL["azul_claro"], "prec", "prec", "mm"),
]

def _extremo(df, col, modo):
    if col not in df.columns or df[col].dropna().empty:
        return None
    idx = df[col].idxmax() if modo == "max" else df[col].idxmin()
    valor = df.loc[idx, col]
    fecha = df.loc[idx, "fecha"].strftime("%d/%m/%Y")
    return valor, fecha

NOMBRES_MES = [
    "", "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
]


def _mes_completo_mas_reciente(df_hist):
    """Devuelve (año, mes, datos_de_ese_mes) del mes calendario más reciente
    que el histórico cubre ENTERO (todos sus días), o None si no hay ninguno.

    No basta con tomar el mes anterior al actual: AEMET publica los datos
    diarios con unos días de retraso, así que a principios de mes el mes
    anterior aún está incompleto y, por ejemplo, su precipitación total
    saldría por debajo de la real. En ese caso se usa el mes previo."""
    if df_hist.empty:
        return None
    fechas = set(df_hist["fecha"].dt.normalize())
    primera = min(fechas)
    cursor = _ahora_utc().date().replace(day=1) - timedelta(days=1)
    while pd.Timestamp(cursor.replace(day=1)) >= primera.replace(day=1):
        anio, mes = cursor.year, cursor.month
        dias_mes = calendar.monthrange(anio, mes)[1]
        dias = pd.date_range(f"{anio}-{mes:02d}-01", periods=dias_mes, freq="D")
        if all(d in fechas for d in dias):
            df_mes = df_hist[(df_hist["fecha"].dt.year == anio) & (df_hist["fecha"].dt.month == mes)]
            return anio, mes, df_mes
        print(f"Diagnóstico anomalía: {NOMBRES_MES[mes]} de {anio} está incompleto en el histórico, se prueba el mes anterior.")
        cursor = cursor.replace(day=1) - timedelta(days=1)
    return None


# Clasificación de un valor mensual frente a la serie de referencia, con
# los mismos términos que AEMET en sus avances climatológicos: los quintiles
# (q1..q4) reparten los años de referencia en cinco grupos del 20 %, y
# "extremadamente" es un valor fuera de todo lo registrado en ese periodo.
CLASES_TEMPERATURA = [
    ("Extremadamente frío", "#0D47A1"), ("Muy frío", "#1565C0"), ("Frío", "#1976D2"),
    ("Normal", "#546E7A"),
    ("Cálido", "#C43E00"), ("Muy cálido", "#B71C1C"), ("Extremadamente cálido", "#7F0000"),
]
CLASES_PRECIPITACION = [
    ("Extremadamente seco", "#3E2723"), ("Muy seco", "#5D4037"), ("Seco", "#795548"),
    ("Normal", "#546E7A"),
    ("Húmedo", "#0277BD"), ("Muy húmedo", "#01579B"), ("Extremadamente húmedo", "#002F6C"),
]
CLASES_GENERICAS = [
    ("Extremadamente bajo", "#263238"), ("Muy bajo", "#37474F"), ("Bajo", "#455A64"),
    ("Normal", "#546E7A"),
    ("Alto", "#3949AB"), ("Muy alto", "#283593"), ("Extremadamente alto", "#1A237E"),
]


def clasificar(valor, normal, prefijo, clases):
    """Sitúa `valor` entre el mínimo, los quintiles y el máximo de la serie
    de referencia (campos <prefijo>_min, _q1.._q4, _max de los normales).
    Devuelve (texto, color) o None si faltan umbrales."""
    umbrales = [_num(normal.get(f"{prefijo}_{s}")) for s in ("min", "q1", "q2", "q3", "q4", "max")]
    if valor is None or pd.isna(valor) or any(u is None for u in umbrales):
        return None
    minimo, q1, q2, q3, q4, maximo = umbrales
    if valor < minimo:
        return clases[0]
    if valor < q1:
        return clases[1]
    if valor < q2:
        return clases[2]
    if valor <= q3:
        return clases[3]
    if valor <= q4:
        return clases[4]
    if valor <= maximo:
        return clases[5]
    return clases[6]


def _texto_periodo(periodo):
    return f"periodo {periodo}" if periodo else "periodo de referencia de AEMET"


def construir_tarjetas_anomalia(mes_completo, normales_registros, periodo=None):
    """Compara el último mes calendario completo disponible en el histórico
    (`mes_completo`, resultado de _mes_completo_mas_reciente) frente a los
    valores climatológicos normales de ese mismo mes, y lo clasifica
    (frío/normal/cálido, seco/normal/húmedo...) según los quintiles de la
    serie de referencia."""
    if not mes_completo or not normales_registros:
        print(f"Diagnóstico anomalía: mes completo={bool(mes_completo)}, normales vacíos={not normales_registros}")
        return ""
    anio, mes, df_mes = mes_completo

    meses_disponibles = normales_por_mes(normales_registros)
    normal = meses_disponibles.get(mes)
    if not normal:
        print(
            f"Diagnóstico anomalía: se buscaba el mes {mes} ({NOMBRES_MES[mes]}) pero no está entre los "
            f"meses reconocidos en los normales: {sorted(meses_disponibles.keys())}."
        )
        return ""

    filas = []

    def comparar(etiqueta, color, valor_real, prefijo, estadistico, unidad, clases, decimales=1, porcentaje=False):
        """`estadistico` es 'md' (media) o 'mn' (mediana) de los normales."""
        valor_normal = _num(normal.get(f"{prefijo}_{estadistico}"))
        if valor_real is None or valor_normal is None or pd.isna(valor_real):
            return
        diferencia = valor_real - valor_normal
        signo = "+" if diferencia >= 0 else ""
        referencia = "mediana" if estadistico == "mn" else "normal"
        texto_diferencia = f"{signo}{_es(diferencia, decimales)} {unidad} vs. {referencia}"
        if porcentaje and valor_normal > 0:
            texto_diferencia += f" ({100 * valor_real / valor_normal:.0f} % de la {referencia})"
        # Años con dato en la serie de referencia: no todas las variables
        # tienen los 30 (p. ej. la humedad suele tener menos).
        anios = _num(normal.get(f"{prefijo}_n"))
        filas.append((
            etiqueta, color,
            f"{_es(valor_real, decimales)} {unidad}",
            texto_diferencia,
            clasificar(valor_real, normal, prefijo, clases),
            f"{anios:.0f} años de referencia" if anios else "",
        ))

    if "tmed" in df_mes.columns:
        comparar("Temperatura media", MATERIAL["rojo"], df_mes["tmed"].mean(), "tm_mes", "md", "°C", CLASES_TEMPERATURA)
    if "prec" in df_mes.columns:
        if df_mes["prec"].notna().all():
            # La lluvia mensual es muy asimétrica (unos pocos meses
            # torrenciales inflan la media), así que se compara con la mediana.
            comparar("Precipitación total", MATERIAL["azul_claro"], df_mes["prec"].sum(), "p_mes", "mn", "mm",
                     CLASES_PRECIPITACION, 0, porcentaje=True)
        else:
            print(f"Diagnóstico anomalía: faltan {df_mes['prec'].isna().sum()} día(s) de precipitación en {NOMBRES_MES[mes]}; no se compara el total.")
    if "hrmedia" in df_mes.columns:
        comparar("Humedad media", MATERIAL["teal"], df_mes["hrmedia"].mean(), "hr", "md", "%", CLASES_GENERICAS, 0)
    if "velmedia" in df_mes.columns:
        # w_med_md (el normal) ya viene en km/h de AEMET; velmedia ya se convirtió
        # de m/s a km/h en historico_a_dataframe, así que las unidades coinciden.
        comparar("Viento medio", MATERIAL["indigo"], df_mes["velmedia"].mean(), "w_med", "md", "km/h", CLASES_GENERICAS)
    if "sol" in df_mes.columns and df_mes["sol"].notna().all():
        # Solo con el mes entero: muchas estaciones no miden el sol todos los días.
        comparar("Horas de sol (media diaria)", MATERIAL["ambar"], df_mes["sol"].mean(), "inso", "md", "h", CLASES_GENERICAS)

    if not filas:
        return ""

    def etiqueta_clase(clase):
        if not clase:
            return ""
        texto, color = clase
        return f'<p><span class="clase" style="background:{color};">{texto}</span></p>'

    tarjetas = "".join(
        f'<div class="tarjeta" style="border-top-color:{color};">'
        f"<h3>{etiqueta}</h3>"
        f"<p>{valor}</p>"
        f"<p class='fecha'>{diferencia}</p>"
        f"{etiqueta_clase(clase)}"
        + (f"<p class='fecha'>{anios}</p>" if anios else "")
        + "</div>"
        for etiqueta, color, valor, diferencia, clase, anios in filas
    )
    titulo = f'<h3 class="subtitulo">{NOMBRES_MES[mes].capitalize()} de {anio} frente a lo normal</h3>'
    explicacion = (
        '<p class="aviso">Último mes completo comparado con los valores normales de AEMET para '
        f'esta estación ({_texto_periodo(periodo)}). La etiqueta sitúa el mes entre los años '
        'de referencia: «Normal» es el 20 % central; «Cálido/Frío» (o «Húmedo/Seco», «Alto/Bajo»), '
        'el 20 % siguiente por cada lado; «Muy…», el 20 % más extremo; y «Extremadamente…», fuera '
        'de todo lo registrado en el periodo.</p>'
    )
    return f'{titulo}{explicacion}<div class="tarjetas">{tarjetas}</div>'


#: (etiqueta, color, columna, condición, campo de días normales o None,
#: mostrar siempre). Los campos normales de AEMET: nt_30 = días con máxima
#: ≥ 30 °C, nt_00 = días con mínima ≤ 0 °C, np_010/np_100/np_300 = días con
#: precipitación ≥ 1/10/30 mm, nw_55 = días con racha ≥ 55 km/h. Las noches
#: tropicales y tórridas no tienen valor normal en AEMET.
DIAS_SENALADOS = [
    ("Días de calor (máx. ≥ 30 °C)", MATERIAL["rojo"], "tmax", lambda s: s >= 30, "nt_30", True),
    ("Días muy calurosos (máx. ≥ 35 °C)", MATERIAL["rojo"], "tmax", lambda s: s >= 35, None, False),
    ("Noches tropicales (mín. ≥ 20 °C)", MATERIAL["morado"], "tmin", lambda s: s >= 20, None, True),
    ("Noches tórridas (mín. ≥ 25 °C)", MATERIAL["morado"], "tmin", lambda s: s >= 25, None, False),
    ("Días de helada (mín. ≤ 0 °C)", MATERIAL["azul"], "tmin", lambda s: s <= 0, "nt_00", False),
    ("Días de lluvia (≥ 1 mm)", MATERIAL["azul_claro"], "prec", lambda s: s >= 1, "np_010", True),
    ("Días de lluvia fuerte (≥ 10 mm)", MATERIAL["azul_claro"], "prec", lambda s: s >= 10, "np_100", False),
    ("Días de lluvia muy fuerte (≥ 30 mm)", MATERIAL["azul_claro"], "prec", lambda s: s >= 30, "np_300", False),
    ("Días de rachas fuertes (≥ 55 km/h)", MATERIAL["indigo"], "racha", lambda s: s >= 55, "nw_55", False),
]


def construir_dias_senalados(mes_completo, normales_registros):
    """Recuento de días señalados (calor, noches tropicales, lluvia...) del
    último mes completo, junto al número medio de esos días en un mes igual
    del periodo normal. Los umbrales poco habituales solo se muestran si ese
    mes hubo alguno o si lo normal es tenerlos."""
    if not mes_completo:
        return ""
    anio, mes, df_mes = mes_completo
    normal = normales_por_mes(normales_registros).get(mes, {})

    tarjetas = []
    for etiqueta, color, col, condicion, campo_normal, siempre in DIAS_SENALADOS:
        if col not in df_mes.columns or df_mes[col].isna().all():
            continue
        dias = int(condicion(df_mes[col].dropna()).sum())
        valor_normal = _num(normal.get(f"{campo_normal}_md")) if campo_normal else None
        if not siempre and dias == 0 and not (valor_normal and valor_normal >= 0.1):
            continue
        faltan = int(df_mes[col].isna().sum())
        detalle = f"normal: {_es(valor_normal)}" if valor_normal is not None else "sin valor normal en AEMET"
        if faltan:
            detalle += f" · {faltan} día(s) sin dato"
        tarjetas.append(
            f'<div class="tarjeta tarjeta-dias" style="border-top-color:{color};">'
            f"<h3>{etiqueta}</h3>"
            f'<p class="valor-dias">{dias}</p>'
            f"<p class='fecha'>{detalle}</p>"
            f"</div>"
        )
    if not tarjetas:
        return ""
    return (
        f'<h3 class="subtitulo">Días señalados en {NOMBRES_MES[mes]} de {anio}</h3>'
        f'<div class="tarjetas">{"".join(tarjetas)}</div>'
    )


def precipitacion_normal_acumulada(fechas, normales_registros, inicio):
    """Precipitación normal acumulada desde `inicio` hasta cada fecha: suma
    de las medias mensuales (p_mes_md) de los meses ya completos más la
    parte proporcional del mes en curso. Se usan medias, no medianas,
    porque las medias sí se pueden sumar."""
    por_mes = normales_por_mes(normales_registros)
    medias = {m: _num(r.get("p_mes_md")) for m, r in por_mes.items()}
    if len(medias) < 12 or any(v is None for v in medias.values()):
        return None
    resultado = []
    for f in fechas:
        total, cursor = 0.0, date(inicio.year, inicio.month, 1)
        while (cursor.year, cursor.month) < (f.year, f.month):
            total += medias[cursor.month]
            cursor = date(cursor.year + cursor.month // 12, cursor.month % 12 + 1, 1)
        total += medias[f.month] * f.day / calendar.monthrange(f.year, f.month)[1]
        resultado.append(total)
    return resultado


def construir_anio_hidrologico(df_completo, normales_registros):
    """Precipitación acumulada desde el 1 de octubre (inicio del año
    hidrológico) comparada con la acumulada normal a la misma fecha: el
    indicador habitual de sequía en España. Devuelve una lista de fragmentos
    HTML (resumen + gráfico) o una lista vacía."""
    if df_completo.empty or "prec" not in df_completo.columns:
        return []
    ultima = df_completo["fecha"].max().date()
    inicio = inicio_anio_hidrologico(ultima)
    dias = pd.date_range(inicio, ultima, freq="D")
    prec = df_completo.set_index(df_completo["fecha"].dt.normalize())["prec"]
    prec = prec[~prec.index.duplicated()].reindex(dias)
    faltan = int(prec.isna().sum())
    acumulado = prec.fillna(0).cumsum()
    normal = precipitacion_normal_acumulada([d.date() for d in dias], normales_registros, inicio)

    nombre_anio = f"{inicio.year}-{str(inicio.year + 1)[2:]}"
    total = acumulado.iloc[-1]
    resumen = f"<p><strong>{total:.0f} mm</strong> desde el 1 de octubre de {inicio.year} (hasta el {ultima:%d/%m/%Y})"
    if normal:
        normal_hoy = normal[-1]
        if normal_hoy > 0:
            resumen += f": un <strong>{100 * total / normal_hoy:.0f} %</strong> de lo normal a esta fecha ({normal_hoy:.0f} mm)"
        normal_anual = precipitacion_normal_acumulada([date(inicio.year + 1, 9, 30)], normales_registros, inicio)[0]
        resumen += f". Lo normal en un año hidrológico completo son {normal_anual:.0f} mm."
    else:
        resumen += "."
    resumen += "</p>"
    if faltan:
        resumen += f'<p class="aviso">Faltan {faltan} día(s) sin dato de precipitación: el acumulado real puede ser algo mayor.</p>'

    fig = go.Figure()
    if normal:
        fig.add_trace(go.Scatter(
            x=dias, y=normal, name="Normal acumulada",
            line=dict(color=MATERIAL["gris"], width=2, dash="dash"),
            hovertemplate="%{y:.0f} mm",
        ))
    fig.add_trace(go.Scatter(
        x=dias, y=acumulado, name=f"Acumulada {nombre_anio}",
        line=dict(color=MATERIAL["azul"], width=2, shape="hv"),
        hovertemplate="%{y:.0f} mm",
    ))
    series = [acumulado] + ([pd.Series(normal)] if normal else [])
    fig.update_yaxes(range=_rango_eje(series, 0, 100, 20), title="mm")
    fig.update_layout(
        title="Precipitación acumulada del año hidrológico", hovermode="x unified",
        xaxis=dict(tickformat="%b %Y", hoverformat="%-d %b %Y"),
        legend=dict(orientation="h", y=-0.25), template="plotly_white", height=360,
        margin=dict(t=50, b=40, l=50, r=20),
    )
    return [
        resumen,
        _html_grafico(fig),
    ]


SEMANAS_CALENDARIO = 53  # histórico que se descarga para el calendario (cubre MESES_CALENDARIO)
MESES_CALENDARIO = 12

#: Clases del calendario de temperatura según el percentil del día en su
#: época (1991-2020, ±7 días): (percentil hasta el que llega, etiqueta).
CLASES_PERCENTIL = [
    (10, "muy frío"), (25, "frío"), (40, "algo frío"), (60, "normal"),
    (75, "algo cálido"), (90, "cálido"), (None, "muy cálido"),
]
PERCENTIL_MUY_FRIO, PERCENTIL_MUY_CALIDO = 10, 90
#: Umbrales que se pueden resaltar en el calendario, con su recuento frente
#: a lo normal: (variable, umbral en °C, texto del botón).
UMBRALES_CALENDARIO = [
    ("tmax", 35, "Días ≥ 35 °C"), ("tmax", 40, "Días ≥ 40 °C"),
    ("tmin", 20, "Noches tropicales (≥ 20 °C)"), ("tmin", 25, "Noches tórridas (≥ 25 °C)"),
]
#: Récord mensual de la estación que se marca con ★: (variable, por abajo).
RECORDS_CALENDARIO = {"tmax": False, "tmin": True, "prec": False}
#: Clases del calendario de lluvia: (mm hasta los que llega, etiqueta).
#: Lluvia de un día frente a lo normal: percentil entre los días de lluvia
#: (≥ 1 mm) de su época en 1991-2020.
CLASES_LLUVIA_NORMAL = [(25, "poca para la época"), (75, "normal para la época"), (90, "abundante"), (None, "muy abundante")]
CLASES_LLUVIA_DIA = [(0.05, "sin lluvia"), (1, "< 1 mm"), (5, "1–5 mm"), (15, "5–15 mm"), (30, "15–30 mm"), (None, "≥ 30 mm")]
VISTAS_CALENDARIO = [("tmax", "Máxima", "máx."), ("tmin", "Mínima", "mín."), ("prec", "Lluvia", "lluvia")]


def _clase(valor, clases):
    for i, (limite, _) in enumerate(clases):
        if limite is None or valor < limite:
            return i
    return len(clases) - 1


def datos_calendario(df_completo, df_provisional, fin=None):
    """Días del calendario (los MESES_CALENDARIO últimos meses naturales,
    hasta el último día con dato): fecha, tmax, tmin, prec y si el dato es
    provisional (calculado con las observaciones horarias)."""
    partes = []
    for df, provisional in ((df_completo, False), (df_provisional, True)):
        if df is not None and not df.empty:
            cols = [c for c in ("fecha", *climatologia.VARIABLES) if c in df.columns]
            partes.append(df[cols].assign(provisional=provisional))
    if not partes:
        return pd.DataFrame()
    datos = pd.concat(partes).sort_values(["fecha", "provisional"])
    datos["fecha"] = pd.to_datetime(datos["fecha"]).dt.normalize()
    datos = datos.drop_duplicates("fecha", keep="first").set_index("fecha")
    fin = pd.Timestamp(fin) if fin is not None else datos.index.max()
    inicio = (fin.to_period("M") - (MESES_CALENDARIO - 1)).to_timestamp()
    dias = pd.date_range(inicio, fin, freq="D")
    return datos.reindex(dias).rename_axis("fecha").reset_index()


def _record_del_dia(extremos, var, fecha, valor):
    """Texto si `valor` bate o iguala el récord mensual de la estación
    (récords de AEMET de toda su serie), o None."""
    if var not in RECORDS_CALENDARIO or var not in (extremos or {}) or valor is None or pd.isna(valor):
        return None
    record = extremos[var][fecha.month - 1]
    if record.get("valor") is None:
        return None
    por_abajo = RECORDS_CALENDARIO[var]
    if (valor > record["valor"]) if por_abajo else (valor < record["valor"]):
        return None
    nombre = {"tmax": "máxima", "tmin": "mínima", "prec": "lluvia en un día"}[var]
    fecha_record = _fecha_record(record, fecha.month)
    if fecha_record == f"{fecha.day}/{fecha.month:02d}/{fecha.year}":
        return f"★ récord de {nombre} de {NOMBRES_MES[fecha.month]} en la estación"
    verbo = "iguala" if valor == record["valor"] else "bate"
    return (f"★ {verbo} el récord de {nombre} de {NOMBRES_MES[fecha.month]} en la estación "
            f"({_es(record['valor'])} {record['unidad']}{', ' + fecha_record if fecha_record else ''})")


def construir_calendario(datos, clima, extremos=None, normales_umbral=None):
    """Heatmap del último año: una fila por mes y una columna por día del
    mes, con un resumen del mes a la derecha. Tres vistas (máxima, mínima,
    lluvia) que se eligen con botones, y una casilla que cambia entre el día
    frente a lo normal para su fecha (por defecto) y el valor en sí:
    - máxima y mínima: percentil del día en su época de 1991-2020 / la
      temperatura con la escala de las tarjetas;
    - lluvia: si fue poca o mucha para lo que suele caer cuando llueve en
      esas fechas / la cantidad.
    Una ★ marca los días que batieron o igualaron el récord mensual de la
    estación (`extremos`), y unos botones resaltan los días que pasan de
    ciertos umbrales (UMBRALES_CALENDARIO), con su recuento frente a la media
    anual de 1991-2020 (`normales_umbral`: {(variable, umbral): días al año})."""
    if datos.empty:
        return ""
    if not clima:
        return ('<p class="aviso">El calendario frente a lo normal necesita la climatología diaria de la '
                'estación (1991–2020), que aún no se ha descargado: se hace una sola vez con el workflow '
                '«Descargar climatología diaria».</p>')
    hoy = pd.Timestamp(datetime.now(ZONA_HORARIA).date())
    por_fecha = datos.set_index("fecha")
    meses = pd.period_range(datos["fecha"].min(), datos["fecha"].max(), freq="M")
    medias_lluvia, probabilidades = climatologia.lluvia_normal(clima, datos["fecha"])
    lluvia_media = dict(zip(datos["fecha"], medias_lluvia, strict=True))
    lluvia_prob = dict(zip(datos["fecha"], probabilidades, strict=True))
    cabecera = ('<span></span>' + "".join(f'<span class="cal-num">{d if d in (1, 5, 10, 15, 20, 25, 31) else ""}</span>'
                                          for d in range(1, 32)) + '<span class="cal-num cal-col-mes">mes</span>')
    botones, vistas = [], []
    for n, (var, nombre, abreviatura) in enumerate(VISTAS_CALENDARIO):
        calidos = frios = con_dato = 0
        umbrales = [(u, texto) for v, u, texto in UMBRALES_CALENDARIO if v == var]
        cuenta_umbral = dict.fromkeys((u for u, _ in umbrales), 0)
        anomalias = []
        total = total_normal = dias_lluvia = dias_lluvia_normal = 0.0
        filas = [cabecera]
        for mes in meses:
            celdas = []
            valores_mes, anomalias_mes, normal_mes = [], [], 0.0
            for dia in range(1, 32):
                if dia > mes.days_in_month:
                    celdas.append("<span></span>")
                    continue
                fecha = pd.Timestamp(mes.year, mes.month, dia)
                if fecha > hoy or fecha not in por_fecha.index:
                    celdas.append('<span class="cal-dia futuro"></span>')
                    continue
                fila = por_fecha.loc[fecha]
                valor = fila.get(var)
                texto_fecha = f"{DIAS_SEMANA[fecha.weekday()].capitalize()} {fecha.day} {NOMBRES_MES[fecha.month][:3]} {fecha.year}"
                clases, estilo = ["cal-dia"], ""
                if valor is None or pd.isna(valor):
                    clases.append("sin-dato")
                    texto = f"{texto_fecha}: sin dato"
                elif var == "prec":
                    clases.append(f"q{_clase(valor, CLASES_LLUVIA_DIA)}")
                    if valor < 1:
                        clases.append("seco")  # frente a lo normal, < 1 mm no cuenta como día de lluvia
                    texto = f"{texto_fecha}: {_es(valor)} mm" if valor >= 0.05 else f"{texto_fecha}: sin lluvia"
                    p = climatologia.percentil_lluvia(clima, fecha, valor)
                    if p is not None:
                        clase = _clase(p, CLASES_LLUVIA_NORMAL)
                        clases.append(f"r{clase}")
                        texto += f" · {CLASES_LLUVIA_NORMAL[clase][1]} (percentil {p:.0f} de los días de lluvia de su época)"
                    valores_mes.append(valor)
                    if lluvia_media[fecha] is not None:
                        texto += f" · en esas fechas llueve (≥ 1 mm) el {100 * lluvia_prob[fecha]:.0f} % de los días"
                        total += valor
                        total_normal += lluvia_media[fecha]
                        normal_mes += lluvia_media[fecha]
                        dias_lluvia += valor >= 1
                        dias_lluvia_normal += lluvia_prob[fecha]
                else:
                    estilo = f' style="--v:{color_temperatura(valor)}"'
                    valores_mes.append(valor)
                    comparacion = climatologia.comparar_dia(clima, var, fecha, valor)
                    texto = f"{texto_fecha}: {abreviatura} {_es(valor)} °C"
                    if comparacion is None:
                        clases.append("sin-normal")
                    else:
                        p = comparacion["percentil"]
                        clase = _clase(p, CLASES_PERCENTIL)
                        clases.append(f"t{clase}")
                        diferencia = valor - comparacion["normal"]
                        texto += (f" · normal {_es(comparacion['normal'])} °C ({'+' if diferencia >= 0 else ''}{_es(diferencia)})"
                                  f" · percentil {p:.0f}: {CLASES_PERCENTIL[clase][1]}")
                        if valor > comparacion["maximo"] or valor < comparacion["minimo"]:
                            clases.append("fuera")
                            texto += " · fuera de todo lo registrado en esas fechas en 1991–2020"
                        con_dato += 1
                        calidos += p >= PERCENTIL_MUY_CALIDO
                        frios += p < PERCENTIL_MUY_FRIO
                        anomalias.append(diferencia)
                        anomalias_mes.append(diferencia)
                    for umbral, _ in umbrales:
                        if valor >= umbral:
                            clases.append(f"u{umbral}")
                            cuenta_umbral[umbral] += 1
                record = _record_del_dia(extremos, var, fecha, valor)
                if record:
                    clases = [c for c in clases if c != "fuera"] + ["record"]
                    texto += f" · {record}"
                provisional = fila.get("provisional")
                if pd.notna(provisional) and bool(provisional):  # numpy.bool_, no True: «is True» no vale
                    clases.append("prov")
                    texto += " · provisional (AEMET aún no lo ha validado)"
                texto = html.escape(texto)
                celdas.append(f'<span class="{" ".join(clases)}"{estilo} title="{texto}" data-info="{texto}"></span>')
            # Resumen del mes: frente a lo normal y valor (la casilla elige cuál se ve).
            frente, valor_mes = "", ""
            if var == "prec":
                if valores_mes:
                    valor_mes = f"{_es(sum(valores_mes), 0)} mm"
                    if normal_mes:
                        frente = f"{100 * sum(valores_mes) / normal_mes:.0f} %"
            else:
                if anomalias_mes:
                    m = sum(anomalias_mes) / len(anomalias_mes)
                    signo = "calido" if m >= 0.5 else "frio" if m <= -0.5 else ""
                    frente = f'<span class="{signo}">{"+" if m >= 0 else "−"}{_es(abs(m))}°</span>'
                if valores_mes:
                    valor_mes = f"{_es(sum(valores_mes) / len(valores_mes))}°"
            resumen_mes = (f'<span class="cal-col-mes"><span class="solo-normal">{frente}</span>'
                           f'<span class="solo-valor">{valor_mes}</span></span>')
            filas.append(f'<span class="cal-mes">{NOMBRES_MES[mes.month][:3]} {str(mes.year)[2:]}</span>{"".join(celdas)}{resumen_mes}')

        if var == "prec":
            leyenda_normal = ['<span class="cal-leyenda-item"><span class="cal-dia q0"></span>sin lluvia (&lt; 1 mm)</span>']
            leyenda_normal += [f'<span class="cal-leyenda-item"><span class="cal-dia r{i}"></span>{e}</span>'
                               for i, (_, e) in enumerate(CLASES_LLUVIA_NORMAL)]
            leyenda_valor = [f'<span class="cal-leyenda-item"><span class="cal-dia q{i}"></span>{e}</span>'
                             for i, (_, e) in enumerate(CLASES_LLUVIA_DIA)]
            resumen = ""
            if total_normal:
                resumen = (f"<strong>{_es(total, 0)} mm</strong> frente a {_es(total_normal, 0)} mm normales "
                           f"({100 * total / total_normal:.0f} %) · {dias_lluvia:.0f} días de lluvia (≥ 1 mm), "
                           f"lo normal son {dias_lluvia_normal:.0f}")
        else:
            leyenda_normal = [f'<span class="cal-leyenda-item"><span class="cal-dia t{i}"></span>{e}</span>'
                              for i, (_, e) in enumerate(CLASES_PERCENTIL)]
            leyenda_normal.append('<span class="cal-leyenda-item"><span class="cal-dia t6 fuera"></span>fuera de lo registrado</span>')
            leyenda_valor = [f'<span class="cal-leyenda-item"><span class="cal-dia" style="--v:{color_temperatura(t)};'
                             f'background:{color_temperatura(t)}"></span>{t}°</span>' for t in (0, 5, 10, 15, 20, 25, 30, 35, 40)]
            resumen = ""
            if con_dato:
                media = sum(anomalias) / len(anomalias)
                esperados = round(PERCENTIL_MUY_FRIO / 100 * con_dato)
                resumen = (f"<strong>{'+' if media >= 0 else ''}{_es(media)} °C</strong> de media sobre lo normal · "
                           f"{calidos} días muy cálidos y {frios} muy fríos "
                           f"(lo esperable, unos {esperados} de cada)")
        comunes = ('<span class="cal-leyenda-item"><span class="cal-dia t3 record"></span>récord del mes en la estación</span>'
                   '<span class="cal-leyenda-item"><span class="cal-dia t3 prov"></span>provisional</span>')
        leyenda = (f'<span class="solo-normal">{"".join(leyenda_normal)}</span>'
                   f'<span class="solo-valor">{"".join(leyenda_valor)}</span>{comunes}')
        filtros = ""
        for umbral, texto_boton in umbrales:
            normal = (normales_umbral or {}).get((var, umbral))
            texto_normal = f" · normal {_es(normal, 1 if normal < 10 else 0)}" if normal is not None else ""
            filtros += (f'<button type="button" class="cal-filtro" data-filtro="u{umbral}" aria-pressed="false">'
                        f'{texto_boton}: <strong>{cuenta_umbral[umbral]}</strong>{texto_normal}</button>')
        if filtros:
            filtros = f'<div class="cal-filtros" role="group" aria-label="Resaltar días">{filtros}</div>'
        activa = n == 0
        botones.append(f'<button type="button" class="cal-boton{" activo" if activa else ""}" data-vista="{var}" '
                       f'aria-pressed="{"true" if activa else "false"}">{nombre}</button>')
        vistas.append(
            f'<div class="cal-vista" data-vista="{var}"{"" if activa else " hidden"}>'
            + (f'<p class="cal-resumen">Últimos 12 meses: {resumen}.</p>' if resumen else "")
            + f'<div class="cal-scroll"><div class="cal-rejilla">{"".join(filas)}</div></div>'
            f'{filtros}<div class="cal-leyenda">{leyenda}</div></div>'
        )
    explicacion = (
        '<p class="aviso">Cada casilla es un día; a la derecha, el resumen del mes. «Frente a lo normal»: en máxima '
        f'y mínima, el color dice dónde queda el día entre los de su época (±{climatologia.VENTANA_DIAS} días) en '
        '1991–2020 en esta estación («normal» es el 20 % central; «muy cálido» o «muy frío», el 10 % más extremo) y el '
        'mes, cuánto se desvió de media; en lluvia, si fue poca o mucha para lo que suele caer cuando llueve en esas '
        'fechas, y el mes, qué % de su lluvia normal recogió. «Valor»: la temperatura o la lluvia en sí, y la media o '
        'el total del mes. La ★ marca los días que batieron o igualaron el récord del mes en la estación, y los botones '
        'de cada vista resaltan los días que pasan de un umbral (el recuento es del último año; «normal», la media '
        'anual de 1991–2020). Pasa el ratón o toca un día para ver el detalle.</p>'
    )
    return (
        '<div class="calendario"><div class="cal-controles"><div class="cal-botones" role="group" aria-label="Variable">'
        f'{"".join(botones)}</div><label class="cal-modo"><input type="checkbox" class="cal-modo-valor"> '
        'Ver el valor (sin comparar con lo normal)</label></div>'
        f'{"".join(vistas)}<p class="cal-detalle" aria-live="polite">&nbsp;</p>{explicacion}</div>'
    )


#: Clases de velocidad de la racha (km/h). Se colorean con una rampa
#: secuencial de un solo tono (índigo): en modo claro de claro (flojo) a
#: oscuro (fuerte), y en modo oscuro al revés, para que el tramo más fuerte
#: no se pierda contra el fondo. El JavaScript de la página cambia de rampa
#: al cambiar de tema.
CLASES_RACHA = [
    (0, 20, "< 20 km/h"),
    (20, 40, "20–40 km/h"),
    (40, 60, "40–60 km/h"),
    (60, None, "≥ 60 km/h"),
]
RAMPA_RACHA = {
    "light": ["#C5CAE9", "#7986CB", "#3F51B5", "#1A237E"],
    "dark": ["#3F51B5", "#7986CB", "#B0B8E6", "#EEF0FA"],
}


def construir_rosa_vientos(df):
    """Rosa de los vientos con la dirección de la racha máxima de cada día
    (el campo 'dir' de AEMET, en decenas de grado; 99 = dirección variable),
    apilada por intensidad. Al pasar el ratón se ve también la máxima media
    de los días de cada sector: en Valencia, las rachas de poniente (O–NO)
    suelen coincidir con los días más calurosos y las de levante (E–SE)
    con la brisa marina."""
    if df.empty or "dir" not in df.columns or "racha" not in df.columns:
        return ""
    grados = pd.to_numeric(df["dir"], errors="coerce") * 10
    datos = pd.DataFrame({"grados": grados, "racha": df["racha"], "tmax": df.get("tmax")})
    datos = datos[(datos["grados"] >= 0) & (datos["grados"] <= 360) & datos["racha"].notna()]
    if datos.empty:
        return ""
    datos["sector"] = datos["grados"].map(_sector_viento)
    tmax_media = datos.groupby("sector")["tmax"].mean()

    fig = go.Figure()
    for (minimo, maximo, etiqueta), color in zip(CLASES_RACHA, RAMPA_RACHA["light"], strict=True):
        en_clase = datos[(datos["racha"] >= minimo) & ((datos["racha"] < maximo) if maximo else True)]
        conteo = en_clase["sector"].value_counts().reindex(SECTORES_VIENTO, fill_value=0)
        fig.add_trace(go.Barpolar(
            r=conteo.values, theta=SECTORES_VIENTO, name=etiqueta,
            marker=dict(color=color, line=dict(color="rgba(255,255,255,0.9)", width=1)),
            customdata=[f"{_es(tmax_media[s])} °C" if s in tmax_media and pd.notna(tmax_media[s]) else "—" for s in SECTORES_VIENTO],
            hovertemplate="%{theta}: %{r} día(s) con racha " + etiqueta + "<br>Máx. media de los días de este sector: %{customdata}<extra></extra>",
        ))
    fig.update_layout(
        title="Dirección de la racha máxima diaria",
        template="plotly_white", height=420, margin=dict(t=60, b=40, l=40, r=40),
        legend=dict(orientation="h", y=-0.12),
        polar=dict(
            angularaxis=dict(direction="clockwise", rotation=90),
            # El eje de días va entre N y NE para no tapar el sector norte.
            radialaxis=dict(ticksuffix=" d", angle=67.5, tickangle=67.5, tickfont=dict(size=10)),
        ),
    )
    variable = int((pd.to_numeric(df["dir"], errors="coerce") == 99).sum())
    nota = f" {variable} día(s) con dirección variable no aparecen en la rosa." if variable else ""
    return (
        _html_grafico(fig)
        + f'<p class="aviso">Cada día cuenta una vez, en el sector desde el que sopló su racha más fuerte.{nota}</p>'
    )

#: (clave, columna del histórico/predicción, etiqueta, nombre corto,
#: ¿récord por abajo?, margen para "cerca del récord").
RECORDS_MOSTRADOS = [
    ("tmax", "tmax", "Temperatura más alta", "máxima", False, 1.0),
    ("tmin", "tmin", "Temperatura más baja", "mínima", True, 1.0),
    ("prec", "prec", "Más lluvia en un día", "lluvia", False, None),  # "cerca" = 80 % del récord
]


def _fecha_record(record, mes):
    dia, anio = record.get("dia"), record.get("anio")
    if anio is None:
        return ""
    return f"{dia:.0f}/{mes:02d}/{anio:.0f}" if dia else f"{anio:.0f}"


def _comparar_con_record(valor, record, por_abajo, margen):
    """'supera', 'cerca' o None, comparando un valor con un récord."""
    if valor is None or pd.isna(valor) or record is None:
        return None
    if (valor < record) if por_abajo else (valor > record):
        return "supera"
    if margen is None:
        cerca = not por_abajo and record > 0 and valor >= 0.8 * record
    else:
        cerca = (valor <= record + margen) if por_abajo else (valor >= record - margen)
    return "cerca" if cerca else None


def _records_en(df, extremos, prevision=False):
    """(fecha, resultado, clave, frase) por cada día de `df` (histórico o
    predicción) que supera o se queda cerca de un récord mensual de la
    estación; `resultado` es 'supera' o 'cerca'."""
    if df.empty or not extremos:
        return
    for clave, col, _, nombre, por_abajo, margen in RECORDS_MOSTRADOS:
        if clave not in extremos or col not in df.columns:
            continue
        for fecha, valor in zip(df["fecha"], df[col], strict=True):
            record = extremos[clave][fecha.month - 1]
            resultado = _comparar_con_record(valor, record["valor"], por_abajo, margen)
            if not resultado:
                continue
            fecha_record = _fecha_record(record, fecha.month)
            if not prevision and fecha_record == f"{fecha.day}/{fecha.month:02d}/{fecha.year}":
                texto = "estableció el récord de"
            elif resultado == "supera":
                texto = "superaría el récord de" if prevision else "superó el récord de"
            else:
                texto = "se quedaría cerca del récord de" if prevision else "se quedó cerca del récord de"
            unidad = record["unidad"]
            yield (
                fecha, resultado, clave,
                f"{DIAS_SEMANA[fecha.weekday()].capitalize()} {fecha:%d/%m}: {nombre} de {_es(valor)} {unidad}"
                f"{' prevista' if prevision and clave != 'prec' else ''}, {texto} {NOMBRES_MES[fecha.month]} "
                f"({_es(record['valor'])} {unidad}{', ' + fecha_record if fecha_record else ''})",
            )


def notas_records(df, extremos, prevision=False):
    """Frases sobre días (del histórico o de la predicción) que superan o
    se quedan cerca de un récord mensual de la estación."""
    notas = [(fecha, resultado, texto) for fecha, resultado, _, texto in _records_en(df, extremos, prevision)]
    notas.sort(key=lambda n: (n[1] != "supera", -n[0].value))
    return [texto for _, _, texto in notas[:6]]


def construir_records(extremos, df_hist, mes):
    """Récords de la estación para el mes en curso y, si los hay, los días
    recientes que los superaron o se quedaron cerca."""
    if not extremos:
        return ""
    tarjetas = []
    colores = {"tmax": MATERIAL["rojo"], "tmin": MATERIAL["azul"], "prec": MATERIAL["azul_claro"]}
    for clave, _, etiqueta, _, _, _ in RECORDS_MOSTRADOS:
        if clave not in extremos:
            continue
        record = extremos[clave][mes - 1]
        if record["valor"] is None:
            continue
        tarjetas.append(
            f'<div class="tarjeta" style="border-top-color:{colores[clave]};">'
            f"<h3>{etiqueta}</h3>"
            f'<p class="valor-dias">{_es(record["valor"])} {record["unidad"]}</p>'
            f"<p class='fecha'>{_fecha_record(record, mes)}</p>"
            f"</div>"
        )
    if not tarjetas:
        return ""
    notas = notas_records(df_hist, extremos)
    lista = "".join(f"<li>{n}</li>" for n in notas)
    return (
        f'<h3 class="subtitulo">Récords de {NOMBRES_MES[mes]} en esta estación</h3>'
        f'<div class="tarjetas">{"".join(tarjetas)}</div>'
        + (f'<ul class="notas-records">{lista}</ul>' if lista else "")
    )


NOMBRES_DIA = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
PROB_LLUVIA_PROBABLE = 50  # % a partir del cual el resumen dice "lluvia probable"
PROB_LLUVIA_POSIBLE = 20


def _nombre_dia(fecha, hoy):
    dias = (fecha - hoy).days
    return "hoy" if dias == 0 else "mañana" if dias == 1 else f"el {NOMBRES_DIA[fecha.weekday()]}"


def resumen_pronostico(df):
    """Una línea con lo esencial de la semana, para la cabecera de la
    sección: rango de temperaturas y cuándo podría llover."""
    if df.empty:
        return ""
    partes = []
    if df["tmin"].notna().any() and df["tmax"].notna().any():
        partes.append(f"entre {df['tmin'].min():.0f}° y {df['tmax'].max():.0f}°")
    if "prob_precip" in df.columns and df["prob_precip"].notna().any():
        hoy = pd.Timestamp(datetime.now(ZONA_HORARIA).date())
        probable = df[df["prob_precip"] >= PROB_LLUVIA_PROBABLE]
        if not probable.empty:
            fila = probable.iloc[0]
            partes.append(f"lluvia probable {_nombre_dia(fila['fecha'], hoy)} ({fila['prob_precip']:.0f} %)")
        elif df["prob_precip"].max() >= PROB_LLUVIA_POSIBLE:
            partes.append("alguna posibilidad de lluvia")
        else:
            partes.append("sin lluvia a la vista")
    return " · ".join(partes)


def resumen_historico(df_completo, mes_completo, normales_registros):
    """Una línea con lo esencial del histórico, para la cabecera de la
    sección: el último mes completo frente a lo normal y cómo va la lluvia
    del año hidrológico."""
    if df_completo.empty:
        return ""
    partes = []
    if mes_completo and normales_registros:
        anio, mes, df_mes = mes_completo
        normal = normales_por_mes(normales_registros).get(mes, {})
        t_normal = _num(normal.get("tm_mes_md"))
        if t_normal is not None and "tmed" in df_mes.columns and df_mes["tmed"].notna().any():
            diferencia = df_mes["tmed"].mean() - t_normal
            signo = "+" if diferencia >= 0 else ""
            partes.append(f"{NOMBRES_MES[mes].capitalize()}: {signo}{_es(diferencia)} °C respecto a lo normal")
    if "prec" in df_completo.columns and normales_registros:
        ultima = df_completo["fecha"].max().date()
        inicio = inicio_anio_hidrologico(ultima)
        datos = df_completo[df_completo["fecha"].dt.date >= inicio]
        normal_hoy = precipitacion_normal_acumulada([ultima], normales_registros, inicio)
        if normal_hoy and normal_hoy[0] > 0:
            partes.append(f"lluvia del año hidrológico: {100 * datos['prec'].sum() / normal_hoy[0]:.0f} % de lo normal")
    partes.append(f"datos validados hasta el {df_completo['fecha'].max():%d/%m}")
    return " · ".join(partes)


def hora_observacion(lectura):
    """Hora local (HH:MM) de una observación de AEMET, o None."""
    try:
        momento = _fint_utc((lectura or {}).get("fint")).to_pydatetime().replace(tzinfo=timezone.utc)
    except (ValueError, AttributeError, TypeError):
        return None
    return _hora_local(momento, "%H:%M")


def cabecera_seccion(titulo, fuente, resumen="", sello=""):
    """Apertura de una de las tres secciones (ahora, próximos días,
    histórico): un bloque plegable cuya cabecera lleva el título (el color
    lo pone el CSS de cada sección), de dónde salen los datos y una línea de
    resumen, que sigue a la vista con la sección plegada. Se cierra con
    CIERRE_SECCION."""
    sello_html = f'<span class="sello">{sello}</span>' if sello else ""
    resumen_html = f'<span class="resumen-seccion">{resumen}</span>' if resumen else ""
    return (
        '<details class="plegable-seccion" open><summary class="cabecera-seccion">'
        f'<h2 class="titulo-seccion"><span class="texto-titulo">{titulo}</span>{sello_html}</h2>'
        f'<span class="fuente-seccion">{fuente}</span>{resumen_html}</summary><div class="cuerpo-seccion">'
    )


CIERRE_SECCION = "</div></details></section>"


def construir_recuadro_extremos(df, variables):
    """Tarjetas con el valor más alto y más bajo de cada variable de
    `variables` (ver VARIABLES_EXTREMOS_HISTORICO más arriba)."""
    if df.empty:
        return ""

    tarjetas = []
    for etiqueta, color, col_max, col_min, unidad in variables:
        alto = _extremo(df, col_max, "max")
        bajo = _extremo(df, col_min, "min")
        alto_html = f"{_es(alto[0])} {unidad} <span class='fecha'>({alto[1]})</span>" if alto else "sin datos"
        bajo_html = f"{_es(bajo[0])} {unidad} <span class='fecha'>({bajo[1]})</span>" if bajo else "sin datos"
        tarjetas.append(
            f'<div class="tarjeta" style="border-top-color:{color};">'
            f"<h3>{etiqueta}</h3>"
            f"<p>▲ Máx: {alto_html}</p>"
            f"<p>▼ Mín: {bajo_html}</p>"
            f"</div>"
        )
    return f'<div class="tarjetas">{"".join(tarjetas)}</div>'


#: Columnas del CSV descargable: (columna del DataFrame, cabecera).
COLUMNAS_CSV = [
    ("fecha", "fecha"), ("tmax", "temp_max_C"), ("tmin", "temp_min_C"), ("tmed", "temp_media_C"),
    ("prec", "precipitacion_mm"), ("pintmax", "intensidad_max_mm_h"), ("racha", "racha_max_km_h"),
    ("velmedia", "viento_medio_km_h"), ("dir", "dir_racha_decenas_grado"), ("hrmedia", "humedad_media_pct"),
    ("presmax", "presion_max_hPa"), ("presmin", "presion_min_hPa"), ("sol", "horas_sol"),
]


def escribir_csv(df_hist, df_provisional, ruta):
    """CSV con los datos diarios de la estación (el último año y, si es más
    atrás, desde el inicio del año hidrológico), más los días provisionales marcados como tales. Con punto
    y coma y coma decimal, para que Excel en español lo abra directamente."""
    columnas = [c for c, _ in COLUMNAS_CSV if c in df_hist.columns]
    tabla = df_hist[columnas].copy()
    tabla["provisional"] = "no"
    if df_provisional is not None and not df_provisional.empty:
        prov = df_provisional[[c for c in columnas if c in df_provisional.columns]].copy()
        prov["provisional"] = "sí"
        tabla = pd.concat([tabla, prov], ignore_index=True)
    tabla["fecha"] = pd.to_datetime(tabla["fecha"]).dt.strftime("%Y-%m-%d")
    tabla = tabla.rename(columns=dict(COLUMNAS_CSV))
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    tabla.to_csv(ruta, sep=";", decimal=",", index=False, encoding="utf-8-sig", float_format="%.1f")


PLANTILLAS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")


def _plantilla(nombre):
    """Plantilla de templates/ (la página, sus estilos y su JavaScript). Los
    huecos se escriben como ${nombre}; un "$" literal se escribe "$$"."""
    with open(os.path.join(PLANTILLAS_DIR, nombre), encoding="utf-8") as f:
        return string.Template(f.read())


def main():
    if not os.environ.get("AEMET_API_KEY"):
        sys.exit(
            "ERROR: define la variable de entorno AEMET_API_KEY con tu clave "
            "gratuita de AEMET OpenData (https://opendata.aemet.es/centrodedescargas/altaUsuario)."
        )
    os.makedirs("docs", exist_ok=True)
    bloques_html = []
    estaciones_menu = []
    temperaturas_ahora = {}  # para mostrarlas en los marcadores del mapa
    momento_generado = datetime.now(timezone.utc)
    generado = _hora_local(momento_generado, "%d/%m/%Y a las %H:%M (hora peninsular)")

    avisos_por_area = {}  # se descargan una sola vez por área, aunque la compartan varias estaciones
    mar_por_punto = {}  # ídem para la temperatura del mar
    boya_por_codigo = {}  # ídem para las boyas

    for estacion in STATIONS:
        idema = estacion.get("idema")
        nombre = estacion["nombre"]
        # df_hist_completo llega hasta el inicio del año hidrológico (para
        # la lluvia acumulada); df_hist es solo la ventana de DIAS_HISTORICO
        # días que se muestra en los gráficos y en los extremos.
        df_hist_completo, df_hist, df_pred = pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
        lectura_actual = None
        notas_antiguedad = []

        # Avisos meteorológicos de la zona de la estación.
        banner_avisos = ""
        zona_avisos, area_avisos = estacion.get("zona_avisos"), estacion.get("area_avisos")
        if zona_avisos and area_avisos:
            if area_avisos not in avisos_por_area:
                try:
                    print(f"Procesando avisos del área {area_avisos}...")
                    avisos_por_area[area_avisos] = obtener_avisos_con_reserva(area_avisos)
                except Exception as exc:
                    print(f"Aviso: no se pudieron obtener los avisos del área {area_avisos}: {exc}")
                    avisos_por_area[area_avisos] = (None, None)
            avisos_area, fuente_avisos = avisos_por_area[area_avisos]
            if avisos_area is None:
                banner_avisos = construir_banner_avisos([], zona_avisos, error=True)
            else:
                banner_avisos = construir_banner_avisos(avisos_para_zona(avisos_area, zona_avisos), zona_avisos,
                                                        fuente=fuente_avisos)

        # La observación actual, el histórico y la predicción se piden por
        # separado: si una de las tres falla (p. ej. por el límite de
        # peticiones de AEMET), las demás se siguen mostrando en vez de
        # perder todo el bloque de la estación. Si fallan la observación o
        # la predicción, se usa la última copia buena guardada.
        idema_obs = estacion.get("idema_tiempo_real") or idema
        observaciones = _leer_ultimo(f"observaciones_{idema_obs}")[0] or []
        try:
            print(f"Procesando observación actual de {nombre} (idema={idema_obs})...")
            lecturas = obtener_observaciones(idema_obs)
            lectura_actual = lecturas[-1] if lecturas else None
            if lectura_actual:
                _guardar_ultimo(f"observacion_{idema_obs}", lectura_actual)
                observaciones = acumular_observaciones(observaciones, lecturas)
                _guardar_ultimo(f"observaciones_{idema_obs}", observaciones)
        except Exception as exc:
            print(f"Aviso: no se pudo obtener la observación actual de {nombre}: {exc}")
            lectura_actual, guardado = _leer_ultimo(f"observacion_{idema_obs}")
            if lectura_actual:
                notas_antiguedad.append(f"la observación actual (se muestra la descargada el {_hora_local(guardado)})")

        time.sleep(2)

        try:
            if not idema:
                idema, nombre_real = resolver_idema(estacion["busqueda_nombre"])
                nombre = estacion.get("nombre") or nombre_real
            print(f"Procesando histórico de {nombre} (idema={idema})...")
            # Desde el inicio del año hidrológico o, si es más atrás, las
            # SEMANAS_CALENDARIO semanas del calendario frente a lo normal.
            desde = min(inicio_anio_hidrologico(fecha_fin_historico()),
                        fecha_fin_historico() - timedelta(weeks=SEMANAS_CALENDARIO))
            historico = obtener_historico(idema, DIAS_HISTORICO, desde=desde)
            df_hist_completo = historico_a_dataframe(historico)
            if not df_hist_completo.empty:
                inicio_ventana = pd.Timestamp(fecha_fin_historico() - timedelta(days=DIAS_HISTORICO))
                df_hist = df_hist_completo[df_hist_completo["fecha"] >= inicio_ventana]
        except Exception as exc:
            print(f"Aviso: no se pudo obtener el histórico de {nombre}: {exc}")

        normales, periodo = [], None
        try:
            if idema:
                normales = obtener_normales(idema)
                periodo = periodo_normales(idema)
        except Exception as exc:
            print(f"Aviso: no se pudieron obtener los valores normales de {nombre}: {exc}")

        time.sleep(2)  # pequeña pausa para no encadenar peticiones demasiado rápido

        municipio = estacion["municipio"]
        prediccion = None
        try:
            print(f"Procesando predicción de {nombre}...")
            prediccion = obtener_prediccion(municipio)
            if prediccion_a_dataframe(prediccion).empty:
                dias_recibidos = prediccion.get("prediccion", {}).get("dia", [])
                print(
                    f"Aviso: la predicción de {nombre} se descargó sin errores pero "
                    f"salió vacía. Claves de nivel superior recibidas: {list(prediccion.keys())}. "
                    f"Días dentro de 'prediccion': {len(dias_recibidos)}."
                )
                prediccion = None
            else:
                _guardar_ultimo(f"prediccion_{municipio}", prediccion)
        except Exception as exc:
            print(f"Aviso: no se pudo obtener la predicción de {nombre}: {exc}")
        prediccion_fresca = prediccion is not None
        if prediccion is None:
            prediccion, guardado = _leer_ultimo(f"prediccion_{municipio}")
            if prediccion:
                notas_antiguedad.append(f"la predicción (se muestra la descargada el {_hora_local(guardado)})")
        if prediccion:
            df_pred = prediccion_a_dataframe(prediccion)
            # Con una predicción antigua, los primeros días ya han pasado.
            hoy = pd.Timestamp(datetime.now(ZONA_HORARIA).date())
            if not df_pred.empty:
                df_pred = df_pred[df_pred["fecha"] >= hoy].reset_index(drop=True)

        time.sleep(2)

        # Otros modelos (Open-Meteo), con la misma reserva.
        df_modelos = pd.DataFrame()
        modelos_frescos = False
        if estacion.get("lat") is not None and estacion.get("lon") is not None:
            clave_modelos = f"modelos_{estacion['lat']:.2f}_{estacion['lon']:.2f}"
            crudo_modelos = None
            try:
                crudo_modelos = obtener_modelos(estacion["lat"], estacion["lon"])
                if modelos_a_dataframe(crudo_modelos).empty:
                    print(f"Aviso: la predicción de otros modelos para {nombre} salió vacía.")
                    crudo_modelos = None
                else:
                    _guardar_ultimo(clave_modelos, crudo_modelos)
            except Exception as exc:
                print(f"Aviso: no se pudo obtener la predicción de otros modelos para {nombre}: {exc}")
            modelos_frescos = crudo_modelos is not None
            if crudo_modelos is None:
                crudo_modelos, _ = _leer_ultimo(clave_modelos)
            if crudo_modelos:
                df_modelos = modelos_a_dataframe(crudo_modelos)

        # Lo mismo por horas (próximas HORAS_MODELOS horas), para el gráfico por horas.
        df_modelos_horas = pd.DataFrame()
        if estacion.get("lat") is not None and estacion.get("lon") is not None:
            clave_horas = f"modelos_horas_{estacion['lat']:.2f}_{estacion['lon']:.2f}"
            crudo_horas = None
            try:
                crudo_horas = obtener_modelos_horas(estacion["lat"], estacion["lon"])
                if modelos_horas_a_dataframe(crudo_horas).empty:
                    print(f"Aviso: la predicción por horas de los modelos para {nombre} salió vacía.")
                    crudo_horas = None
                else:
                    _guardar_ultimo(clave_horas, crudo_horas)
            except Exception as exc:
                print(f"Aviso: no se pudo obtener la predicción por horas de los modelos para {nombre}: {exc}")
            if crudo_horas is None:
                crudo_horas, _ = _leer_ultimo(clave_horas)
            if crudo_horas:
                df_modelos_horas = modelos_horas_a_dataframe(crudo_horas)
                # Con una copia antigua, las primeras horas ya han pasado.
                ahora_local = pd.Timestamp(datetime.now(ZONA_HORARIA).replace(tzinfo=None)).floor("h")
                df_modelos_horas = df_modelos_horas[df_modelos_horas["hora"] >= ahora_local]

        # Archivo de previsiones para «¿Cuánto aciertan?»: solo lo descargado
        # hoy (una copia de reserva antigua no es la previsión de hoy).
        archivo_previsiones = pd.DataFrame()
        if idema:
            hoy_local = pd.Timestamp(datetime.now(ZONA_HORARIA).date())
            nuevas = previsiones_del_dia(df_pred if prediccion_fresca else pd.DataFrame(),
                                         df_modelos if modelos_frescos else pd.DataFrame(), hoy_local)
            # Modelo propio: consenso de los modelos aprendido de sus errores
            # pasados en la estación. Si falla, el resto del dashboard sigue.
            try:
                if not nuevas.empty:
                    provisional = dias_provisionales(observaciones, df_hist_completo["fecha"].max()) if not df_hist_completo.empty else None
                    propias = modelo_propio.previsiones_modelo_propio(
                        idema, nuevas, dias_reales(df_hist_completo, provisional), hoy_local, CACHE_DIR)
                    if not propias.empty:
                        nuevas = pd.concat([nuevas, propias], ignore_index=True)
            except Exception as exc:
                print(f"Aviso: no se pudo calcular el modelo propio de {nombre}: {exc}")
            archivo_previsiones = archivar_previsiones(idema, nuevas, hoy_local)

        # Récords de la estación (caché mensual).
        extremos = {}
        try:
            if idema:
                extremos = obtener_extremos(idema)
        except Exception as exc:
            print(f"Aviso: no se pudieron obtener los récords de {nombre}: {exc}")

        # Boya de Puertos del Estado (temperatura del agua y oleaje medidos),
        # con la última copia buena si Portus no responde.
        df_boya, resumen = pd.DataFrame(), None
        config_boya = estacion.get("boya")
        if config_boya:
            codigo = config_boya["codigo"]
            if codigo not in boya_por_codigo:
                crudo = None
                try:
                    print(f"Procesando boya {codigo} ({config_boya.get('nombre', '')})...")
                    crudo = obtener_boya(codigo)
                    df_nueva = boya_a_dataframe(crudo)
                    if df_nueva.empty:
                        raise ValueError("la boya no devolvió lecturas")
                    _guardar_ultimo(f"boya_{codigo}", crudo)
                except Exception as exc:
                    print(f"Aviso: no se pudieron obtener los datos de la boya {codigo}: {exc}")
                    crudo = _leer_ultimo(f"boya_{codigo}")[0]
                try:
                    boya_por_codigo[codigo] = boya_a_dataframe(crudo) if crudo else pd.DataFrame()
                except ValueError as exc:
                    print(f"Aviso: copia guardada de la boya {codigo} ilegible: {exc}")
                    boya_por_codigo[codigo] = pd.DataFrame()
            df_boya = boya_por_codigo[codigo]
            resumen = resumen_boya(df_boya)

        # Temperatura del mar del modelo (reserva si la boya no da temperatura).
        mar = None
        punto_mar = estacion.get("mar")
        if punto_mar:
            clave_mar = (punto_mar["lat"], punto_mar["lon"])
            if clave_mar not in mar_por_punto:
                try:
                    print(f"Procesando temperatura del mar en {clave_mar}...")
                    mar_por_punto[clave_mar] = obtener_temperatura_mar(*clave_mar)
                    _guardar_ultimo(f"mar_{clave_mar[0]}_{clave_mar[1]}", mar_por_punto[clave_mar])
                except Exception as exc:
                    print(f"Aviso: no se pudo obtener la temperatura del mar: {exc}")
                    mar_por_punto[clave_mar] = _leer_ultimo(f"mar_{clave_mar[0]}_{clave_mar[1]}")[0]
            mar = mar_por_punto[clave_mar]

        slug = _slug(nombre)
        estaciones_menu.append((slug, nombre, estacion.get("lat"), estacion.get("lon")))
        temperaturas_ahora[slug] = (lectura_actual or {}).get("ta")
        # Con varias estaciones, el nombre ya está en el selector de arriba.
        nombre_visible = "" if len(STATIONS) > 1 else f'<p class="nombre-estacion">{html.escape(nombre)}</p>'
        seccion = [f'<div class="estacion" data-estacion="{slug}" role="region" aria-label="{html.escape(nombre)}">{nombre_visible}']
        seccion.append(banner_avisos)
        if notas_antiguedad:
            seccion.append(
                '<p class="aviso aviso-antiguo">⚠ AEMET no respondió en esta actualización para '
                + " ni para ".join(notas_antiguedad) + ".</p>"
            )

        # Tres secciones, cada una con su color: lo medido ahora, la
        # predicción y el histórico. Las cabeceras dicen de dónde sale cada
        # cosa y resumen lo esencial en una línea.
        serie = climatologia.leer_serie(idema) if idema else pd.DataFrame()
        clima = climatologia.climatologia_diaria(serie)
        nombre_boya = (config_boya or {}).get("nombre", "la boya")
        hora_obs = hora_observacion(lectura_actual)
        fuente_ahora = "Medido por la estación de AEMET" + (
            f" y la {html.escape(nombre_boya)} (Puertos del Estado)" if config_boya else "")
        seccion.append(f'<section class="seccion seccion-ahora" data-seccion="ahora" id="{slug}-ahora">')
        seccion.append(cabecera_seccion("Ahora - Datos", fuente_ahora, sello=f"Observado a las {hora_obs}" if hora_obs else ""))
        seccion.append(construir_tarjetas_kpi(lectura_actual, mar, observaciones, resumen, nombre_boya)
                       or '<p class="aviso">No hay observaciones disponibles en esta actualización.</p>')
        tabla_7_dias = construir_tabla_ultimos_dias(observaciones, clima)
        if tabla_7_dias:
            seccion.append('<details class="bloque-plegable"><summary class="subtitulo">Últimos 7 días</summary>')
            seccion.append(tabla_7_dias)
            seccion.append('</details>')
        graficos_estacion = construir_graficos_estacion(observaciones)
        graficos_boya = construir_graficos_boya(df_boya, nombre_boya)
        if graficos_estacion or graficos_boya:
            seccion.append(f'<details class="bloque-plegable"><summary class="subtitulo">Evolución (últimas {HORAS_EVOLUCION} horas)</summary>')
            if graficos_estacion:
                seccion.append('<p class="subtitulo-evolucion">Estación de AEMET</p><div class="graficos-apilados">')
                seccion.extend(graficos_estacion)
                seccion.append('</div><p class="aviso">Lecturas horarias de la estación, en hora local; en temperatura, '
                               'la franja es la máxima y la mínima de cada hora.</p>')
            if graficos_boya:
                seccion.append(f'<p class="subtitulo-evolucion">Mar · {html.escape(nombre_boya)}</p><div class="graficos-apilados">')
                seccion.extend(graficos_boya)
                seccion.append('</div><p class="aviso">Datos de Puertos del Estado (red de boyas de aguas profundas). '
                               'La boya está mar adentro: su temperatura es la del mar abierto, no la de la orilla. '
                               'El oleaje indica de dónde viene (p. ej. «del NE»).</p>')
            seccion.append('</details>')
        seccion.append(CIERRE_SECCION)

        seccion.append(f'<section class="seccion seccion-pronostico" data-seccion="pronostico" id="{slug}-pronostico">')
        seccion.append(cabecera_seccion("Próximos días", "Predicción de AEMET para el municipio", resumen_pronostico(df_pred)))
        seccion.append(construir_tarjetas_pronostico(df_pred, extremos))
        try:
            bloque_horas = construir_graficos_horas_modelos(df_modelos_horas)
        except Exception as exc:  # un gráfico que falla no debe dejar la página sin publicar
            print(f"Aviso: no se pudo dibujar la predicción por horas de los modelos para {nombre}: {exc}")
            bloque_horas = ""
        if bloque_horas:
            seccion.append(f'<details class="bloque-plegable" open><summary class="subtitulo">Próximas {HORAS_MODELOS} horas '
                           'según los modelos</summary>')
            seccion.append(bloque_horas)
            seccion.append('<p class="aviso">ECMWF, ICON, Météo-France y GFS, por horas, para el punto de la estación '
                           '(vía Open-Meteo). Cada modelo llega hasta donde da su predicción por horas; Météo-France usa '
                           'AROME, el de más resolución, en las primeras horas. En el mapa, cada casilla es una hora; '
                           'la casilla «Lluvia en líneas» la muestra como una línea por modelo.</p></details>')
        acuerdo = acuerdo_modelos(df_pred, df_modelos)
        if acuerdo:
            seccion.append('<details class="bloque-plegable"><summary class="subtitulo">Comparar modelos</summary>')
            seccion.append(f'<p class="resumen-modelos">{html.escape(resumen_modelos(acuerdo))}</p>')
            seccion.append(construir_tabla_modelos(df_pred, df_modelos, acuerdo))
            seccion.append('<div class="graficos-apilados">')
            seccion.extend(construir_graficos_modelos(df_pred, df_modelos))
            seccion.append('</div><p class="aviso">Predicción de AEMET y de los modelos de otros servicios meteorológicos '
                           'públicos (vía Open-Meteo) para el punto de la estación. Coinciden: las máximas no se separan '
                           'más de 2° ni las mínimas más de 4°; alguna duda: máximas a 3–4°, mínimas a 5–6° o solo algunos '
                           'modelos dan lluvia; hay dudas: más separación, o lluvia de 5 mm o más que no dan todos. '
                           'La franja sombreada va del modelo más alto al más bajo.</p></details>')
        df_provisional = pd.DataFrame()
        if not df_hist_completo.empty:
            df_provisional = dias_provisionales(observaciones, df_hist_completo["fecha"].max())
        if idema:
            hoy_local = pd.Timestamp(datetime.now(ZONA_HORARIA).date())
            reales = dias_reales(df_hist_completo, df_provisional)
            desde = archivo_previsiones["emitida"].min() if not archivo_previsiones.empty else hoy_local
            seccion.append('<details class="bloque-plegable"><summary class="subtitulo">¿Cuánto aciertan?</summary>')
            seccion.append(construir_bloque_acierto(verificar_previsiones(archivo_previsiones, reales, hoy_local),
                                                    reales, hoy_local, desde))
            seccion.append('</details>')
        seccion.append(CIERRE_SECCION)

        mes_completo = _mes_completo_mas_reciente(df_hist_completo)
        fuente_historico = "Datos diarios de AEMET (se publican con unos días de retraso)"
        if normales:
            fuente_historico += f" · normales {_texto_periodo(periodo)}"
        seccion.append(f'<section class="seccion seccion-historico" data-seccion="historico" id="{slug}-historico">')
        seccion.append(cabecera_seccion("Histórico y clima", fuente_historico,
                                        resumen_historico(df_hist_completo, mes_completo, normales)))
        normales_umbral = {(v, u): climatologia.dias_por_anio(serie, v, u) for v, u, _ in UMBRALES_CALENDARIO}
        calendario = construir_calendario(datos_calendario(df_hist_completo, df_provisional), clima,
                                          extremos, normales_umbral)
        if calendario:
            seccion.append('<details class="bloque-plegable" open><summary class="subtitulo">Cada día frente a lo normal (último año)</summary>')
            seccion.append(calendario)
            seccion.append('</details>')
        comparacion = [
            construir_tarjetas_anomalia(mes_completo, normales, periodo),
            construir_dias_senalados(mes_completo, normales),
            construir_records(extremos, df_hist, datetime.now(ZONA_HORARIA).month),
        ]
        if any(comparacion):
            seccion.append('<details class="bloque-plegable" open><summary class="subtitulo">Comparación con lo normal y récords</summary>')
            seccion.extend(comparacion)
            seccion.append('</details>')

        anio_hidrologico = construir_anio_hidrologico(df_hist_completo, normales)
        if anio_hidrologico:
            seccion.append('<details class="bloque-plegable" open><summary class="subtitulo">Lluvia del año hidrológico</summary>')
            seccion.append('<div class="graficos-apilados">')
            seccion.extend(anio_hidrologico)
            seccion.append('</div></details>')

        seccion.append(f'<details class="bloque-plegable"><summary class="subtitulo">Últimos {DIAS_HISTORICO} días</summary>')
        seccion.append(construir_recuadro_extremos(df_hist, VARIABLES_EXTREMOS_HISTORICO))
        seccion.append('<div class="graficos-apilados">')
        seccion.extend(construir_graficos_historico(df_hist, normales, df_provisional))
        seccion.append(construir_rosa_vientos(df_hist))
        seccion.append('</div></details>')
        if not df_hist_completo.empty:
            escribir_csv(df_hist_completo, df_provisional, os.path.join("docs", "datos", f"{_slug(nombre)}.csv"))
            seccion.append(
                f'<p class="descarga"><a href="datos/{_slug(nombre)}.csv" download>⬇ Descargar los datos diarios (CSV)</a> '
                f'<span class="aviso">del último año y desde el 1 de octubre, separados por punto y coma</span></p>'
            )
        seccion.append(CIERRE_SECCION)

        seccion.append("</div>")
        bloques_html.append("".join(seccion))

    selector_html = ""
    if len(estaciones_menu) > 1:
        opciones = "".join(f'<option value="{slug}">{html.escape(nombre)}</option>' for slug, nombre, _, _ in estaciones_menu)
        selector_html = (f'<label class="selector-envoltorio"><span aria-hidden="true">📍</span>'
                         f'<select id="selector-estacion" class="selector-estacion" aria-label="Elegir estación">{opciones}</select></label>')

    estaciones_con_coordenadas = [
        (slug, nombre, lat, lon) for slug, nombre, lat, lon in estaciones_menu if lat is not None and lon is not None
    ]
    mapa_html = ""
    if estaciones_con_coordenadas:
        # Al final de la página: con estaciones tan cercanas, el mapa sirve
        # más para situarlas que para elegir entre ellas.
        mapa_html = ('<section class="seccion-mapa"><h2 class="subtitulo">Dónde están las estaciones</h2>'
                     '<div id="mapa-estaciones" class="mapa-estaciones"></div></section>')
    datos_mapa_js = json.dumps([
        {"slug": slug, "nombre": nombre, "lat": lat, "lon": lon,
         "temp": f"{_es(temperaturas_ahora[slug])} °C" if temperaturas_ahora.get(slug) is not None else None}
        for slug, nombre, lat, lon in estaciones_con_coordenadas
    ], ensure_ascii=False)

    colores = {f"color_{nombre}": valor for nombre, valor in MATERIAL.items()}
    estilos = _plantilla("estilos.css").substitute(colores)
    app_js = _plantilla("app.js").substitute(rampa_racha=json.dumps(RAMPA_RACHA), datos_mapa=datos_mapa_js)
    pagina = _plantilla("pagina.html").substitute(
        estilos=estilos, app_js=app_js, plotly_js_url=PLOTLY_JS_URL, locale_es_js=LOCALE_ES_JS,
        selector=selector_html, mapa=mapa_html, primera=estaciones_menu[0][0] if estaciones_menu else "",
        estaciones="".join(bloques_html), generado=generado,
        generado_iso=momento_generado.isoformat(timespec="seconds"),
        generado_corto=_hora_local(momento_generado, "%d/%m a las %H:%M"),
    )

    with open("docs/index.html", "w", encoding="utf-8") as f:
        f.write(pagina)
    print("Dashboard generado en docs/index.html")


if __name__ == "__main__":
    main()

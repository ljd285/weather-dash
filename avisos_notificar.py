"""
Notifica por email los avisos meteorológicos de AEMET (Meteoalerta) de las
zonas de config.py, usando issues de GitHub: GitHub envía un correo al
mencionar a un usuario, así que no hace falta ningún servicio de correo.

- Cada episodio de aviso (una zona y un fenómeno, p. ej. "lluvias en el
  Litoral norte de Valencia") es un issue con la etiqueta ETIQUETA. Los
  tramos del mismo episodio que se solapan (AEMET suele emitir amarillo de
  10 a 14 y naranja de 14 a 20, por ejemplo) van en el mismo issue, con el
  nivel más alto en el título.
- Un episodio nuevo abre un issue; si cambia (sube o baja de nivel, cambian
  las horas) se comenta; si AEMET lo retira antes de tiempo se comenta y se
  cierra; si termina a su hora se cierra sin comentario.
- El estado de cada episodio se guarda oculto en el propio issue (un
  comentario HTML en la descripción), sin archivos aparte.

Uso (lo ejecuta el workflow avisos.yml cada 15 minutos):
    AEMET_API_KEY=... GITHUB_TOKEN=... GITHUB_REPOSITORY=usuario/repo python avisos_notificar.py
Con AVISOS_SIMULACRO=1 solo muestra lo que haría, sin tocar GitHub.

Si TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID están definidos, cada episodio se
publica también en un canal de Telegram (ver publicar_telegram.py): un
mensaje por episodio, que se edita cuando cambia y al que se responde para
avisar de las actualizaciones. El id del mensaje se guarda en el estado del
issue. Si Telegram falla, los issues y el correo siguen funcionando.
"""

import html
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import requests

import contexto
import fetch_weather_dash as f
from config import AVISOS_NIVEL_MINIMO, AVISOS_NOTIFICAR_A, STATIONS
from publicar_telegram import Telegram

ETIQUETA = "aviso-aemet"
MARCA_ESTADO = "aviso-aemet-estado"
# Tramos del mismo fenómeno separados por menos de esto se unen en un episodio.
HUECO_MAXIMO = timedelta(hours=3)
# Diferencia de horario a partir de la que se notifica un cambio.
CAMBIO_MINIMO = timedelta(minutes=30)
# Un episodio que desaparece de AEMET antes de su fin se da por retirado
# cuando sigue sin aparecer pasado este tiempo (dos comprobaciones): así un
# fallo puntual de AEMET no parece una cancelación.
ESPERA_RETIRADA = timedelta(minutes=25)
COLORES = {"amarillo": "🟡", "naranja": "🟠", "rojo": "🔴"}


# --- Episodios --------------------------------------------------------------

def episodios(avisos, zona, nivel_minimo=AVISOS_NIVEL_MINIMO):
    """Agrupa los avisos vigentes de una zona en episodios: mismo fenómeno
    y tramos que se solapan o están a menos de HUECO_MAXIMO. Cada episodio:
    {zona, fenomeno, nivel, inicio, fin, tramos}."""
    minimo = f.NIVELES_AVISO[nivel_minimo]
    por_fenomeno = {}
    for aviso in avisos:
        if f.NIVELES_AVISO[aviso["nivel"]] < minimo or not aviso["inicio"] or not aviso["fin"]:
            continue
        por_fenomeno.setdefault(f._normalizar(aviso["fenomeno"]), []).append(aviso)

    resultado = []
    for tramos in por_fenomeno.values():
        tramos.sort(key=lambda a: a["inicio"])
        grupo = [tramos[0]]
        for tramo in tramos[1:]:
            if tramo["inicio"] <= max(t["fin"] for t in grupo) + HUECO_MAXIMO:
                grupo.append(tramo)
            else:
                resultado.append(_episodio(grupo, zona))
                grupo = [tramo]
        resultado.append(_episodio(grupo, zona))
    return resultado


def _episodio(tramos, zona):
    nivel = max((t["nivel"] for t in tramos), key=lambda n: f.NIVELES_AVISO[n])
    return {
        "zona": zona,
        "fenomeno": tramos[0]["fenomeno"],
        "nivel": nivel,
        "inicio": min(t["inicio"] for t in tramos),
        "fin": max(t["fin"] for t in tramos),
        "tramos": [
            {"nivel": t["nivel"], "inicio": t["inicio"], "fin": t["fin"], "descripcion": t["descripcion"],
             "probabilidad": t.get("probabilidad", "")}
            for t in tramos
        ],
    }


def _clave(episodio):
    return (f._normalizar(episodio["zona"]), f._normalizar(episodio["fenomeno"]))


def _se_solapan(a, b):
    return a["inicio"] <= b["fin"] + HUECO_MAXIMO and a["fin"] >= b["inicio"] - HUECO_MAXIMO


# --- Decisión (sin red: es lo que prueban los tests) ------------------------

def decidir(actuales, abiertos, ahora, consulta_ok=True):
    """Compara los episodios actuales de AEMET con los issues abiertos y
    devuelve la lista de acciones a realizar:
      ("crear", episodio)
      ("actualizar", numero, episodio, cambios)   # cambios: textos para el comentario
      ("sin_cambios", numero, episodio)           # solo si estaba marcado como ausente
      ("marcar_ausente", numero, estado)
      ("retirar", numero, estado)
      ("cerrar_terminado", numero)
    `abiertos` es una lista de (numero, estado) y `consulta_ok` indica si la
    consulta a AEMET funcionó: si no, no se da nada por retirado."""
    acciones = []
    emparejados = set()
    for episodio in actuales:
        candidatos = [
            (numero, estado) for numero, estado in abiertos
            if numero not in emparejados and _clave(estado) == _clave(episodio) and _se_solapan(estado, episodio)
        ]
        if not candidatos:
            acciones.append(("crear", episodio))
            continue
        numero, estado = candidatos[0]
        emparejados.add(numero)
        episodio = dict(episodio, telegram_id=estado.get("telegram_id"), contexto=estado.get("contexto"))
        cambios = describir_cambios(estado, episodio, ahora)
        if cambios:
            acciones.append(("actualizar", numero, episodio, cambios))
        elif estado.get("ausente_desde"):
            acciones.append(("sin_cambios", numero, episodio))

    for numero, estado in abiertos:
        if numero in emparejados or not consulta_ok:
            continue
        if estado["fin"] <= ahora:
            acciones.append(("cerrar_terminado", numero))
        elif not estado.get("ausente_desde"):
            acciones.append(("marcar_ausente", numero, estado))
        elif ahora - estado["ausente_desde"] >= ESPERA_RETIRADA:
            acciones.append(("retirar", numero, estado))
    return acciones


def describir_cambios(antes, despues, ahora=None):
    """Frases con lo que ha cambiado de un episodio, o lista vacía. Un
    cambio de la hora de inicio cuando el episodio ya había empezado (AEMET
    a veces reemite los avisos en vigor con otro inicio) no se notifica."""
    ahora = ahora or datetime.now(timezone.utc)
    cambios = []
    n_antes, n_despues = f.NIVELES_AVISO[antes["nivel"]], f.NIVELES_AVISO[despues["nivel"]]
    if n_despues > n_antes:
        cambios.append(f"⬆️ Sube a nivel **{despues['nivel']}** {COLORES[despues['nivel']]}")
    elif n_despues < n_antes:
        cambios.append(f"⬇️ Baja a nivel **{despues['nivel']}** {COLORES[despues['nivel']]}")
    ya_empezado = antes["inicio"] <= ahora and despues["inicio"] <= ahora
    if abs(despues["inicio"] - antes["inicio"]) >= CAMBIO_MINIMO and not ya_empezado:
        cambios.append(f"Ahora empieza el {f._momento_aviso(despues['inicio'])} (antes, {f._momento_aviso(antes['inicio'])})")
    if despues["fin"] - antes["fin"] >= CAMBIO_MINIMO:
        cambios.append(f"Se amplía hasta el {f._momento_aviso(despues['fin'])} (antes, {f._momento_aviso(antes['fin'])})")
    elif antes["fin"] - despues["fin"] >= CAMBIO_MINIMO:
        cambios.append(f"Se adelanta el fin al {f._momento_aviso(despues['fin'])} (antes, {f._momento_aviso(antes['fin'])})")
    if not cambios and _firma_tramos(antes, ahora) != _firma_tramos(despues, ahora):
        cambios.append("Cambian los tramos del aviso (ver el detalle abajo)")
    return cambios


def _firma_tramos(episodio, ahora):
    """Niveles y horas de los tramos (instantes, no texto; el inicio de un
    tramo ya empezado no cuenta, por lo mismo que en describir_cambios)."""
    return [
        (t["nivel"], None if t["inicio"] <= ahora else t["inicio"].timestamp(), t["fin"].timestamp())
        for t in episodio.get("tramos", [])
    ]


# --- Texto de los issues ----------------------------------------------------

def _hora(momento):
    return f"{momento.astimezone(f.ZONA_HORARIA):%H:%M}"


def _dia_largo(momento):
    local = momento.astimezone(f.ZONA_HORARIA)
    return f"{f.NOMBRES_DIA[local.weekday()]} {local.day} de {f.NOMBRES_MES[local.month]}"


def _franja(inicio, fin, dia_base=None):
    """«14:00 – 21:00» si empieza y acaba el día `dia_base` (o el mismo día);
    si no, con el día delante de cada hora."""
    mismo_dia = inicio.astimezone(f.ZONA_HORARIA).date() == fin.astimezone(f.ZONA_HORARIA).date()
    if mismo_dia and (dia_base is None or inicio.astimezone(f.ZONA_HORARIA).date() == dia_base):
        return f"{_hora(inicio)} – {_hora(fin)}"
    return f"{f._momento_aviso(inicio)} – {f._momento_aviso(fin)}"


def _dias(episodio):
    """«jueves 1 de octubre» o «del jueves 1 al viernes 2 de octubre»."""
    ini, fin = episodio["inicio"], episodio["fin"] - timedelta(minutes=1)
    if ini.astimezone(f.ZONA_HORARIA).date() == fin.astimezone(f.ZONA_HORARIA).date():
        return _dia_largo(ini)
    return f"del {_dia_largo(ini)} al {_dia_largo(fin)}"


def titulo(episodio):
    nivel = episodio["nivel"]
    return (
        f"{COLORES[nivel]} Aviso {nivel} por {episodio['fenomeno']} – {episodio['zona']} "
        f"({f._momento_aviso(episodio['inicio'])} a {f._momento_aviso(episodio['fin'])})"
    )


#: Recomendaciones básicas por fenómeno (resumen de las de Protección Civil):
#: (palabra del fenómeno, ya sin acentos ni mayúsculas, texto).
RECOMENDACIONES = [
    ("tormenta", "aléjate de zonas abiertas, árboles aislados y estructuras metálicas; ojo con el granizo, las rachas "
                 "fuertes y las crecidas repentinas de barrancos."),
    ("lluvia", "evita pasos subterráneos, sótanos, cauces y ramblas; no cruces calles ni vados inundados, ni a pie ni en "
               "coche, y no aparques junto a barrancos."),
    ("precipitacion", "evita pasos subterráneos, sótanos, cauces y ramblas; no cruces calles ni vados inundados, ni a pie "
                      "ni en coche."),
    ("costero", "no te acerques a escolleras, espigones ni paseos marítimos, y evita el baño y las actividades en el mar."),
    ("viento", "asegura toldos, macetas y objetos de balcones y terrazas; evita parques y zonas arboladas, y conduce con "
               "precaución, sobre todo con vehículos altos."),
    ("maxima", "bebe agua a menudo, evita el sol y el esfuerzo en las horas centrales y atiende a mayores, niños y "
               "personas con enfermedades crónicas."),
    ("minima", "abrígate por capas, protege las tuberías del frío y revisa estufas y calefacciones."),
    ("niebla", "reduce la velocidad, enciende las luces de cruce y aumenta la distancia de seguridad."),
    ("nieve", "evita viajar si no es necesario; si lo haces, lleva cadenas, depósito lleno y ropa de abrigo."),
    ("nevada", "evita viajar si no es necesario; si lo haces, lleva cadenas, depósito lleno y ropa de abrigo."),
]


def recomendacion(fenomeno):
    nombre = f._normalizar(fenomeno)
    texto = next((t for palabra, t in RECOMENDACIONES if palabra in nombre), None)
    return texto or "sigue las indicaciones de Protección Civil y consulta la evolución del aviso en aemet.es."


def _celda(texto):
    return " ".join((texto or "").split()).replace("|", "/")


def cuerpo(episodio, mencion=True, ausente_desde=None):
    """Descripción del issue (y del correo): tabla de tramos, el bloque de
    predicción, situación actual y contexto si lo hay (`episodio["contexto"]`,
    ver contexto.py), recomendaciones y enlaces. Al final, el estado oculto."""
    nivel = episodio["nivel"]
    lineas = []
    if mencion and AVISOS_NOTIFICAR_A:
        lineas.append(f"@{AVISOS_NOTIFICAR_A}\n")
    lineas.append(f"## {COLORES[nivel]} Aviso {nivel} por {episodio['fenomeno']} · {_dias(episodio)}\n")
    lineas.append(f"**{episodio['zona']}**\n")
    dia_base = episodio["inicio"].astimezone(f.ZONA_HORARIA).date()
    lineas.append("| | Cuándo | Qué se espera |")
    lineas.append("|---|---|---|")
    for tramo in episodio["tramos"]:
        destacado = tramo["nivel"] == nivel and len(episodio["tramos"]) > 1
        marca = "**" if destacado else ""
        que = _celda(tramo["descripcion"]) or "—"
        if tramo.get("probabilidad"):
            que += f" (probabilidad {_celda(tramo['probabilidad']).replace('%-', '–').replace('%', ' %')})"
        lineas.append(f"| {COLORES[tramo['nivel']]} {marca}{tramo['nivel'].capitalize()}{marca} "
                      f"| {marca}{_franja(tramo['inicio'], tramo['fin'], dia_base)}{marca} | {que} |")
    if episodio.get("contexto"):
        lineas.append("\n" + episodio["contexto"])
    lineas.append(f"\n**Recomendaciones:** {recomendacion(episodio['fenomeno'])}")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    enlaces = []
    if "/" in repo:
        usuario, nombre = repo.split("/", 1)
        enlaces.append(f"[Dashboard](https://{usuario}.github.io/{nombre}/)")
    enlaces.append("[Avisos en aemet.es](https://www.aemet.es/es/eltiempo/prediccion/avisos)")
    lineas.append("\n" + " · ".join(enlaces))
    lineas.append("\n_Aviso automático a partir de AEMET Meteoalerta. Ante un aviso rojo, sigue los canales oficiales "
                  "(AEMET, 112, ES-Alert)._")
    lineas.append(f"\n<!-- {MARCA_ESTADO} {json.dumps(_estado(episodio, ausente_desde), ensure_ascii=False)} -->")
    return "\n".join(lineas)


def _estado(episodio, ausente_desde=None):
    return {
        "zona": episodio["zona"], "fenomeno": episodio["fenomeno"], "nivel": episodio["nivel"],
        "inicio": episodio["inicio"].isoformat(), "fin": episodio["fin"].isoformat(),
        "tramos": [{"nivel": t["nivel"], "inicio": t["inicio"].isoformat(), "fin": t["fin"].isoformat(),
                    "descripcion": t["descripcion"], "probabilidad": t.get("probabilidad", "")}
                   for t in episodio.get("tramos", [])],
        "ausente_desde": ausente_desde.isoformat() if ausente_desde else None,
        "telegram_id": episodio.get("telegram_id"),
        # Bloque de predicción, situación actual y contexto (ver contexto.py),
        # para no perderlo al reescribir la descripción del issue.
        "contexto": (episodio.get("contexto") or "").replace("-->", "→") or None,
    }


def leer_estado(texto):
    """Estado guardado en la descripción de un issue, o None."""
    encontrado = re.search(rf"<!-- {MARCA_ESTADO} (.*?) -->", texto or "", re.S)
    if not encontrado:
        return None
    try:
        crudo = json.loads(encontrado.group(1))
        estado = dict(crudo)
        for campo in ("inicio", "fin"):
            estado[campo] = datetime.fromisoformat(crudo[campo])
        estado["ausente_desde"] = datetime.fromisoformat(crudo["ausente_desde"]) if crudo.get("ausente_desde") else None
        estado["tramos"] = [
            dict(t, inicio=datetime.fromisoformat(t["inicio"]), fin=datetime.fromisoformat(t["fin"]))
            for t in crudo.get("tramos", [])
        ]
        return estado
    except (ValueError, KeyError, TypeError):
        return None


# --- Texto de los mensajes de Telegram --------------------------------------

#: Encabezado del mensaje original cuando el aviso ya no está en vigor.
#: Página del dashboard a la que enlaza la firma de los mensajes.
URL_DASHBOARD = "https://ljd285.github.io/weather-dash/"
CIERRES_TELEGRAM = {"retirado": "🚫 <b>Aviso retirado por AEMET</b>", "terminado": "⌛ <b>Aviso finalizado</b>",
                    "sustituido": "🔄 <b>Aviso sustituido por uno posterior</b>"}
MAX_DESCRIPCION_TELEGRAM = 400
#: Emoji del fenómeno, según palabras de su nombre (ya sin acentos y en minúsculas).
EMOJIS_FENOMENO = [
    ("tormenta", "🌩️"), ("lluvia", "🌧️"), ("precipitacion", "🌧️"), ("viento", "💨"), ("costero", "🌊"),
    ("maxima", "🥵"), ("minima", "🥶"), ("nevada", "❄️"), ("nieve", "❄️"), ("niebla", "🌫️"),
    ("polvo", "🌫️"), ("incendio", "🔥"), ("aludes", "🏔️"),
]
EMOJI_FENOMENO_POR_DEFECTO = "⚠️"
URL_112CV = "https://www.112cv.gva.es/es/alertas-metereologicos"


def emoji_fenomeno(fenomeno):
    nombre = f._normalizar(fenomeno)
    return next((emoji for palabra, emoji in EMOJIS_FENOMENO if palabra in nombre), EMOJI_FENOMENO_POR_DEFECTO)


def _html(texto):
    return html.escape(texto or "", quote=False)


def texto_telegram(episodio, cierre=None, enlace_nuevo=None):
    """Mensaje HTML del aviso para el canal. `cierre`: "retirado", "terminado"
    o "sustituido" para marcar el mensaje cuando el aviso acaba o AEMET lo
    modifica (`enlace_nuevo`: enlace al mensaje que lo sustituye)."""
    nivel = episodio["nivel"]
    lineas = [
        f"{emoji_fenomeno(episodio['fenomeno'])} <b>{_html(episodio['fenomeno']).upper()}</b> "
        f"{COLORES[nivel]} <b>{nivel.upper()}</b> {COLORES[nivel]}",
        "",
        f"📍 {_html(episodio['zona'])}",
        f"🕑 {f._momento_aviso(episodio['inicio'])} → {f._momento_aviso(episodio['fin'])}",
        "",
    ]
    tramos = episodio.get("tramos", [])
    for tramo in tramos:
        descripcion = _html((tramo["descripcion"] or "")[:MAX_DESCRIPCION_TELEGRAM])
        if len(tramos) == 1:  # el encabezado ya dice el nivel y las horas
            lineas.append(descripcion)
        else:
            lineas.append(f"{COLORES[tramo['nivel']]} <b>{tramo['nivel'].capitalize()}</b>, {f._momento_aviso(tramo['inicio'])} → {f._momento_aviso(tramo['fin'])}"
                          + (f": {descripcion}" if descripcion else ""))
    lineas += ["", f'Fuente: <a href="https://www.aemet.es/es/eltiempo/prediccion/avisos">AEMET</a> · 🍊 <a href="{URL_DASHBOARD}">MeteoMaclet</a>',
               f'Alertas Generalitat: <a href="{URL_112CV}">112CV</a>']
    marca = [CIERRES_TELEGRAM[cierre]] if cierre else []
    if cierre == "sustituido" and enlace_nuevo:
        marca = [f'🔄 <b>Aviso sustituido por <a href="{enlace_nuevo}">uno posterior</a></b>']
    return "\n".join(marca + lineas)


def texto_respuesta_telegram():
    """Respuesta al mensaje original cuando AEMET retira el aviso."""
    return "✅ <b>AEMET ha retirado este aviso</b> antes de la hora prevista de fin."


def texto_telegram_actualizado(episodio, cambios, enlace_anterior=None):
    """Mensaje nuevo, completo, para un aviso que AEMET ha modificado: dice
    qué ha cambiado y enlaza al aviso anterior (al que además se responde)."""
    negrita = re.compile(r"\*\*(.+?)\*\*")
    lineas = ["🔄 <b>Aviso actualizado</b>"] + ["• " + negrita.sub(r"<b>\1</b>", _html(c)) for c in cambios]
    if enlace_anterior:
        lineas.append(f'↩️ Sustituye al <a href="{enlace_anterior}">aviso anterior</a>')
    else:
        lineas.append("↩️ Sustituye al aviso anterior")
    return "\n".join(lineas) + "\n\n" + texto_telegram(episodio)


# --- GitHub -------------------------------------------------------------------

class GitHub:
    def __init__(self, token, repo, simulacro=False):
        self.url = f"https://api.github.com/repos/{repo}"
        self.simulacro = simulacro
        self.cabeceras = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _pedir(self, metodo, ruta, **kwargs):
        if self.simulacro and metodo != "GET":
            print(f"[simulacro] {metodo} {ruta}: {json.dumps(kwargs.get('json', {}), ensure_ascii=False)[:300]}")
            return {}
        resp = requests.request(metodo, f"{self.url}{ruta}", headers=self.cabeceras, timeout=30, **kwargs)
        if metodo == "POST" and ruta == "/labels" and resp.status_code == 422:
            return {}  # la etiqueta ya existe
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    def asegurar_etiqueta(self):
        self._pedir("POST", "/labels", json={"name": ETIQUETA, "color": "FF9800", "description": "Aviso meteorológico de AEMET"})

    def abiertos(self):
        issues = self._pedir("GET", "/issues", params={"labels": ETIQUETA, "state": "open", "per_page": 100})
        return [(i["number"], estado) for i in issues if "pull_request" not in i and (estado := leer_estado(i.get("body")))]

    def crear(self, titulo_issue, cuerpo_issue):
        return self._pedir("POST", "/issues", json={"title": titulo_issue, "body": cuerpo_issue, "labels": [ETIQUETA]})

    def comentar(self, numero, texto):
        return self._pedir("POST", f"/issues/{numero}/comments", json={"body": texto})

    def editar(self, numero, **campos):
        return self._pedir("PATCH", f"/issues/{numero}", json=campos)


def _telegram(telegram, funcion, *args, **kwargs):
    """Llama a Telegram sin que un fallo suyo detenga los issues ni el correo."""
    if telegram is None:
        return None
    try:
        return funcion(*args, **kwargs)
    except Exception as exc:
        print(f"Aviso: Telegram falló: {exc}")
        return None


def publicar_en_telegram(telegram, github, numero, episodio):
    """Publica el aviso en el canal y guarda el id del mensaje en el issue."""
    telegram_id = _telegram(telegram, telegram.enviar, texto_telegram(episodio)) if telegram else None
    if telegram_id and numero:
        github.editar(numero, body=cuerpo(dict(episodio, telegram_id=telegram_id)))
    return telegram_id


def republicar_telegram(abiertos, acciones, github, telegram):
    """Borra del canal el mensaje de cada aviso abierto y lo publica de nuevo
    (AVISOS_REPUBLICAR_TELEGRAM=1): sirve para aplicar un formato nuevo a lo
    ya publicado. Si no se puede borrar un mensaje, se deja como está."""
    if telegram is None:
        return
    tratados = {a[1] for a in acciones if a[0] != "crear"}
    for numero, estado in abiertos:
        if numero in tratados or not estado.get("telegram_id") or estado.get("ausente_desde"):
            continue
        try:
            telegram.borrar(estado["telegram_id"])
        except Exception as exc:
            print(f"Aviso: no se pudo borrar el mensaje del aviso #{numero}: {exc}")
            continue
        if publicar_en_telegram(telegram, github, numero, dict(estado, telegram_id=None)):
            print(f"Aviso #{numero} republicado en Telegram.")


def _con_contexto(episodio, preparar):
    """El episodio con el bloque de predicción, situación actual y contexto
    (contexto.py) recién calculado; si no se puede, conserva el anterior."""
    if preparar is None:
        return episodio
    bloque = preparar(episodio)
    return dict(episodio, contexto=bloque) if bloque else episodio


def aplicar(acciones, github, ahora, telegram=None, estados=None, preparar=None):
    """`telegram`: cliente de publicar_telegram (o None). `estados`: {numero: estado}
    de los issues abiertos, para marcar en el canal los avisos que terminan.
    `preparar`: función que da el bloque de contexto meteorológico de un
    episodio para el correo (contexto.preparar_contexto), o None."""
    mencion = f"@{AVISOS_NOTIFICAR_A} " if AVISOS_NOTIFICAR_A else ""
    estados = estados or {}
    for accion in acciones:
        tipo = accion[0]
        if tipo == "crear":
            accion = ("crear", _con_contexto(accion[1], preparar))
        elif tipo == "actualizar":
            accion = ("actualizar", accion[1], _con_contexto(accion[2], preparar), accion[3])
        if tipo == "crear":
            episodio = accion[1]
            issue = github.crear(titulo(episodio), cuerpo(episodio))
            publicar_en_telegram(telegram, github, (issue or {}).get("number"), episodio)
            print(f"Aviso nuevo notificado: {titulo(episodio)}")
        elif tipo == "actualizar":
            _, numero, episodio, cambios = accion
            telegram_id = episodio.get("telegram_id")
            if telegram_id:
                # Mensaje nuevo y completo, en respuesta al anterior. El anterior no
                # se toca; los cierres posteriores actúan sobre el nuevo.
                enlace = _telegram(telegram, telegram.enlace_mensaje, telegram_id)
                nuevo = _telegram(telegram, telegram.enviar, texto_telegram_actualizado(episodio, cambios, enlace),
                                  responder_a=telegram_id)
                if nuevo:
                    anterior = estados.get(numero)
                    if anterior:  # edición silenciosa: el anterior queda marcado como sustituido
                        _telegram(telegram, telegram.editar, telegram_id, texto_telegram(
                            anterior, cierre="sustituido", enlace_nuevo=_telegram(telegram, telegram.enlace_mensaje, nuevo)))
                    episodio = dict(episodio, telegram_id=nuevo)
            elif telegram:  # el aviso no llegó a publicarse: se publica ya actualizado
                telegram_id = _telegram(telegram, telegram.enviar, texto_telegram(episodio))
                episodio = dict(episodio, telegram_id=telegram_id)
            github.comentar(numero, mencion + "**Actualización del aviso:**\n\n" + "\n".join(f"- {c}" for c in cambios))
            github.editar(numero, title=titulo(episodio), body=cuerpo(episodio))
            print(f"Aviso #{numero} actualizado: {'; '.join(cambios)}")
        elif tipo == "sin_cambios":
            _, numero, episodio = accion
            github.editar(numero, body=cuerpo(episodio))  # vuelve a aparecer: se quita la marca de ausencia
        elif tipo == "marcar_ausente":
            _, numero, estado = accion
            github.editar(numero, body=cuerpo(estado, ausente_desde=ahora))
            print(f"Aviso #{numero} no aparece en AEMET; se confirmará en la próxima comprobación.")
        elif tipo == "retirar":
            _, numero, estado = accion
            if estado.get("telegram_id"):
                _telegram(telegram, telegram.editar, estado["telegram_id"], texto_telegram(estado, cierre="retirado"))
                _telegram(telegram, telegram.enviar, texto_respuesta_telegram(), responder_a=estado["telegram_id"])
            github.comentar(numero, mencion + "✅ **AEMET ha retirado este aviso** antes de la hora prevista de fin.")
            github.editar(numero, state="closed", state_reason="not_planned")
            print(f"Aviso #{numero} retirado por AEMET: cerrado.")
        elif tipo == "cerrar_terminado":
            estado = estados.get(accion[1]) or {}
            if estado.get("telegram_id"):  # edición silenciosa: sin notificación
                _telegram(telegram, telegram.editar, estado["telegram_id"], texto_telegram(estado, cierre="terminado"))
            github.editar(accion[1], state="closed", state_reason="completed")
            print(f"Aviso #{accion[1]} terminado: cerrado.")


def reintentar_telegram(abiertos, acciones, github, telegram, ahora):
    """Publica en el canal los avisos en vigor que aún no están (porque
    Telegram falló al crearlos, o son anteriores a esta función)."""
    if telegram is None:
        return
    tratados = {a[1] for a in acciones if a[0] != "crear"}
    for numero, estado in abiertos:
        if numero in tratados or estado.get("telegram_id") or estado.get("ausente_desde") or estado["fin"] <= ahora:
            continue
        if publicar_en_telegram(telegram, github, numero, estado):
            print(f"Aviso #{numero} publicado en Telegram.")


#: Acciones que cambian los avisos que muestra el dashboard: tras ellas se
#: pide una actualización del dashboard sin esperar a la hora siguiente.
ACCIONES_QUE_CAMBIAN_EL_DASHBOARD = {"crear", "actualizar", "retirar", "cerrar_terminado"}


def hay_que_actualizar_dashboard(acciones):
    return any(accion[0] in ACCIONES_QUE_CAMBIAN_EL_DASHBOARD for accion in acciones)


def main():
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    simulacro = os.environ.get("AVISOS_SIMULACRO") == "1"
    if not os.environ.get("AEMET_API_KEY") or not repo or not (token or simulacro):
        sys.exit("ERROR: faltan AEMET_API_KEY, GITHUB_REPOSITORY o GITHUB_TOKEN.")

    ahora = datetime.now(timezone.utc)
    zonas = sorted({(e["area_avisos"], e["zona_avisos"]) for e in STATIONS if e.get("area_avisos") and e.get("zona_avisos")})
    actuales, consulta_ok, por_area = [], True, {}
    for area, zona in zonas:
        try:
            if area not in por_area:
                por_area[area], fuente = f.obtener_avisos_con_reserva(area)
                if fuente != "AEMET":
                    print(f"Avisos del área {area} tomados de {fuente}, porque AEMET OpenData no respondió.")
            actuales.extend(episodios(f.avisos_para_zona(por_area[area], zona, ahora), zona))
        except Exception as exc:
            consulta_ok = False
            print(f"Aviso: no se pudieron consultar los avisos del área {area}: {exc}")

    github = GitHub(token, repo, simulacro)
    github.asegurar_etiqueta()
    telegram = Telegram.desde_entorno(simulacro)
    abiertos = github.abiertos()
    acciones = decidir(actuales, abiertos, ahora, consulta_ok)
    print(f"{len(actuales)} episodio(s) de aviso vigentes; {len(acciones)} acción(es).")
    aplicar(acciones, github, ahora, telegram, dict(abiertos), preparar=contexto.preparar_contexto)
    if os.environ.get("AVISOS_REPUBLICAR_TELEGRAM") == "1":
        republicar_telegram(abiertos, acciones, github, telegram)
    reintentar_telegram(abiertos, acciones, github, telegram, ahora)
    # El workflow lee esta salida y, si hay cambios, lanza la actualización del dashboard.
    salida = os.environ.get("GITHUB_OUTPUT")
    if salida:
        with open(salida, "a", encoding="utf-8") as fichero:
            fichero.write(f"actualizar_dashboard={'true' if hay_que_actualizar_dashboard(acciones) else 'false'}\n")


if __name__ == "__main__":
    main()

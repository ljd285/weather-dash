# MeteoMaclet

El tiempo en Valencia en una página: lo que marca ahora, lo que viene y cómo va el año, con datos de AEMET OpenData y Puertos del Estado.

La página se divide en tres secciones, cada una con su color y a las que se salta desde la barra fija de arriba:

- **Ahora** (verde azulado): lo medido en este momento por la estación y la boya.
- **Próximos días** (azul): la predicción de AEMET. En los gráficos, las líneas discontinuas son previsión.
- **Histórico y clima** (marrón): los datos diarios validados, la comparación con lo normal y los récords.

Cada sección dice de dónde salen sus datos y resume lo esencial en una línea (p. ej. «entre 19° y 31° · lluvia probable el sábado»). Contenido, para una o varias estaciones (por defecto Valencia y el aeropuerto):

- **Avisos**: avisos meteorológicos de AEMET (Meteoalerta) en vigor o próximos para la zona de la estación. Arriba, una línea de tiempo con una fila por fenómeno y una barra por aviso (del color de su nivel) sobre las horas de los días con aviso, con «ahora» marcado y lo ya pasado rayado; debajo, la lista por días, con lo que le queda a cada aviso en vigor («quedan 9 h») o cuándo empieza («empieza en 19 h»). Si AEMET OpenData no responde, los avisos (los mismos de AEMET) se toman de **MeteoAlarm**, la red europea de avisos, y el recuadro lo indica («vía MeteoAlarm»); el bot de avisos hace lo mismo.
- **Ahora**: última observación de la estación (temperatura, viento, humedad, precipitación), agrupada en «Aire» y «Mar».
- **Predicción**: tarjetas de los 7 días con cielo, máxima y mínima, probabilidad de lluvia, viento e índice UV (con el color de su categoría de la OMS; AEMET solo lo da para los primeros días).
- **Histórico**: temperatura (sobre la banda de valores normales), precipitación, viento y humedad de los últimos 90 días.
- **Comparación con lo normal**: el último mes completo frente a los valores normales de la estación (el periodo de referencia se lee de los metadatos de AEMET), clasificado como hace AEMET (frío/normal/cálido, seco/normal/húmedo…).
- **Días señalados** del último mes completo (días de calor, noches tropicales y tórridas, días de lluvia, rachas fuertes…) junto a lo normal.
- **Nombre propio del viento** en Valencia (Tramuntana, Gregal, Llevant, Xaloc, Migjorn, Llebeig, Ponent, Mestral), en valenciano y con el castellano al pasar el ratón: en la observación actual, las tarjetas de predicción, la tabla de 7 días, el gráfico de 72 horas y el correo de avisos. El **Garbí** es la brisa marina (flojo, del E o SE, tardes de abril a octubre) y el **Ponent** con calor lleva «calor seco de tierra». Viento en calma, como AEMET: «Calma».
- **Viento**: dirección y racha en la observación actual, y rosa de los vientos con la dirección de la racha máxima de cada día.
- **Cada día frente a lo normal**: heatmap de los últimos 12 meses (una fila por mes, una columna por día y el resumen del mes a la derecha) para la máxima, la mínima o la lluvia. Una casilla cambia entre «frente a lo normal» (por defecto) y el valor en sí. Frente a lo normal, en temperatura el color dice dónde queda el día entre los de su época (±7 días) en 1991–2020 en la estación (del percentil 40 al 60 es «normal», y por debajo del 10 o desde el 90, «muy frío» o «muy cálido») y el mes, cuánto se desvió de media; en lluvia, si fue poca o mucha para lo que suele caer cuando llueve en esas fechas, y el mes, qué % de su lluvia normal recogió. En valor, la temperatura (con la escala de las tarjetas) o la lluvia, y la media o el total del mes. Un punto marca los días que superaron todo lo registrado en esas fechas en 1991–2020 y una ★ los que batieron o igualaron el récord del mes en la estación. Unos botones resaltan los días de 35 y 40 °C y las noches tropicales (≥ 20 °C) y tórridas (≥ 25 °C), con su recuento del último año frente a la media de 1991–2020. Necesita la **climatología diaria**, que se descarga una sola vez: pestaña **Actions** → "Descargar climatología diaria" → **Run workflow** (unas 60 peticiones a AEMET por estación; si se corta, al relanzarlo sigue por donde iba). Se guarda en `data/serie_1991_2020_<idema>.csv`.
- **Año hidrológico**: lluvia acumulada desde el 1 de octubre frente a la acumulada normal a la misma fecha.
- **Lluvia intensa**: intensidad máxima diaria (mm/h) con los umbrales de AEMET de lluvia fuerte, muy fuerte y torrencial.
- **Presión y horas de sol**: evolución diaria frente a sus valores normales.
- **Confort**: sensación térmica y punto de rocío en la observación actual.
- **Próximas 72 horas según los modelos**: temperatura por horas de ECMWF, ICON, Météo-France (AROME en las primeras horas) y GFS en líneas, y la lluvia como un mapa con una fila por modelo y cada hora coloreada por su cantidad (o, con la casilla «Lluvia en líneas», una línea por modelo), para ver si coinciden en cuándo llega y cuándo se va. De Open-Meteo, en una petición aparte de la diaria.
- **Comparar modelos**: la predicción de AEMET junto a la de los modelos de otros servicios meteorológicos públicos (ECMWF, ICON del DWD alemán, Météo-France y GFS de la NOAA), descargados de Open-Meteo (gratis, sin clave) para el punto de la estación. Una frase dice qué días coinciden y en qué difieren los demás; una tabla da la máxima, la mínima y la lluvia de cada modelo con una etiqueta de acuerdo por día (coinciden / alguna duda / hay dudas); y un gráfico de abanico sombrea la franja entre el modelo más alto y el más bajo, con la lluvia de cada uno debajo.
- **¿Cuánto aciertan?**: cada día se guarda lo que prevén AEMET y los modelos para los 6 días siguientes (`data/previsiones_<idema>.csv`, la primera previsión de cada día) y se compara con lo que mide la estación. Un resumen de los últimos 30 días da, para la previsión hecha 1, 3 o 5 días antes, el error medio de la máxima y la mínima (y si tiende a pasarse o quedarse corta), el % de aciertos de lluvia sí/no (AEMET «dice sí» con ≥ 50 % de probabilidad; los modelos, con ≥ 1 mm; llovió = ≥ 1 mm) y cómo crece el error con la antelación; y la última semana, día a día, con la previsión de la víspera. Empieza a contar el día en que se activa.
  - **Modelo propio**: una fila más en la tabla, con una previsión de máxima y mínima que sale de ECMWF, ICON, Météo-France y GFS ponderados según lo bien que ha acertado cada uno en la estación (`modelo_propio.py`). Es una regresión ridge sobre su media, con la antelación como dato, que corrige también el sesgo de cada modelo. Se reentrena en cada ejecución con `data/previsiones_historicas_<idema>.csv` (previsiones pasadas de los modelos, desde que hay datos validados de AEMET) y con el archivo diario, frente a lo que midió la estación. No predice lluvia (hay muy pocos días lluviosos para aprender nada fiable), y a más antelación usa los modelos que den previsión ese día. Su evaluación con validación temporal está en `data/evaluacion_modelo.md`.
  - El workflow **«Evaluar modelo propio»** (Actions → Run workflow; también se ejecuta solo cada domingo) descarga de Open-Meteo (API Previous Runs) las previsiones pasadas de los modelos, solo lo que falta, y vuelve a evaluar el modelo. La ejecución semanal mantiene al día este CSV: el archivo diario solo guarda unos meses y, sin ella, el modelo dejaría de ver los días intermedios.
- **Evolución (últimas 72 horas)**, en «Ahora - Datos»: lo que va registrando la estación hora a hora (temperatura con la máxima y la mínima de cada hora, lluvia de cada hora y acumulada, viento medio y racha, humedad) y, debajo, la temperatura del agua y el oleaje de la boya.
- **Récords de la estación** para el mes en curso (máxima, mínima y lluvia en un día), con una etiqueta en el día de la predicción que podría batirlos (o rozarlos) y una nota cuando un día reciente lo hizo.
- **Mar**: temperatura del agua y oleaje (altura significativa, periodo y dirección) medidos por la **Boya de Valencia de Puertos del Estado**, con gráficos de las últimas 72 horas. Si la boya no da temperatura, se usa la del modelo de Copernicus (Open-Meteo). Se configura con los campos `boya` y `mar` de `config.py`.
- **Días provisionales**: los últimos días, que AEMET aún no ha validado, se calculan con las observaciones horarias y se muestran con línea de puntos.
- **Descarga de datos** en CSV (punto y coma y coma decimal, para Excel en español) y **enlace directo a cada estación** (`…/#valencia-aeropuerto`).

Todo se ejecuta en la nube (GitHub Actions), sin instalar nada en tu ordenador.
Se puede prototipar antes en Google Colab si quieres ver los datos sin montar aún la automatización.

## 0. Requisito: clave de AEMET OpenData

1. Ve a <https://opendata.aemet.es/centrodedescargas/altaUsuario> y pide una clave (API key) gratuita con tu email.
2. Te llegará un enlace por correo para activarla. El resultado es un token largo tipo JWT: guárdalo, lo necesitarás en el paso 3.

## 1. Probar los datos en Google Colab (opcional, recomendado la primera vez)

No hace falta instalar nada, solo un navegador:

1. Abre <https://colab.research.google.com> y crea un notebook nuevo.
2. En la primera celda:
   ```python
   !pip install requests pandas plotly -q
   ```
3. Sube (o pega el contenido de) `config.py` y `fetch_weather_dash.py` a los archivos del notebook (icono de carpeta a la izquierda → subir), o copia el código de `fetch_weather_dash.py` directamente en celdas.
4. En otra celda, define tu clave (mejor con un "Secret" de Colab — icono de llave a la izquierda — que como texto plano):
   ```python
   import os
   os.environ["AEMET_API_KEY"] = "tu_clave_aqui"
   ```
5. Ejecuta:
   ```python
   !python fetch_weather_dash.py
   ```
6. Para verlo dentro del propio notebook:
   ```python
   from IPython.display import IFrame
   IFrame("docs/index.html", width=900, height=700)
   ```

Esto te sirve para comprobar que la clave funciona y que los datos de Valencia se descargan bien, antes de automatizar nada.

## 2. Subir el proyecto a GitHub

1. Crea un repositorio nuevo en GitHub (público o privado, ambos funcionan con GitHub Pages, aunque con un repo privado necesitas GitHub Pro/Team/Enterprise para publicar Pages).
2. Sube todos los archivos de esta carpeta (`config.py`, `fetch_weather_dash.py`, `requirements.txt`, `README.md` y la carpeta `.github/workflows/`) al repositorio. Puedes hacerlo desde la web de GitHub arrastrando los archivos ("Add file → Upload files"), sin usar la terminal.

## 3. Guardar la clave de AEMET como secreto

1. En el repositorio: **Settings → Secrets and variables → Actions → New repository secret**.
2. Nombre: `AEMET_API_KEY`. Valor: tu clave de AEMET. Guardar.

(El workflow la usa como variable de entorno; nunca queda escrita en el código ni es visible en los logs.)

## 4. Activar GitHub Pages

1. **Settings → Pages**.
2. En "Build and deployment" → Source: **Deploy from a branch**.
3. Branch: `gh-pages` (la crea automáticamente la primera vez que se ejecute el workflow) → carpeta `/ (root)`.
4. Guarda. Tu dashboard quedará accesible en `https://<tu-usuario>.github.io/<tu-repo>/`.

## 5. Ejecutar el workflow

- Se ejecuta solo, cada hora en el minuto 50 (lo puedes cambiar editando el `cron` en `.github/workflows/update_dashboard.yml`). Ojo: GitHub puede retrasar o saltarse estas ejecuciones programadas durante horas; para que sean puntuales, ver el apartado 8.
- Para probarlo ya, sin esperar: pestaña **Actions** del repo → "Actualizar dashboard AEMET" → **Run workflow**.
- Si falla, la pestaña Actions muestra el log paso a paso (útil para ver si el error viene de la clave, de un límite de peticiones, etc.).

## 6. Extender a más estaciones en el futuro

Edita `config.py` y añade otra entrada a la lista `STATIONS`, por ejemplo:

```python
{
    "nombre": "Madrid",
    "idema": None,
    "idema_tiempo_real": None,
    "busqueda_nombre": "MADRID, RETIRO",
    "municipio": "28079",
    "lat": 40.4117,
    "lon": -3.6805,
    "area_avisos": "72",
    "zona_avisos": "Metropolitana y Henares",
},
```

- `busqueda_nombre` es un texto que debe aparecer en el nombre oficial de la estación climatológica (el script lo busca solo, no hace falta el código IDEMA a mano).
- `area_avisos` y `zona_avisos` indican de qué comunidad autónoma y de qué zona de aviso se muestran los avisos (la lista de códigos está en `config.py`; el nombre de la zona se ve en el mapa de <https://www.aemet.es/es/eltiempo/prediccion/avisos>). Si se dejan en `None`, no se muestran avisos.
- `municipio` es el código INE de 5 dígitos que usa AEMET para la predicción por municipios: se ve en la URL de `aemet.es/es/eltiempo/prediccion/municipios/...-id<codigo>` buscando la localidad en <https://www.aemet.es/es/eltiempo/prediccion/municipios>.

El script genera un bloque de gráficos por cada estación de la lista, todos en el mismo `docs/index.html`.

## 7. Avisos por email

El workflow **Notificar avisos AEMET** (`.github/workflows/avisos.yml`) revisa cada 15 minutos los avisos de AEMET de las zonas de `config.py`. No hace falta configurar nada más que la clave de AEMET que ya usa el dashboard:

- Cada episodio de aviso (una zona y un fenómeno) abre un **issue** con la etiqueta `aviso-aemet` que menciona al usuario de `AVISOS_NOTIFICAR_A`, y **GitHub le envía un correo**. Los tramos del mismo episodio (p. ej. amarillo y luego naranja) van en el mismo issue.
- Si el aviso sube o baja de nivel o cambian sus horas, se añade un comentario (otro correo). Si AEMET lo retira antes de tiempo, se comenta y se cierra. Cuando termina a su hora, se cierra sin comentario (GitHub puede enviar igualmente un breve correo de "Closed").
- El correo explica el aviso: una tabla con sus tramos (nivel, horas, qué se espera y probabilidad), lo que da la predicción por horas de AEMET para esas horas, cómo está ahora la estación, una comparación con lo normal y los récords («para hacerse una idea») y recomendaciones según el fenómeno (`contexto.py`). Lo que no se pueda obtener en ese momento se omite.
- Cuando aparece, cambia o termina un aviso, el workflow lanza también la actualización del dashboard, para que la página lo muestre al momento sin esperar a su ejecución de cada hora.
- El nivel mínimo se elige con `AVISOS_NIVEL_MINIMO` en `config.py` (`"amarillo"`, `"naranja"` o `"rojo"`).
- Para que lleguen los correos, en <https://github.com/settings/notifications> debe estar activado el correo para "Participating, @mentions and custom".
- Para probarlo sin tocar GitHub: `AVISOS_SIMULACRO=1 python avisos_notificar.py` (con `AEMET_API_KEY` y `GITHUB_REPOSITORY` definidos).

Es un complemento, no un sistema de emergencias: puede retrasarse o fallar (GitHub, AEMET, el correo). Ante avisos rojos, sigue los canales oficiales (AEMET, 112, ES-Alert).

## 7b. Avisos en un canal público de Telegram

Además del correo, el mismo workflow puede publicar los avisos en un **canal de Telegram** (gratis, con notificación push al móvil de quien se suscriba). Se publican todos los niveles que permita `AVISOS_NIVEL_MINIMO`. Si no configuras los secretos de abajo, no se publica nada y todo lo demás funciona igual.

**Alta (una sola vez):**

1. En Telegram, habla con **@BotFather**, envía `/newbot`, elige nombre y un usuario que acabe en `bot`. Te da un **token** (`123456:ABC…`): es un secreto, quien lo tenga puede publicar como tu bot.
2. Crea un **canal público** (Nuevo canal → Público) con un enlace, p. ej. `t.me/AvisosMeteoVLC`. En *Administradores*, añade el bot con permiso para **publicar mensajes**.
3. En el repositorio: *Settings → Secrets and variables → Actions → New repository secret*:
   - `TELEGRAM_BOT_TOKEN`: el token de BotFather.
   - `TELEGRAM_CHAT_ID`: el canal con arroba, p. ej. `@AvisosMeteoVLC`.
4. En la descripción del canal conviene poner que es un complemento y no un sistema de emergencias (ver abajo).

**Cómo se publica:**

- Cada episodio de aviso es **un mensaje** con un titular «🌧️ LLUVIAS 🟠 NARANJA 🟠» (emoji del fenómeno, fenómeno y nivel en mayúsculas y negrita, con el círculo de color del nivel), la zona, las horas, la descripción y, al final, «Fuente: AEMET · MeteoMaclet» y «Alertas Generalitat: 112CV», con sus enlaces. Entre el titular y el resto hay una línea en blanco.
- Si AEMET modifica el aviso, se publica un **mensaje nuevo y completo** («🔄 Aviso actualizado», con lo que ha cambiado y el aviso entero), en respuesta al anterior y con un enlace a él. El mensaje anterior se marca, sin notificar, como «🔄 Aviso sustituido por uno posterior» (con enlace al nuevo).
- Si AEMET lo retira, el último mensaje del aviso se marca como retirado y se responde. Cuando termina a su hora, se marca como finalizado, sin notificar.
- El id del mensaje se guarda en el estado oculto del issue, sin ficheros aparte. Si Telegram falla, los issues y el correo no se ven afectados y el aviso se publica en la siguiente ejecución.
- Para aplicar un formato nuevo a los avisos ya publicados: *Actions → Notificar avisos AEMET → Run workflow* con la casilla **Borrar y volver a publicar en Telegram** marcada. Borra el mensaje de cada aviso abierto y lo publica de nuevo.
- Probar sin publicar: `AVISOS_SIMULACRO=1 python avisos_notificar.py` muestra lo que enviaría.
- Los avisos en vigor cuando actives Telegram por primera vez se publican en la siguiente ejecución.

## 8. Actualizaciones puntuales con cron-job.org (recomendado)

Las ejecuciones programadas de GitHub (`schedule`) son «lo mejor que se pueda»: con GitHub cargado se retrasan o se saltan, a veces durante horas. Para que el dashboard se actualice cada hora y los avisos se revisen cada 15 minutos de verdad, un servicio externo gratuito, [cron-job.org](https://cron-job.org), pide a GitHub que lance los workflows a su hora (evento `workflow_dispatch`, que no sufre esos retrasos). Las programaciones de GitHub se dejan como respaldo: si coinciden dos ejecuciones, la segunda espera a la primera (`concurrency`) y no se duplica nada.

### 8.1. Token de GitHub (solo para lanzar workflows de este repositorio)

1. <https://github.com/settings/personal-access-tokens/new> (Settings → Developer settings → Personal access tokens → *Fine-grained tokens* → *Generate new token*).
2. **Token name**: `cron-job weather-dash`. **Expiration**: la que quieras (p. ej. 1 año; apúntate renovarlo, porque al caducar las llamadas fallarán con 401).
3. **Repository access**: *Only select repositories* → `weather-dash`.
4. **Permissions** → *Repository permissions* → **Actions: Read and write** (lo demás, sin acceso; *Metadata: Read* se añade solo).
5. *Generate token* y copia el valor (`github_pat_…`): solo se muestra una vez. No lo subas al repositorio ni lo compartas.

### 8.2. Las dos tareas en cron-job.org

Date de alta en <https://console.cron-job.org/signup>, y en *Settings* pon la zona horaria que prefieras (da igual para estas tareas). Después, *Cronjobs* → *Create cronjob*, dos veces:

| | Tarea 1: dashboard | Tarea 2: avisos |
|---|---|---|
| **Title** | MeteoMaclet – dashboard | MeteoMaclet – avisos |
| **URL** | `https://api.github.com/repos/ljd285/weather-dash/actions/workflows/update_dashboard.yml/dispatches` | `https://api.github.com/repos/ljd285/weather-dash/actions/workflows/avisos.yml/dispatches` |
| **Execution schedule** | *Custom* → minutos `50`, todas las horas, días, meses y días de la semana | *Custom* → minutos `3, 18, 33, 48`, todas las horas, días, meses y días de la semana |

En la pestaña **Advanced** de cada una:

- **Request method**: `POST`
- **Request headers** (cuatro, con *Add header*):

  | Key | Value |
  |---|---|
  | `Accept` | `application/vnd.github+json` |
  | `Authorization` | `Bearer github_pat_…` (tu token, precedido de `Bearer` y un espacio) |
  | `X-GitHub-Api-Version` | `2022-11-28` |
  | `Content-Type` | `application/json` |

- **Request body**: `{"ref":"main"}`
- **Timeout**: el que venga por defecto sirve (GitHub responde al instante).
- En **Notifications**, activa el aviso *if execution fails* para enterarte si el token caduca.

Guarda y pulsa *Test run*: la respuesta correcta es **`204 No Content`** (y en la pestaña *Actions* de GitHub aparece una ejecución nueva con el evento `workflow_dispatch`). Si sale `401`, el token está mal copiado o caducado; `403`, le falta el permiso *Actions: Read and write*; `404`, la URL o el acceso al repositorio no son correctos; `422`, falta el cuerpo `{"ref":"main"}`.

Minutos de GitHub Actions: en un repositorio público son gratis e ilimitados. En uno privado, estas ejecuciones (~1 min cada una) gastan cuota del plan gratuito (2.000 min/mes): 24 del dashboard + 96 de avisos al día superan esa cuota, así que en ese caso conviene espaciar los avisos (p. ej. cada 30 minutos).

## Notas técnicas

- AEMET limita cada consulta de histórico a un máximo de ~1 año; el script trocea automáticamente el rango si algún día pides más de 90 días.
- AEMET tiene un límite de peticiones por minuto; si ves errores HTTP 429 el script reintenta automáticamente con una pequeña espera.
- Los datos climatológicos diarios (histórico) y la predicción por municipios son dos APIs distintas de AEMET; por eso la estación (`idema`) y el municipio (`municipio`) se configuran por separado, aunque sea la misma ciudad.
- Para la lluvia del año hidrológico, el histórico se descarga desde el 1 de octubre (aunque los gráficos solo muestran los últimos `DIAS_HISTORICO` días). La primera ejecución tras este cambio descarga esos meses de una vez; las siguientes solo piden los días nuevos.
- El histórico diario se guarda en `data/historico_<idema>.json` (y los normales en `data/normales_<idema>.json`), que el workflow sube al repositorio. En cada ejecución solo se piden a AEMET los días que falten en la ventana, incluidos los huecos que hubieran quedado de descargas anteriores.
- Los récords se guardan en `data/extremos_<idema>.json` y se renuevan cada 30 días. El periodo de referencia de los normales se lee una vez de los metadatos de AEMET y se guarda en `data/normales_<idema>_metadatos.json`.
- La última predicción y la última observación descargadas con éxito se guardan en `data/ultimo/` (fuera del repositorio; el workflow las conserva con `actions/cache`). Si AEMET falla en una ejecución, la página muestra esas copias con un aviso de su antigüedad en vez de quedarse vacía.
- Los datos de la boya salen del servicio que usa la web de Portus (`poem.puertos.es/portus/StationData`), que no está documentado como API pública: si deja de responder, el dashboard sigue funcionando con la última copia buena y, después, con el modelo. Solo se usan los valores que Puertos del Estado marca como buenos (calidad 1). Fuente: Puertos del Estado.
- Las versiones de `requirements.txt` están fijadas y la página carga la versión de plotly.js que corresponde al paquete de Python instalado. Al actualizar Plotly, comprueba que los gráficos se siguen viendo bien.

## Estructura del código

- `fetch_weather_dash.py`: descarga los datos de AEMET, los procesa y genera `docs/index.html`.
- `templates/`: la página (`pagina.html`), sus estilos (`estilos.css`) y su JavaScript (`app.js`). Los huecos que rellena el script se escriben `${nombre}`; un `$` literal se escribe `$$`.
- `config.py`: estaciones y opciones.
- `tests/`: pruebas automáticas con datos de ejemplo (no llaman a AEMET). Se ejecutan con `pip install -r requirements.txt -r requirements-dev.txt` y `pytest`; el workflow `pruebas.yml` las pasa, junto con `ruff`, en cada cambio.

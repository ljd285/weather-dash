# Evaluación del modelo propio

Error medio absoluto (MAE, °C) y sesgo fuera de muestra: cada mes se predice entrenando solo con los anteriores.

## Valencia (8416)

2025-09-15 → 2026-12-15, 2742 previsiones comparadas con lo medido.

### Cuatro modelos · Máxima (n = 1230)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  1    |    0.13 |
| ICON                     |  1.15 |   -0.77 |
| Media corregida de sesgo |  1.2  |    0.16 |
| Media simple             |  1.24 |   -0.62 |
| Météo-France             |  1.48 |   -0.6  |
| GFS                      |  1.61 |   -1.2  |
| ECMWF                    |  1.91 |    0.1  |

### Cuatro modelos · Mínima (n = 1230)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.76 |    0    |
| Media corregida de sesgo |  0.8  |    0.04 |
| Media simple             |  0.93 |   -0.52 |
| ICON                     |  0.99 |   -0.4  |
| Météo-France             |  1.23 |   -0.1  |
| GFS                      |  1.25 |   -0.28 |
| ECMWF                    |  1.65 |   -1.28 |

### Con AEMET (solo desde que se archiva su previsión) · Máxima (n = 135)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.88 |   -0.1  |
| Media corregida de sesgo |  0.94 |   -0.06 |
| AEMET                    |  1.35 |   -0.78 |
| ICON                     |  1.5  |   -1.42 |
| Media simple             |  1.79 |   -1.66 |
| GFS                      |  2.13 |   -1.93 |
| Météo-France             |  2.16 |   -2.01 |
| ECMWF                    |  2.25 |   -2.18 |

### Con AEMET (solo desde que se archiva su previsión) · Mínima (n = 135)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.6  |   -0.05 |
| Media corregida de sesgo |  0.62 |   -0.01 |
| GFS                      |  1.07 |   -0.22 |
| ICON                     |  1.08 |   -0.86 |
| Media simple             |  1.17 |   -1.08 |
| AEMET                    |  1.46 |   -1.29 |
| Météo-France             |  1.62 |   -0.95 |
| ECMWF                    |  2.09 |   -2.05 |

## Valencia Aeropuerto (8414A)

2025-09-15 → 2026-12-15, 2742 previsiones comparadas con lo medido.

### Cuatro modelos · Máxima (n = 1224)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.81 |    0.12 |
| Media corregida de sesgo |  0.88 |    0.15 |
| ICON                     |  0.94 |   -0.54 |
| Media simple             |  0.99 |   -0.53 |
| Météo-France             |  1.19 |   -0.45 |
| ECMWF                    |  1.24 |   -0.57 |
| GFS                      |  1.3  |   -0.56 |

### Cuatro modelos · Mínima (n = 1224)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.97 |   -0.04 |
| Media corregida de sesgo |  0.99 |   -0    |
| ICON                     |  1.06 |    0.05 |
| Media simple             |  1.07 |    0.51 |
| ECMWF                    |  1.15 |    0.22 |
| Météo-France             |  1.37 |    0.86 |
| GFS                      |  1.73 |    0.91 |

### Con AEMET (solo desde que se archiva su previsión) · Máxima (n = 135)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.71 |   -0.01 |
| Media corregida de sesgo |  0.77 |    0.07 |
| AEMET                    |  0.95 |    0.1  |
| ICON                     |  1.01 |   -0.89 |
| Media simple             |  1.08 |   -0.96 |
| GFS                      |  1.35 |   -1.06 |
| Météo-France             |  1.52 |   -1.34 |
| ECMWF                    |  1.65 |   -1.62 |

### Con AEMET (solo desde que se archiva su previsión) · Mínima (n = 135)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| ICON                     |  1.06 |    0.1  |
| Media corregida de sesgo |  1.17 |    0.43 |
| ECMWF                    |  1.2  |    0.04 |
| Media simple             |  1.22 |    0.56 |
| Modelo propio (Ridge)    |  1.25 |    0.6  |
| AEMET                    |  1.29 |    0.45 |
| Météo-France             |  1.36 |    0.6  |
| GFS                      |  2.17 |    1.61 |

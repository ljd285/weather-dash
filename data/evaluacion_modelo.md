# Evaluación del modelo propio

Error medio absoluto (MAE, °C) y sesgo fuera de muestra: cada mes se predice entrenando solo con los anteriores.

## Valencia (8416)

2025-09-15 → 2026-12-22, 2784 previsiones comparadas con lo medido.

### Cuatro modelos · Máxima (n = 1251)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  1    |    0.13 |
| ICON                     |  1.15 |   -0.76 |
| Media corregida de sesgo |  1.2  |    0.15 |
| Media simple             |  1.24 |   -0.62 |
| Météo-France             |  1.49 |   -0.61 |
| GFS                      |  1.61 |   -1.2  |
| ECMWF                    |  1.9  |    0.08 |

### Cuatro modelos · Mínima (n = 1251)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.77 |   -0.01 |
| Media corregida de sesgo |  0.8  |    0.03 |
| Media simple             |  0.93 |   -0.53 |
| ICON                     |  1    |   -0.42 |
| Météo-France             |  1.24 |   -0.12 |
| GFS                      |  1.25 |   -0.29 |
| ECMWF                    |  1.64 |   -1.28 |

### Con AEMET (solo desde que se archiva su previsión) · Máxima (n = 66)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  1.04 |   -0.14 |
| Media corregida de sesgo |  1.11 |   -0.2  |
| ICON                     |  1.62 |   -1.26 |
| AEMET                    |  1.68 |   -0.76 |
| Media simple             |  1.88 |   -1.64 |
| GFS                      |  2.03 |   -1.87 |
| ECMWF                    |  2.21 |   -2.07 |
| Météo-France             |  2.44 |   -2.24 |

### Con AEMET (solo desde que se archiva su previsión) · Mínima (n = 66)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.59 |   -0.06 |
| Media corregida de sesgo |  0.63 |   -0.17 |
| GFS                      |  1.2  |    0.23 |
| Media simple             |  1.27 |   -1.23 |
| ICON                     |  1.36 |   -1.21 |
| AEMET                    |  1.91 |   -1.72 |
| Météo-France             |  1.93 |   -1.51 |
| ECMWF                    |  2.08 |   -1.96 |

## Valencia Aeropuerto (8414A)

2025-09-15 → 2026-12-22, 2784 previsiones comparadas con lo medido.

### Cuatro modelos · Máxima (n = 1245)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.81 |    0.13 |
| Media corregida de sesgo |  0.88 |    0.15 |
| ICON                     |  0.94 |   -0.52 |
| Media simple             |  0.99 |   -0.53 |
| Météo-France             |  1.19 |   -0.45 |
| ECMWF                    |  1.24 |   -0.57 |
| GFS                      |  1.3  |   -0.56 |

### Cuatro modelos · Mínima (n = 1245)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.97 |   -0.05 |
| Media corregida de sesgo |  0.99 |   -0.01 |
| ICON                     |  1.06 |    0.04 |
| Media simple             |  1.07 |    0.5  |
| ECMWF                    |  1.15 |    0.23 |
| Météo-France             |  1.37 |    0.85 |
| GFS                      |  1.74 |    0.91 |

### Con AEMET (solo desde que se archiva su previsión) · Máxima (n = 66)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.84 |    0.11 |
| Media corregida de sesgo |  0.86 |   -0.01 |
| ICON                     |  1.12 |   -0.54 |
| AEMET                    |  1.15 |    0.21 |
| Media simple             |  1.16 |   -0.83 |
| GFS                      |  1.32 |   -0.94 |
| ECMWF                    |  1.63 |   -1.43 |
| Météo-France             |  1.73 |   -1.45 |

### Con AEMET (solo desde que se archiva su previsión) · Mínima (n = 66)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| ICON                     |  0.83 |    0.04 |
| ECMWF                    |  0.98 |    0.47 |
| Météo-France             |  0.99 |    0.35 |
| Modelo propio (Ridge)    |  1.07 |    0.64 |
| Media corregida de sesgo |  1.07 |    0.57 |
| AEMET                    |  1.14 |    0.18 |
| Media simple             |  1.14 |    0.7  |
| GFS                      |  2.85 |    2.48 |

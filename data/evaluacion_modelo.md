# Evaluación del modelo propio

Error medio absoluto (MAE, °C) y sesgo fuera de muestra: cada mes se predice entrenando solo con los anteriores.

## Valencia (8416)

2025-09-15 → 2026-12-02, 2664 previsiones comparadas con lo medido.

### Cuatro modelos · Máxima (n = 1191)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.99 |    0.17 |
| ICON                     |  1.13 |   -0.74 |
| Media corregida de sesgo |  1.18 |    0.22 |
| Media simple             |  1.21 |   -0.56 |
| Météo-France             |  1.44 |   -0.53 |
| GFS                      |  1.6  |   -1.18 |
| ECMWF                    |  1.89 |    0.18 |

### Cuatro modelos · Mínima (n = 1191)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.77 |    0.02 |
| Media corregida de sesgo |  0.8  |    0.07 |
| Media simple             |  0.92 |   -0.5  |
| ICON                     |  0.98 |   -0.38 |
| Météo-France             |  1.21 |   -0.05 |
| GFS                      |  1.26 |   -0.32 |
| ECMWF                    |  1.62 |   -1.24 |

### Con AEMET (solo desde que se archiva su previsión) · Máxima (n = 96)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.81 |    0.08 |
| Media corregida de sesgo |  0.86 |    0.15 |
| AEMET                    |  1.19 |   -0.62 |
| ICON                     |  1.4  |   -1.3  |
| Media simple             |  1.65 |   -1.51 |
| Météo-France             |  1.9  |   -1.7  |
| GFS                      |  2.1  |   -1.89 |
| ECMWF                    |  2.15 |   -2.05 |

### Con AEMET (solo desde que se archiva su previsión) · Mínima (n = 96)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.66 |   -0.08 |
| Media corregida de sesgo |  0.68 |    0.05 |
| ICON                     |  1.04 |   -0.77 |
| GFS                      |  1.12 |   -0.64 |
| Media simple             |  1.14 |   -1.01 |
| AEMET                    |  1.26 |   -1.07 |
| Météo-France             |  1.41 |   -0.65 |
| ECMWF                    |  1.99 |   -1.94 |

## Valencia Aeropuerto (8414A)

2025-09-15 → 2026-12-02, 2664 previsiones comparadas con lo medido.

### Cuatro modelos · Máxima (n = 1185)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.81 |    0.15 |
| Media corregida de sesgo |  0.88 |    0.18 |
| ICON                     |  0.94 |   -0.53 |
| Media simple             |  0.98 |   -0.5  |
| Météo-France             |  1.17 |   -0.4  |
| ECMWF                    |  1.22 |   -0.53 |
| GFS                      |  1.3  |   -0.55 |

### Cuatro modelos · Mínima (n = 1185)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.98 |   -0.06 |
| Media corregida de sesgo |  0.99 |   -0.03 |
| Media simple             |  1.06 |    0.49 |
| ICON                     |  1.07 |    0.04 |
| ECMWF                    |  1.16 |    0.21 |
| Météo-France             |  1.39 |    0.87 |
| GFS                      |  1.68 |    0.82 |

### Con AEMET (solo desde que se archiva su previsión) · Máxima (n = 96)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| Modelo propio (Ridge)    |  0.71 |    0.09 |
| Media corregida de sesgo |  0.77 |    0.22 |
| AEMET                    |  0.93 |    0.2  |
| ICON                     |  0.95 |   -0.85 |
| Media simple             |  1.01 |   -0.87 |
| Météo-France             |  1.34 |   -1.09 |
| GFS                      |  1.39 |   -1.09 |
| ECMWF                    |  1.56 |   -1.5  |

### Con AEMET (solo desde que se archiva su previsión) · Mínima (n = 96)

| modelo                   |   MAE |   sesgo |
|:-------------------------|------:|--------:|
| ICON                     |  1.23 |    0.02 |
| Media corregida de sesgo |  1.24 |    0.24 |
| Media simple             |  1.27 |    0.37 |
| Modelo propio (Ridge)    |  1.3  |    0.41 |
| ECMWF                    |  1.36 |   -0.18 |
| AEMET                    |  1.42 |    0.48 |
| Météo-France             |  1.54 |    0.64 |
| GFS                      |  1.69 |    0.89 |

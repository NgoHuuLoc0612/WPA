# World Population Analyzer v2.1

A local web application for exploring and forecasting global population data. Combines a C++ analytics engine with live data from the World Bank API across 200+ countries and 60+ years of history.

---

## Quick Start (Windows)

**Requirements**
- Python 3.8+ — [python.org](https://python.org) (check *Add to PATH* during install)
- Visual C++ Build Tools — [download](https://visualstudio.microsoft.com/visual-cpp-build-tools/) → select *Desktop development with C++*

**Run**

```bat
cd WorldPopAnalyzer
python setup.py build_ext --inplace
python server.py
```

Or double-click `launch.bat` — it compiles the C++ engine and opens the browser automatically.

> **No C++ compiler?** The server falls back to Python mode. All features still work.

**Linux / macOS**

```bash
pip install -r requirements.txt
python setup.py build_ext --inplace
python server.py
```

Open [http://localhost:8765](http://localhost:8765)

---

## Architecture

```
core_engine.cpp  →  pop_core.pyd / pop_core.so   (C++ extension)
                              ↓
                        server.py                 (HTTP API · port 8765)
                              ↓
                        index.html                (Single-page frontend)
                              ↓
          World Bank API · REST Countries API     (live data)
```

**Persistent cache:** API responses are stored in `wpa_cache.db` (SQLite, 6-hour TTL) — restarts don't re-fetch everything.

---

## Files

| File | Role |
|------|------|
| `core_engine.cpp` | C++ analytics — 11 population algorithms |
| `setup.py` | Builds `pop_core.pyd` (Windows) or `pop_core.so` (Linux/Mac) |
| `server.py` | Python HTTP server — fetches live data, runs predictions |
| `index.html` | Frontend — all pages, charts, and interactions |
| `wpa_cache.db` | Auto-created SQLite cache (gitignore this) |
| `launch.bat` | Windows one-click launcher |

---

## Pages

| Page | What it does |
|------|-------------|
| **Dashboard** | World population 1960–2023, regional breakdown, top 20 countries |
| **Realtime Monitor** | Live counter calibrated from World Bank annual data |
| **Dynamic Map** | Choropleth — any indicator, any year, click for country detail |
| **3D Globe** | WebGL rotating globe with population heat |
| **Country Compare** | Multi-country line chart + radar across 9 indicators |
| **Cluster Analysis** | K-Means++ grouping of countries by demographic profile, PCA 2D plot |
| **Forecast** | 4 models + ensemble prediction with backtest validation chart |
| **Scenario Planner** | Optimistic / baseline / pessimistic projections via cohort-component |
| **Demographic Transition** | DTI score and stage classification per country |
| **Data Explorer** | Full indicator history for any country |
| **Rankings** | Any indicator, any direction, up to 200 countries |

---

## C++ Algorithms

| Algorithm | Method |
|-----------|--------|
| Logistic Growth | Gradient descent fitting, dynamic carrying capacity K, 95% CI |
| ARIMA(2,1,1) | Yule-Walker equations / Levinson-Durbin recursion |
| Holt-Winters | Double exponential smoothing |
| Leslie Matrix | Age-structured population projection |
| K-Means++ | With PCA 2D projection (power iteration) |
| KDE Hotspots | Gaussian kernel density estimation |
| Demographic Transition Index | 5-stage scoring across 6 indicators |
| Cohort-Component | Birth / death / migration accounting |
| Gini Coefficient | Population distribution inequality |
| Keyfitz Momentum | Population momentum from NRR and generation length |
| Rate Projections | Scenario-based birth/death/fertility trajectories |

---

## Forecast Engine

The Forecast page runs four models and combines them into a weighted ensemble:

1. **Logistic Growth** — fits carrying capacity K from fertility rate data
2. **ARIMA** — AR(2) + MA(1) with first-order differencing
3. **Holt-Winters** — trend-adjusted exponential smoothing
4. **Cohort-Component** — demographic projection using live birth/death/migration rates

**Ensemble weighting** uses rolling walk-forward backtesting (~8 folds across historical data). Each model's weight is proportional to `1 / mean_RMSE` across all folds. The backtest validation chart shows the last fold's predictions against actual data so you can see model fit before trusting the forecast.

**Calibration inputs** fetched live per country: birth rate, death rate, TFR, life expectancy, net migration.

---

## Data Sources

| Source | Data |
|--------|------|
| [World Bank API](https://data.worldbank.org) | 16 indicators, 200+ countries, 1960–2023 |
| [REST Countries API](https://restcountries.com) | Names, coordinates, flags, capitals |

**World Bank indicators used:**

```
SP.POP.TOTL      Total population
SP.DYN.CBRT.IN   Birth rate (per 1,000)
SP.DYN.CDRT.IN   Death rate (per 1,000)
SP.DYN.TFRT.IN   Fertility rate (births per woman)
SP.DYN.LE00.IN   Life expectancy at birth
SP.URB.TOTL.IN.ZS  Urban population (%)
NY.GDP.PCAP.CD   GDP per capita (current USD)
SM.POP.NETM      Net migration
SP.DYN.IMRT.IN   Infant mortality rate
EN.POP.DNST      Population density
SP.POP.GROW      Population growth rate (%)
SP.POP.DPND      Age dependency ratio
SP.POP.0014.TO.ZS  Population ages 0–14 (%)
SP.POP.65UP.TO.ZS  Population ages 65+ (%)
SP.POP.TOTL.FE.ZS  Female population (%)
SP.RUR.TOTL.ZS   Rural population (%)
```

---

## URL State

The app encodes the current view into the URL hash — page, selected country, horizon, indicator, etc. Bookmarking or sharing the URL restores the exact state.

Example: `http://localhost:8765#page=forecast&fc=VNM&fh=50`

---

## Export

- **Rankings** — CSV or JSON from the toolbar
- **Forecast** — CSV (historical + all model predictions) or full JSON payload including calibration data and backtest RMSE

---

## Notes

- World Bank aggregate codes (regions, income groups, etc.) are filtered out everywhere — only sovereign countries are shown
- The C++ extension is compiled for your platform. Do not copy `.pyd` / `.so` between machines
- `wpa_cache.db` can be deleted at any time to force a fresh fetch from all APIs
#!/usr/bin/env python3
"""
World Population Analyzer - Python API Server
Bridges C++ core engine with frontend via HTTP API.
Fetches from multiple live databases: World Bank, UN, REST Countries, etc.
"""

import sys
import os
import json
import math
import time
import threading
import hashlib
import gzip
import struct
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.request import urlopen, Request
from urllib.error import URLError, HTTPError
from urllib.parse import urlparse, parse_qs, urlencode
from typing import Any, Dict, List, Optional, Tuple

# Add parent dir to path to find pop_core.so
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import pop_core
    CPP_ENGINE_AVAILABLE = True
    print("[ENGINE] C++ core engine loaded successfully")
except ImportError as e:
    CPP_ENGINE_AVAILABLE = False
    print(f"[WARNING] C++ engine unavailable: {e}. Running Python fallback mode.")

import sqlite3

# ============================================================
# SQLITE PERSISTENT CACHE
# ============================================================
CACHE_TTL = 3600 * 6   # 6 hours (WB data doesn't change often)
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wpa_cache.db")
_db_lock = threading.Lock()

def _db_conn():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS cache "
        "(key TEXT PRIMARY KEY, value TEXT, ts REAL)"
    )
    conn.commit()
    return conn

def cache_get(key: str) -> Optional[Any]:
    with _db_lock:
        try:
            conn = _db_conn()
            row = conn.execute(
                "SELECT value, ts FROM cache WHERE key=?", (key,)
            ).fetchone()
            conn.close()
            if row and (time.time() - row[1]) < CACHE_TTL:
                return json.loads(row[0])
        except Exception:
            pass
    return None

def cache_set(key: str, data: Any) -> None:
    with _db_lock:
        try:
            conn = _db_conn()
            conn.execute(
                "INSERT OR REPLACE INTO cache(key, value, ts) VALUES(?,?,?)",
                (key, json.dumps(data, default=str), time.time())
            )
            conn.commit()
            conn.close()
        except Exception:
            pass

def cache_clear_expired() -> int:
    """Remove expired entries. Returns count deleted."""
    with _db_lock:
        try:
            conn = _db_conn()
            cur = conn.execute(
                "DELETE FROM cache WHERE ? - ts > ?", (time.time(), CACHE_TTL)
            )
            n = cur.rowcount
            conn.commit()
            conn.close()
            return n
        except Exception:
            return 0

def cache_stats() -> dict:
    with _db_lock:
        try:
            conn = _db_conn()
            total = conn.execute("SELECT COUNT(*) FROM cache").fetchone()[0]
            fresh = conn.execute(
                "SELECT COUNT(*) FROM cache WHERE ? - ts <= ?",
                (time.time(), CACHE_TTL)
            ).fetchone()[0]
            conn.close()
            return {"total": total, "fresh": fresh, "expired": total - fresh, "db": DB_PATH}
        except Exception:
            return {"total": 0, "fresh": 0, "expired": 0, "db": DB_PATH}

# ============================================================
# LIVE DATA FETCHER
# ============================================================
class DataFetcher:
    WORLD_BANK_BASE = "https://api.worldbank.org/v2"
    UN_BASE = "https://population.un.org/dataportalapi/api/v1"
    REST_COUNTRIES = "https://restcountries.com/v3.1"
    OPEN_DISEASE = "https://disease.sh/v3/covid-19"

    # World Bank indicator codes
    WB_INDICATORS = {
        "population":        "SP.POP.TOTL",
        "birth_rate":        "SP.DYN.CBRT.IN",
        "death_rate":        "SP.DYN.CDRT.IN",
        "fertility_rate":    "SP.DYN.TFRT.IN",
        "life_expectancy":   "SP.DYN.LE00.IN",
        "urban_population":  "SP.URB.TOTL.IN.ZS",
        "gdp_per_capita":    "NY.GDP.PCAP.CD",
        "net_migration":     "SM.POP.NETM",
        "infant_mortality":  "SP.DYN.IMRT.IN",
        "pop_density":       "EN.POP.DNST",
        "pop_growth":        "SP.POP.GROW",
        "age_dependency":    "SP.POP.DPND",
        "pop_0_14":          "SP.POP.0014.TO.ZS",
        "pop_65_plus":       "SP.POP.65UP.TO.ZS",
        "pop_female":        "SP.POP.TOTL.FE.ZS",
        "rural_pop_pct":     "SP.RUR.TOTL.ZS",
    }

    @classmethod
    def fetch_url(cls, url: str, timeout: int = 10) -> Optional[dict]:
        """Fetch JSON from URL with retry logic."""
        cache_key = hashlib.md5(url.encode()).hexdigest()
        cached = cache_get(cache_key)
        if cached is not None:
            return cached

        headers = {
            "User-Agent": "WorldPopulationAnalyzer/2.0 (educational research)",
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate",
        }
        for attempt in range(3):
            try:
                req = Request(url, headers=headers)
                with urlopen(req, timeout=timeout) as resp:
                    raw = resp.read()
                    try:
                        data = json.loads(raw.decode('utf-8'))
                    except Exception:
                        data = json.loads(gzip.decompress(raw).decode('utf-8'))
                    cache_set(cache_key, data)
                    return data
            except (URLError, HTTPError, TimeoutError) as e:
                if attempt == 2:
                    print(f"[FETCH] Failed {url}: {e}")
                    return None
                time.sleep(0.5 * (attempt + 1))
        return None

    @classmethod
    def fetch_world_bank_indicator(cls, indicator_code: str, country: str = "all",
                                    start_year: int = 1960, end_year: int = 2023,
                                    per_page: int = 1000) -> List[dict]:
        """Fetch World Bank indicator data."""
        url = (f"{cls.WORLD_BANK_BASE}/country/{country}/indicator/{indicator_code}"
               f"?format=json&date={start_year}:{end_year}&per_page={per_page}")
        data = cls.fetch_url(url)
        if not data or len(data) < 2 or not data[1]:
            return []
        return [
            {
                "country": r.get("country", {}).get("value", ""),
                "iso3": r.get("countryiso3code", ""),
                "year": int(r.get("date", 0)),
                "value": r.get("value"),
            }
            for r in data[1] if r.get("value") is not None
        ]

    @classmethod
    def fetch_country_metadata(cls) -> List[dict]:
        """Fetch country metadata from REST Countries API."""
        cache_key = "rest_countries_all"
        cached = cache_get(cache_key)
        if cached:
            return cached

        data = cls.fetch_url(f"{cls.REST_COUNTRIES}/all?fields=name,cca3,capital,region,subregion,latlng,area,flags,population")
        if not data:
            return []

        result = []
        for c in data:
            latlng = c.get("latlng", [0, 0])
            result.append({
                "name": c.get("name", {}).get("common", ""),
                "iso3": c.get("cca3", ""),
                "capital": (c.get("capital") or [""])[0],
                "region": c.get("region", ""),
                "subregion": c.get("subregion", ""),
                "lat": latlng[0] if len(latlng) > 0 else 0,
                "lon": latlng[1] if len(latlng) > 1 else 0,
                "area": c.get("area", 0),
                "flag": c.get("flags", {}).get("svg", ""),
                "population": c.get("population", 0),
            })
        cache_set(cache_key, result)
        return result

    @classmethod
    def fetch_multi_indicator(cls, countries: List[str], indicators: List[str],
                               year: int = 2022) -> Dict[str, Dict[str, float]]:
        """Fetch multiple indicators for multiple countries."""
        country_str = ";".join(countries) if countries else "all"
        result = {}

        for ind_name in indicators:
            code = cls.WB_INDICATORS.get(ind_name)
            if not code:
                continue
            records = cls.fetch_world_bank_indicator(code, country_str, year, year)
            for rec in records:
                iso = rec["iso3"]
                if iso not in result:
                    result[iso] = {}
                result[iso][ind_name] = rec["value"]
        return result

    @classmethod
    def fetch_world_population_time_series(cls) -> List[dict]:
        """Fetch global population time series."""
        records = cls.fetch_world_bank_indicator("SP.POP.TOTL", "WLD", 1960, 2023)
        return sorted([r for r in records if r["value"]], key=lambda x: x["year"])

    @classmethod
    def fetch_regional_breakdown(cls, year: int = 2022) -> List[dict]:
        """Fetch population by World Bank regions."""
        regions = {
            "EAS": "East Asia & Pacific",
            "SAS": "South Asia",
            "SSF": "Sub-Saharan Africa",
            "LCN": "Latin America & Caribbean",
            "MEA": "Middle East & North Africa",
            "NAC": "North America",
            "ECS": "Europe & Central Asia",
        }
        result = []
        for code, name in regions.items():
            rec = cls.fetch_world_bank_indicator("SP.POP.TOTL", code, year, year)
            if rec:
                result.append({"region": name, "iso": code, "population": rec[0]["value"]})
        return result

    @classmethod
    def fetch_country_all_indicators(cls, iso3: str) -> dict:
        """Fetch comprehensive indicator set for a single country."""
        result = {"iso3": iso3, "indicators": {}}
        for name, code in cls.WB_INDICATORS.items():
            records = cls.fetch_world_bank_indicator(code, iso3, 1990, 2023)
            if records:
                # Return time series and latest value
                ts = sorted([r for r in records if r["value"]], key=lambda x: x["year"])
                result["indicators"][name] = {
                    "latest": ts[-1]["value"] if ts else None,
                    "series": [{"year": r["year"], "value": r["value"]} for r in ts]
                }
        return result

# ============================================================
# ANALYSIS ENGINE (Python orchestrator calling C++)
# ============================================================
class PopulationAnalyzer:

    WB_AGGREGATE_ISO3 = {
        'AFE','AFW','ARB','CAA','CAF','CAL','CAS','CEA','CEB','CME','CSA','CSS',
        'DEA','DEC','EAP','EAR','EAS','ECA','ECS','EMU','EUU','FCS',
        'HIC','HPC','IBD','IBT','IDA','IDB','IDX','INX','LAC','LCN','LDC','LIC',
        'LMC','LMY','LTE','MDE','MEA','MIC','MNA','NAC','NAF','NRS','OED','OSS',
        'PRE','PSS','PST','SAR','SAS','SSA','SSF','SST','SXZ','TEC','TEA','TLA',
        'TMN','TSA','TSS','UMC','WLD','XZN',
    }

    @staticmethod
    def predict_country(iso3: str, model: str = "logistic", horizon_years: int = 30) -> dict:
        """
        Enhanced prediction pipeline with:
        - Multi-indicator calibration (BR, DR, FR, LE, migration)
        - Dynamic carrying capacity estimation
        - Walk-forward backtesting for RMSE-weighted ensemble
        - Demographic-adjusted cohort projection
        - Empirical confidence intervals from backtesting errors
        """
        import math as _math

        # ── 1. Fetch population history ──────────────────────────────────────
        records = DataFetcher.fetch_world_bank_indicator("SP.POP.TOTL", iso3, 1960, 2023)
        records = sorted([r for r in records if r["value"]], key=lambda x: x["year"])
        if len(records) < 8:
            return {"error": "Insufficient historical data (need ≥ 8 years)"}

        years = [float(r["year"]) for r in records]
        pops  = [float(r["value"]) for r in records]
        last_year    = int(years[-1])
        future_years = list(range(last_year + 1, last_year + horizon_years + 1))

        if not CPP_ENGINE_AVAILABLE:
            return {"error": "C++ engine not available"}

        # ── 2. Fetch demographic indicators for calibration ──────────────────
        def _latest(ind_code, fallback):
            recs = DataFetcher.fetch_world_bank_indicator(ind_code, iso3, 2015, 2023)
            vals = sorted([r for r in recs if r["value"]], key=lambda x: -x["year"])
            return float(vals[0]["value"]) if vals else fallback

        birth_rate   = _latest("SP.DYN.CBRT.IN", 18.0)
        death_rate   = _latest("SP.DYN.CDRT.IN",  7.5)
        fertility    = _latest("SP.DYN.TFRT.IN",  2.3)
        life_exp     = _latest("SP.DYN.LE00.IN",  72.0)
        net_migr     = _latest("SM.POP.NETM",      0.0)
        urban_pct    = _latest("SP.URB.TOTL.IN.ZS", 55.0)

        # ── 3. Dynamic carrying capacity ─────────────────────────────────────
        # Estimate K as a multiple of current population, scaled by fertility
        # K ≈ pop_current × (replacement_TFR / current_TFR) × 4, bounded [pop×1.1, 20B]
        cur_pop = pops[-1]
        tfr_ratio = max(0.5, min(2.5, 2.1 / max(0.5, fertility)))
        K_estimate = cur_pop * tfr_ratio * 4.0
        K_estimate = max(cur_pop * 1.05, min(2.0e10, K_estimate))

        # ── 4. Rolling walk-forward backtesting (multiple windows) ──────────
        # Run N_FOLDS overlapping windows, each predicts HORIZON steps ahead.
        # Final RMSE = mean across all folds (more robust than single split).
        N = len(pops)
        HORIZON  = min(10, N // 5)       # forecast horizon per fold
        MIN_TRAIN = max(15, N // 3)       # minimum training window
        # Generate fold start indices
        fold_starts = list(range(MIN_TRAIN, N - HORIZON, max(1, (N - MIN_TRAIN - HORIZON) // 8)))
        if not fold_starts:
            fold_starts = [MIN_TRAIN]

        def _rmse(pred_list, actual):
            pairs = [(p, a) for p, a in zip(pred_list, actual)
                     if p is not None and a is not None]
            if not pairs:
                return float("inf")
            return _math.sqrt(sum((p - a) ** 2 for p, a in pairs) / len(pairs))

        def _mape(pred_list, actual):
            pairs = [(p, a) for p, a in zip(pred_list, actual)
                     if p and a and abs(a) > 1e-9]
            if not pairs:
                return float("inf")
            return sum(abs(p - a) / abs(a) for p, a in pairs) / len(pairs) * 100

        fold_rmse   = {m: [] for m in ("logistic", "arima", "holt_winters", "cohort")}
        fold_mape   = {m: [] for m in ("logistic", "arima", "holt_winters", "cohort")}
        backtest_ts = []  # timeline of all fold predictions for validation chart

        for fold_end in fold_starts:
            fy  = years[:fold_end]
            fp  = pops[:fold_end]
            act = pops[fold_end:fold_end + HORIZON]
            fut_idx_years = [int(years[fold_end + i]) if fold_end + i < N
                             else int(years[-1]) + (fold_end + i - N + 1)
                             for i in range(HORIZON)]
            fut_idx_pos   = list(range(fold_end, fold_end + HORIZON))

            # Logistic
            try:
                bl = pop_core.logistic_growth(fy, fp, fut_idx_years, K_estimate)
                preds_l = [r["predicted"] for r in bl[:HORIZON]]
                fold_rmse["logistic"].append(_rmse(preds_l, act))
                fold_mape["logistic"].append(_mape(preds_l, act))
                if fold_end == fold_starts[-1]:
                    backtest_ts.extend([{"year": fut_idx_years[i],
                        "logistic": preds_l[i] if i < len(preds_l) else None,
                        "actual": act[i] if i < len(act) else None}
                        for i in range(HORIZON)])
            except Exception:
                fold_rmse["logistic"].append(float("inf"))

            # ARIMA
            try:
                ba = pop_core.arima_forecast(fp, fut_idx_pos)
                for i, r in enumerate(ba):
                    r["year"] = fut_idx_years[i] if i < len(fut_idx_years) else 0
                preds_a = [r["predicted"] for r in ba[:HORIZON]]
                fold_rmse["arima"].append(_rmse(preds_a, act))
                fold_mape["arima"].append(_mape(preds_a, act))
                if fold_end == fold_starts[-1] and backtest_ts:
                    for i, row in enumerate(backtest_ts[:HORIZON]):
                        row["arima"] = preds_a[i] if i < len(preds_a) else None
            except Exception:
                fold_rmse["arima"].append(float("inf"))

            # Holt-Winters
            try:
                bh = pop_core.holt_winters(fp, fut_idx_pos)
                for i, r in enumerate(bh):
                    r["year"] = fut_idx_years[i] if i < len(fut_idx_years) else 0
                preds_h = [r["predicted"] for r in bh[:HORIZON]]
                fold_rmse["holt_winters"].append(_rmse(preds_h, act))
                fold_mape["holt_winters"].append(_mape(preds_h, act))
                if fold_end == fold_starts[-1] and backtest_ts:
                    for i, row in enumerate(backtest_ts[:HORIZON]):
                        row["holt_winters"] = preds_h[i] if i < len(preds_h) else None
            except Exception:
                fold_rmse["holt_winters"].append(float("inf"))

            # Cohort-component
            try:
                bc, p_sim2 = [], fp[-1]
                br2, dr2 = birth_rate, death_rate
                fr_chg = -0.02 if fertility > 2.1 else 0.005
                for _ in range(HORIZON):
                    gr2 = (br2 - dr2) / 1000.0 + net_migr / max(1, p_sim2)
                    p_sim2 = max(0.0, p_sim2 * (1.0 + gr2))
                    br2 = max(8.0, br2 * (1 + fr_chg * 0.5))
                    dr2 = max(5.0, dr2 * 0.999)
                    bc.append(p_sim2)
                fold_rmse["cohort"].append(_rmse(bc, act))
                fold_mape["cohort"].append(_mape(bc, act))
                if fold_end == fold_starts[-1] and backtest_ts:
                    for i, row in enumerate(backtest_ts[:HORIZON]):
                        row["cohort"] = bc[i] if i < len(bc) else None
            except Exception:
                fold_rmse["cohort"].append(float("inf"))

        # Aggregate: mean RMSE / MAPE across folds (skip inf)
        def _mean_finite(lst):
            v = [x for x in lst if x < float("inf")]
            return sum(v) / len(v) if v else float("inf")

        rmse_scores = {m: _mean_finite(fold_rmse[m]) for m in fold_rmse}
        mape_scores = {m: _mean_finite(fold_mape[m]) for m in fold_mape}
        n_folds     = len(fold_starts)

        # ── 5. Compute inverse-RMSE ensemble weights ─────────────────────────
        valid = {k: v for k, v in rmse_scores.items() if v < float("inf") and v > 0}
        if not valid:
            valid = {"logistic": 1.0}
        inv = {k: 1.0 / v for k, v in valid.items()}
        total_inv = sum(inv.values())
        weights = {k: v / total_inv for k, v in inv.items()}

        # ── 6. Full forecasts on all data ─────────────────────────────────────
        results_by_model = {}
        errors = {}

        if model in ("logistic", "all"):
            try:
                res = pop_core.logistic_growth(years, pops, future_years, K_estimate)
                results_by_model["logistic"] = res
            except Exception as e:
                errors["logistic"] = str(e)

        if model in ("arima", "all"):
            try:
                future_indexed = list(range(len(pops), len(pops) + horizon_years))
                res = pop_core.arima_forecast(pops, future_indexed)
                for i, r in enumerate(res):
                    r["year"] = future_years[i] if i < len(future_years) else last_year + i + 1
                results_by_model["arima"] = res
            except Exception as e:
                errors["arima"] = str(e)

        if model in ("holt_winters", "all"):
            try:
                future_indexed = list(range(len(pops), len(pops) + horizon_years))
                res = pop_core.holt_winters(pops, future_indexed)
                for i, r in enumerate(res):
                    r["year"] = future_years[i] if i < len(future_years) else last_year + i + 1
                results_by_model["holt_winters"] = res
            except Exception as e:
                errors["holt_winters"] = str(e)

        # Cohort-component demographic projection
        if model in ("cohort", "all"):
            try:
                cohort_preds = []
                p_sim = pops[-1]
                # Model fertility-driven birth rate decline over time
                fr_annual_change = -0.02 if fertility > 2.1 else 0.005
                br_sim, dr_sim = birth_rate, death_rate
                for i, fy in enumerate(future_years):
                    gr = (br_sim - dr_sim) / 1000.0 + net_migr / max(1, p_sim)
                    p_sim = max(0.0, p_sim * (1.0 + gr))
                    # Gradual demographic transition
                    br_sim = max(8.0, br_sim * (1 + fr_annual_change * 0.5))
                    dr_sim = max(5.0, dr_sim * 0.999)
                    horizon = i + 1
                    # CI from backtesting RMSE scaled by horizon
                    bt_rmse = rmse_scores.get("cohort", pops[-1] * 0.02)
                    margin = bt_rmse * _math.sqrt(horizon) * 1.96
                    cohort_preds.append({
                        "year": fy,
                        "predicted": p_sim,
                        "lower_bound": max(0.0, p_sim - margin),
                        "upper_bound": p_sim + margin,
                        "confidence": max(0.05, _math.exp(-0.04 * horizon)),
                    })
                results_by_model["cohort"] = cohort_preds
            except Exception as e:
                errors["cohort"] = str(e)

        # ── 7. Build ensemble prediction (RMSE-weighted average) ─────────────
        ensemble = []
        model_keys = [k for k in ["logistic", "arima", "holt_winters", "cohort"]
                      if k in results_by_model and results_by_model[k]]
        if len(model_keys) >= 2:
            for i, fy in enumerate(future_years):
                w_sum, val_sum, lo_sum, hi_sum = 0.0, 0.0, 0.0, 0.0
                for mk in model_keys:
                    plist = results_by_model[mk]
                    if i >= len(plist):
                        continue
                    w = weights.get(mk, 1.0 / len(model_keys))
                    w_sum  += w
                    val_sum += w * plist[i]["predicted"]
                    lo_sum  += w * plist[i]["lower_bound"]
                    hi_sum  += w * plist[i]["upper_bound"]
                if w_sum > 0:
                    pred = val_sum / w_sum
                    # Widen CI by ensemble disagreement
                    model_vals = [results_by_model[mk][i]["predicted"]
                                  for mk in model_keys if i < len(results_by_model[mk])]
                    mean_v = sum(model_vals) / len(model_vals)
                    disagreement = _math.sqrt(
                        sum((v - mean_v) ** 2 for v in model_vals) / len(model_vals))
                    lo = max(0.0, lo_sum / w_sum - disagreement)
                    hi = hi_sum / w_sum + disagreement
                    conf = max(0.05, _math.exp(-0.035 * (i + 1)))
                    ensemble.append({
                        "year": fy,
                        "predicted": pred,
                        "lower_bound": lo,
                        "upper_bound": hi,
                        "confidence": conf,
                    })
            results_by_model["ensemble"] = ensemble

        return {
            "iso3": iso3,
            "historical": [{"year": int(y), "value": p} for y, p in zip(years, pops)],
            "predictions": results_by_model,
            "errors": errors,
            "last_year": last_year,
            "future_years": future_years,
            "calibration": {
                "birth_rate": birth_rate,
                "death_rate": death_rate,
                "fertility_rate": fertility,
                "life_expectancy": life_exp,
                "net_migration": net_migr,
                "carrying_capacity": K_estimate,
                "model_weights": weights,
                "n_folds": n_folds,
                "backtest_rmse": {k: round(v, 0) for k, v in rmse_scores.items()
                                  if v < float("inf")},
                "backtest_mape": {k: round(v, 3) for k, v in mape_scores.items()
                                  if v < float("inf")},
                "backtest_ts": backtest_ts,
            },
        }

    @staticmethod
    def cluster_countries(year: int = 2022, k: int = 6) -> dict:
        """Cluster all countries by demographic features."""
        indicators = ["population", "birth_rate", "death_rate", "fertility_rate",
                      "life_expectancy", "urban_population", "gdp_per_capita"]

        # Fetch all countries
        all_data = {}
        for ind in indicators:
            code = DataFetcher.WB_INDICATORS.get(ind)
            if not code: continue
            records = DataFetcher.fetch_world_bank_indicator(code, "all", year, year)
            for r in records:
                iso = r["iso3"]
                if iso not in all_data:
                    all_data[iso] = {}
                if r["value"] is not None:
                    all_data[iso][ind] = float(r["value"])

        # Filter countries with sufficient data
        countries, features = [], []
        for iso, data in all_data.items():
            if len(data) >= 5 and data.get("population", 0) > 1e5:
                row = [
                    math.log10(max(1, data.get("population", 1e6))),
                    data.get("birth_rate", 20),
                    data.get("death_rate", 8),
                    data.get("fertility_rate", 2.5),
                    data.get("life_expectancy", 70),
                    data.get("urban_population", 50),
                    math.log10(max(100, data.get("gdp_per_capita", 5000))),
                ]
                countries.append(iso)
                features.append(row)

        if not countries or not CPP_ENGINE_AVAILABLE:
            return {"error": "Insufficient data or C++ engine unavailable"}

        clusters = pop_core.kmeans_cluster(countries, features, k)
        return {
            "clusters": clusters,
            "n_countries": len(countries),
            "k": k,
            "year": year,
        }

    @staticmethod
    def compute_scenario_projections(iso3: str, horizon: int = 50) -> dict:
        """Multi-scenario projections using cohort-component method."""
        # Fetch latest indicators
        records_br = DataFetcher.fetch_world_bank_indicator("SP.DYN.CBRT.IN", iso3, 2020, 2023)
        records_dr = DataFetcher.fetch_world_bank_indicator("SP.DYN.CDRT.IN", iso3, 2020, 2023)
        records_fr = DataFetcher.fetch_world_bank_indicator("SP.DYN.TFRT.IN", iso3, 2020, 2023)
        records_le = DataFetcher.fetch_world_bank_indicator("SP.DYN.LE00.IN", iso3, 2020, 2023)
        records_pop = DataFetcher.fetch_world_bank_indicator("SP.POP.TOTL", iso3, 2020, 2023)
        records_mig = DataFetcher.fetch_world_bank_indicator("SM.POP.NETM", iso3, 2018, 2022)

        def latest_val(records, default):
            s = sorted([r for r in records if r["value"]], key=lambda x: x["year"])
            return float(s[-1]["value"]) if s else default

        br = latest_val(records_br, 18.0)
        dr = latest_val(records_dr, 7.0)
        fr = latest_val(records_fr, 2.2)
        le = latest_val(records_le, 72.0)
        pop = latest_val(records_pop, 1e7)
        mig = latest_val(records_mig, 0)

        if not CPP_ENGINE_AVAILABLE:
            return {"error": "C++ engine unavailable"}

        scenarios = {}
        for scenario in ["optimistic", "baseline", "pessimistic"]:
            cc = pop_core.cohort_component(pop, br, dr, mig, horizon)
            rate_proj = pop_core.rate_projections(br, dr, fr, le, horizon, scenario)
            scenarios[scenario] = {
                "cohort_component": cc,
                "rate_projections": rate_proj,
                "base_indicators": {
                    "birth_rate": br, "death_rate": dr,
                    "fertility_rate": fr, "life_expectancy": le,
                    "population": pop, "net_migration": mig
                }
            }

        dti = pop_core.demographic_transition(br, dr, le, fr, 60.0, 10000.0)
        momentum = pop_core.population_momentum((br - dr) / 10.0, fr / 2.1)

        return {
            "iso3": iso3,
            "scenarios": scenarios,
            "demographic_transition": dti,
            "population_momentum": momentum,
        }

    @staticmethod
    def global_dashboard_data() -> dict:
        """Aggregate global dashboard metrics."""
        world_ts = DataFetcher.fetch_world_population_time_series()
        regional = DataFetcher.fetch_regional_breakdown(2022)

        # World growth rate
        growth_rates = []
        if len(world_ts) >= 2:
            for i in range(1, len(world_ts)):
                p_prev = world_ts[i-1]["value"]
                p_curr = world_ts[i]["value"]
                if p_prev and p_curr:
                    growth_rates.append({
                        "year": world_ts[i]["year"],
                        "rate": (p_curr - p_prev) / p_prev * 100
                    })

        # Top/bottom countries by population — exclude WB aggregates/regions
        latest_data = DataFetcher.fetch_world_bank_indicator("SP.POP.TOTL", "all", 2022, 2022)
        latest_data = sorted(
            [r for r in latest_data if r["value"] and r["iso3"]
             and r["iso3"] not in PopulationAnalyzer.WB_AGGREGATE_ISO3],
            key=lambda x: -x["value"]
        )

        top20 = latest_data[:20]
        bottom20 = latest_data[-20:][::-1]

        # Gini of world population distribution
        pops = [r["value"] for r in latest_data if r["value"]]
        gini = pop_core.gini_coefficient(pops) if CPP_ENGINE_AVAILABLE and pops else 0.0

        return {
            "world_time_series": world_ts,
            "growth_rates": growth_rates,
            "regional_breakdown": regional,
            "top20_by_population": top20,
            "bottom20_by_population": bottom20,
            "population_gini": gini,
            "total_countries": len(latest_data),
            "latest_world_pop": world_ts[-1]["value"] if world_ts else 0,
        }

# ============================================================
# HTTP REQUEST HANDLER
# ============================================================
class APIHandler(BaseHTTPRequestHandler):
    log_message_format = "[%(asctime)s] %(address_string)s %(request)s %(status)s"

    def log_message(self, format, *args):
        pass  # Suppress default logging

    def send_json(self, data: Any, status: int = 200):
        body = json.dumps(data, default=str).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip('/')
        params = parse_qs(parsed.query)

        def p(key, default=None):
            v = params.get(key, [default])
            return v[0] if v else default

        # Serve static files
        if path == '' or path == '/':
            self._serve_file('index.html', 'text/html')
            return
        
        static_extensions = {'.js': 'application/javascript', '.css': 'text/css',
                              '.html': 'text/html', '.json': 'application/json',
                              '.png': 'image/png', '.svg': 'image/svg+xml'}
        for ext, mime in static_extensions.items():
            if path.endswith(ext):
                filename = path.lstrip('/')
                self._serve_file(filename, mime)
                return

        # API Routes
        try:
            if path == '/api/status':
                cs = cache_stats()
                self.send_json({
                    "status": "online",
                    "cpp_engine": CPP_ENGINE_AVAILABLE,
                    "version": "2.1.0",
                    "cache": cs,
                    "timestamp": time.time()
                })

            elif path == '/api/cache/clear':
                n = cache_clear_expired()
                self.send_json({"cleared": n, "stats": cache_stats()})

            elif path == '/api/dashboard':
                data = PopulationAnalyzer.global_dashboard_data()
                self.send_json(data)

            elif path == '/api/countries':
                metadata = DataFetcher.fetch_country_metadata()
                self.send_json(metadata)

            elif path == '/api/country/indicators':
                iso3 = p('iso3', 'WLD')
                data = DataFetcher.fetch_country_all_indicators(iso3)
                self.send_json(data)

            elif path == '/api/predict':
                iso3 = p('iso3', 'WLD')
                model = p('model', 'all')
                horizon = int(p('horizon', '30'))
                data = PopulationAnalyzer.predict_country(iso3, model, horizon)
                self.send_json(data)

            elif path == '/api/scenarios':
                iso3 = p('iso3', 'WLD')
                horizon = int(p('horizon', '50'))
                data = PopulationAnalyzer.compute_scenario_projections(iso3, horizon)
                self.send_json(data)

            elif path == '/api/clusters':
                year = int(p('year', '2022'))
                k = int(p('k', '6'))
                data = PopulationAnalyzer.cluster_countries(year, k)
                self.send_json(data)

            elif path == '/api/indicator':
                indicator = p('indicator', 'population')
                country = p('country', 'all')
                start = int(p('start', '1960'))
                end = int(p('end', '2023'))
                code = DataFetcher.WB_INDICATORS.get(indicator, "SP.POP.TOTL")
                records = DataFetcher.fetch_world_bank_indicator(code, country, start, end)
                # Filter out WB aggregates/regions when fetching all countries
                if country == 'all':
                    records = [r for r in records if r["iso3"] not in PopulationAnalyzer.WB_AGGREGATE_ISO3]
                self.send_json({"indicator": indicator, "records": records})

            elif path == '/api/regional':
                year = int(p('year', '2022'))
                data = DataFetcher.fetch_regional_breakdown(year)
                self.send_json(data)

            elif path == '/api/demographic_transition':
                iso3 = p('iso3', 'WLD')
                inds = DataFetcher.fetch_multi_indicator(
                    [iso3],
                    ["birth_rate", "death_rate", "life_expectancy", "fertility_rate",
                     "urban_population", "gdp_per_capita"]
                )
                if iso3 in inds and CPP_ENGINE_AVAILABLE:
                    d = inds[iso3]
                    result = pop_core.demographic_transition(
                        d.get("birth_rate", 18),
                        d.get("death_rate", 7),
                        d.get("life_expectancy", 72),
                        d.get("fertility_rate", 2.2),
                        d.get("urban_population", 55),
                        d.get("gdp_per_capita", 10000)
                    )
                    self.send_json(result)
                else:
                    self.send_json({"error": "No data available"})

            elif path == '/api/compare':
                countries_str = p('countries', 'USA,CHN,IND,BRA,NGA')
                countries = [c.strip() for c in countries_str.split(',')]
                indicator = p('indicator', 'population')
                start = int(p('start', '1960'))
                end = int(p('end', '2023'))
                code = DataFetcher.WB_INDICATORS.get(indicator, "SP.POP.TOTL")
                result = {}
                for iso in countries:
                    records = DataFetcher.fetch_world_bank_indicator(code, iso, start, end)
                    ts = sorted([r for r in records if r["value"]], key=lambda x: x["year"])
                    result[iso] = [{"year": r["year"], "value": r["value"]} for r in ts]
                self.send_json({"indicator": indicator, "data": result})

            elif path == '/api/cohort_component':
                iso3 = p('iso3', 'WLD')
                horizon = int(p('horizon', '30'))
                # Fetch latest vitals
                def fetch_latest(indicator, default):
                    code = DataFetcher.WB_INDICATORS.get(indicator)
                    if not code: return default
                    recs = DataFetcher.fetch_world_bank_indicator(code, iso3, 2019, 2023)
                    recs = sorted([r for r in recs if r["value"]], key=lambda x: -x["year"])
                    return float(recs[0]["value"]) if recs else default

                pop = fetch_latest("population", 1e7)
                br  = fetch_latest("birth_rate", 18)
                dr  = fetch_latest("death_rate", 7)
                mig = fetch_latest("net_migration", 0)

                if CPP_ENGINE_AVAILABLE:
                    result = pop_core.cohort_component(pop, br, dr, mig, horizon)
                    self.send_json(result)
                else:
                    self.send_json({"error": "C++ engine unavailable"})

            elif path == '/api/worldbank_raw':
                indicator = p('indicator', 'SP.POP.TOTL')
                country = p('country', 'WLD')
                start = int(p('start', '2000'))
                end = int(p('end', '2023'))
                records = DataFetcher.fetch_world_bank_indicator(indicator, country, start, end)
                self.send_json(records)

            else:
                self.send_json({"error": f"Unknown endpoint: {path}"}, 404)

        except Exception as e:
            import traceback
            self.send_json({"error": str(e), "trace": traceback.format_exc()}, 500)

    def do_POST(self):
        length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(length)
        try:
            payload = json.loads(body)
        except Exception:
            payload = {}

        parsed = urlparse(self.path)
        path = parsed.path.rstrip('/')

        try:
            if path == '/api/custom_forecast':
                years = payload.get('years', [])
                pops = payload.get('populations', [])
                future = payload.get('future_years', [])
                model = payload.get('model', 'logistic')
                K = payload.get('carrying_capacity', 1.2e10)

                if not CPP_ENGINE_AVAILABLE:
                    self.send_json({"error": "C++ engine unavailable"})
                    return

                if model == 'logistic':
                    result = pop_core.logistic_growth(years, pops, future, K)
                elif model == 'arima':
                    result = pop_core.arima_forecast(pops, list(range(len(pops), len(pops)+len(future))))
                    for i, r in enumerate(result):
                        r["year"] = future[i] if i < len(future) else future[-1]
                elif model == 'holt_winters':
                    result = pop_core.holt_winters(pops, list(range(len(pops), len(pops)+len(future))))
                    for i, r in enumerate(result):
                        r["year"] = future[i] if i < len(future) else future[-1]
                else:
                    result = []

                self.send_json({"model": model, "predictions": result})

            elif path == '/api/leslie_matrix':
                age_dist = payload.get('age_distribution', [])
                fertility = payload.get('fertility_rates', [])
                survival = payload.get('survival_rates', [])
                steps = payload.get('steps', 10)
                if CPP_ENGINE_AVAILABLE:
                    result = pop_core.leslie_matrix(age_dist, fertility, survival, steps)
                    self.send_json({"projected_age_distribution": result})
                else:
                    self.send_json({"error": "C++ unavailable"})

            elif path == '/api/cluster_custom':
                countries = payload.get('countries', [])
                features = payload.get('features', [])
                k = payload.get('k', 5)
                if CPP_ENGINE_AVAILABLE and countries and features:
                    result = pop_core.kmeans_cluster(countries, features, k)
                    self.send_json({"clusters": result})
                else:
                    self.send_json({"error": "Invalid input or C++ unavailable"})

            else:
                self.send_json({"error": "Unknown POST endpoint"}, 404)

        except Exception as e:
            import traceback
            self.send_json({"error": str(e), "trace": traceback.format_exc()}, 500)

    def _serve_file(self, filename: str, mime_type: str):
        base_dir = os.path.dirname(os.path.abspath(__file__))
        filepath = os.path.join(base_dir, filename)

        if not os.path.exists(filepath):
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"File not found")
            return

        with open(filepath, 'rb') as f:
            content = f.read()

        self.send_response(200)
        self.send_header('Content-Type', mime_type)
        self.send_header('Content-Length', str(len(content)))
        self.end_headers()
        self.wfile.write(content)


# ============================================================
# SERVER MAIN
# ============================================================
def run_server(port: int = 8765, host: str = '0.0.0.0'):
    server = HTTPServer((host, port), APIHandler)
    print(f"""
╔══════════════════════════════════════════════════════════════╗
║       WORLD POPULATION ANALYZER v2.0 - SERVER ONLINE        ║
╠══════════════════════════════════════════════════════════════╣
║  URL:        http://localhost:{port}                           ║
║  C++ Engine: {'✓ LOADED' if CPP_ENGINE_AVAILABLE else '✗ FALLBACK MODE'}                                    ║
║  Data:       World Bank API + REST Countries + UN            ║
╚══════════════════════════════════════════════════════════════╝
    """)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[SERVER] Shutting down...")
        server.shutdown()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 8765))
    run_server(port)

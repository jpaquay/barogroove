# Empirical Pressure Sensitivity Index (PSI) & Historical Weather Join Report

BaroGroove's core thesis is that listeners shift tempo (BPM), valence, energy, and spatiality in response to **barometric pressure derivatives** ($\Delta P_{6h}$). This document specifies the offline-first weather join pipeline, statistical methodology, output schema, and BigQuery cost-ceiling guardrails for measuring empirical pressure sensitivity.

---

## 1. Pipeline Architecture

```mermaid
flowchart LR
    A["Read-Only Scrobble Corpus\n(data/scrobbles/ or user JSONL)"] --> B["Open-Meteo Archive Joiner\n(scripts/backfill_scrobble_weather.py)"]
    C["Open-Meteo Archive Cache\n(.cache/scrobbles/open_meteo_archive/)"] --> B
    B --> D["Weather-Enriched JSONL\n(.cache/scrobbles/scrobbles_weather.jsonl)"]
    D --> E["Pure PSI Analytics\n(backend/app/dataviz/pressure_report.py)"]
    E --> F["JSON & Markdown Reports\n(.cache/scrobbles/pressure_report/)"]
```

- **Read-Only Seed Corpus Invariant**: `data/scrobbles/` is strictly read-only. Every output path (`--output-dir`, `--joined-output`, `--cache-dir`) is guarded by `seed_corpus.refuse_if_seed(...)` and defaults under `.cache/scrobbles/`.
- **Offline-First & Hermetic**: Supports `BG_WEATHER_OFFLINE=1` with disk-cached Open-Meteo Archive payloads, `--fixture` for deterministic CI runs without network access, and `--dry-run` for zero-write in-memory evaluation.

---

## 2. Statistical Methodology

### 2.1 Barometric Regime Bucketing (`pressure_trend_6h`)
Each weather-enriched scrobble carries `pressure_trend_6h = pressure_msl(t) - pressure_msl(t - 6h)` (in hPa) joined on UTC hour:

| Bucket ID | Condition | Atmospheric Regime |
| :--- | :--- | :--- |
| `falling` | `pressure_trend_6h < -4.0` | Approaching trough / low-pressure front ("falling glass") |
| `steady` | `-4.0 <= pressure_trend_6h <= +4.0` | Barometrically stable baseline ("steady glass") |
| `rising` | `pressure_trend_6h > +4.0` | Post-frontal ridge / clearing ("rising glass") |

For each bucket, the report computes mean `bpm`, `valence`, `energy`, and `spatiality`, plus pairwise deltas (`falling_minus_steady`, `rising_minus_steady`, and `falling_minus_rising`). Records lacking `pressure_trend_6h` are excluded from trend buckets rather than imputed.

### 2.2 Pressure Sensitivity Index (PSI) & Sample Size Guard
For any paired weather-to-sonic series $(x_i, y_i)$ with $n$ finite observations:

1. **Sample Size Guard**: If $n < \text{min\_sample\_size}$ (default `10`, minimum `3`), `sufficient_sample` is `false` and `slope`, `intercept`, `pearson_r`, `psi`, `r_squared`, `t_statistic`, and `p_value` degrade honestly to `null`.
2. **OLS Linear Regression**:
   $$\text{slope} = \frac{\sum (x_i - \bar{x})(y_i - \bar{y})}{\sum (x_i - \bar{x})^2}, \quad \text{intercept} = \bar{y} - \text{slope} \cdot \bar{x}$$
3. **Pearson $r$ & PSI**:
   $$r = \frac{\sum (x_i - \bar{x})(y_i - \bar{y})}{\sqrt{\sum (x_i - \bar{x})^2 \sum (y_i - \bar{y})^2}}, \quad \text{PSI} = |r| \in [0, 1]$$
4. **Two-Tailed p-Value Approximation**:
   $$t = r \sqrt{\frac{n - 2}{1 - r^2}}, \quad p = I_{\frac{\text{df}}{\text{df} + t^2}}\!\left(\frac{\text{df}}{2}, \frac{1}{2}\right)$$
   evaluated via the regularized incomplete beta function using modified Lentz's continued fraction (pure Python `math`, zero external dependencies).

Two headline PSI metrics are emitted:
- **`headline_psi`**: `pressure_trend_6h` (hPa/6h) vs `bpm`.
- **`pressure_level_psi`**: `pressure_msl` (hPa) vs `bpm` (directly aligned with `DataVizEngine.summary_stats.pressure_sensitivity_index`).
- **`metric_sensitivities`**: `pressure_trend_6h` vs each of `bpm`, `valence`, `energy`, and `spatiality`.

### 2.3 Seasonal & Time-of-Day Stratification
- **Seasonal** (Northern Hemisphere meteorological seasons, matching default Brussels `50.8503° N`):
  - `winter` (Dec–Feb), `spring` (Mar–May), `summer` (Jun–Aug), `autumn` (Sep–Nov)
  - Emits explicit `winter_vs_summer_deltas` (`winter - summer`).
- **Time-of-Day** (UTC hours):
  - `morning` (`06:00–11:59`), `afternoon` (`12:00–16:59`), `dusk` (`17:00–21:59`), `night` (`22:00–05:59`)
  - Emits explicit `dusk_vs_morning_deltas` (`dusk - morning`).

---

## 3. Output JSON Schema (`PressureSensitivityReport`)

```json
{
  "schema_version": "1.0.0",
  "generated_at": "2026-01-15T00:00:00Z",
  "source": "fixture:deterministic_open_meteo_v1",
  "total_records": 72,
  "weather_matched_records": 72,
  "trend_tagged_records": 72,
  "min_sample_size": 10,
  "falling_threshold_hpa": -4.0,
  "rising_threshold_hpa": 4.0,
  "headline_psi": {
    "x_variable": "pressure_trend_6h",
    "y_variable": "bpm",
    "sample_size": 72,
    "min_sample_size": 10,
    "sufficient_sample": true,
    "slope": 1.8,
    "intercept": 103.85,
    "pearson_r": 0.8565,
    "psi": 0.8565,
    "r_squared": 0.7336,
    "t_statistic": 13.882,
    "p_value": 0.0,
    "significant_p05": true,
    "note": null
  },
  "pressure_level_psi": { "...": "MetricSensitivity" },
  "metric_sensitivities": {
    "bpm": { "...": "MetricSensitivity" },
    "valence": { "...": "MetricSensitivity" },
    "energy": { "...": "MetricSensitivity" },
    "spatiality": { "...": "MetricSensitivity" }
  },
  "pressure_buckets": [
    {
      "bucket": "falling | steady | rising",
      "label": "string",
      "count": 24,
      "mean_pressure_msl": 1005.0,
      "mean_pressure_trend_6h": -6.0,
      "mean_bpm": 93.2,
      "mean_valence": 0.352,
      "mean_energy": 0.448,
      "mean_spatiality": 0.77,
      "deltas_vs_steady": { "bpm": -11.7, "valence": -0.182, "energy": -0.143, "spatiality": 0.1625 }
    }
  ],
  "bucket_deltas": {
    "falling_minus_steady": { "...": "MetricDeltas" },
    "rising_minus_steady": { "...": "MetricDeltas" },
    "falling_minus_rising": { "...": "MetricDeltas" }
  },
  "seasonal_stratification": [ { "...": "StratumSummary" } ],
  "winter_vs_summer_deltas": { "...": "MetricDeltas" },
  "time_of_day_stratification": [ { "...": "StratumSummary" } ],
  "dusk_vs_morning_deltas": { "...": "MetricDeltas" }
}
```

---

## 4. BigQuery Warehouse Schema & Cost-Ceiling Guardrails

When materializing weather-enriched scrobbles in BigQuery (`barogroove-project.barogroove_analytics.scrobbles_weather_hourly`), every analytical query MUST obey BaroGroove's **$0.00 Free-Tier Cost Guardrails** (matching `backend/app/almanac/scrobbles.py`):

### 4.1 BigQuery Job Configuration Guardrails
| Guardrail | Required Setting | Rationale |
| :--- | :--- | :--- |
| **Hard Byte-Billing Ceiling** | `"maximumBytesBilled": "104857600"` (`<= 100 MB`) | Rejects any query that would scan more than 100 MB before execution. The full 160k-row scrobble table is ~24 MB uncompressed, keeping all analytical runs safely under the 100 MB ceiling and within BigQuery's `1 TB/month` free tier. |
| **Server-Side Query Cache** | `"useQueryCache": true` | Reuses BigQuery's free 24-hour cached result store for repeated report runs. |
| **Parameterized Queries** | `queryParameters` (`@user_id`, `@start_date`, `@end_date`) | Prevents SQL injection and enables deterministic cache keying. |
| **Partition & Cluster Pruning** | `PARTITION BY DATE(played_at)` · `CLUSTER BY user_id, weather_theme` | Guarantees date-bounded and tenant-scoped scans read only required partitions. |

### 4.2 Warehouse Table Schema (`scrobbles_weather_hourly`)
| Column | BigQuery Type | Nullable | Description |
| :--- | :--- | :---: | :--- |
| `scrobble_id` | `STRING` | No | Deterministic scrobble / catalog identifier |
| `user_id` | `STRING` | No | Tenant UID (cluster key) |
| `played_at` | `TIMESTAMP` | No | UTC play timestamp (partition key `DATE(played_at)`) |
| `artist` | `STRING` | No | Track artist name |
| `track` | `STRING` | No | Track title |
| `weather_theme` | `STRING` | Yes | Canonical BaroGroove theme ID |
| `bpm_estimate` | `FLOAT64` | Yes | Estimated tempo (BPM) |
| `valence_estimate` | `FLOAT64` | Yes | Estimated valence (`0.0–1.0`) |
| `energy_estimate` | `FLOAT64` | Yes | Estimated energy (`0.0–1.0`) |
| `spatiality_estimate` | `FLOAT64` | Yes | Estimated spatiality (`0.0–1.0`) |
| `pressure_msl` | `FLOAT64` | Yes | Open-Meteo Archive sea-level pressure (hPa) |
| `pressure_trend_6h` | `FLOAT64` | Yes | 6-hour pressure derivative `p(t) - p(t - 6h)` (hPa) |
| `temperature_2m` | `FLOAT64` | Yes | 2m air temperature (°C) |
| `precipitation` | `FLOAT64` | Yes | Hourly precipitation (mm) |
| `weather_lat` | `FLOAT64` | Yes | Rounded latitude (4 decimals) |
| `weather_lon` | `FLOAT64` | Yes | Rounded longitude (4 decimals) |

### 4.3 Reference Parameterized BigQuery SQL (`<= 100 MB` Ceiling)
```sql
SELECT
  CASE
    WHEN pressure_trend_6h < -4.0 THEN 'falling'
    WHEN pressure_trend_6h > 4.0 THEN 'rising'
    ELSE 'steady'
  END AS pressure_bucket,
  COUNT(*) AS sample_size,
  AVG(bpm_estimate) AS mean_bpm,
  AVG(valence_estimate) AS mean_valence,
  AVG(energy_estimate) AS mean_energy,
  AVG(spatiality_estimate) AS mean_spatiality,
  CORR(pressure_trend_6h, bpm_estimate) AS pearson_r_bpm
FROM `barogroove-project.barogroove_analytics.scrobbles_weather_hourly`
WHERE user_id = @user_id
  AND DATE(played_at) BETWEEN @start_date AND @end_date
  AND pressure_trend_6h IS NOT NULL
GROUP BY pressure_bucket;
```

---

## 5. CLI Usage

```bash
# Hermetic deterministic fixture run (writes JSON + Markdown to .cache/scrobbles/pressure_report/)
uv run python -m scripts.run_weather_join_report --fixture

# Zero-write dry-run in CI (stdout JSON only, no disk writes)
uv run python -m scripts.run_weather_join_report --fixture --dry-run

# Render Markdown directly to stdout
uv run python -m scripts.run_weather_join_report --fixture --dry-run --format markdown

# Offline run against cached Open-Meteo archive & custom input JSONL
BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run python -m scripts.run_weather_join_report \
  --input .cache/scrobbles/my_scrobbles.jsonl \
  --output-dir .cache/scrobbles/pressure_report
```

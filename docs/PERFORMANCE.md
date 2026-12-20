# BaroGroove Performance, Cold-Start & Cost Guardrails

This document tracks BaroGroove's Cloud Run cold-start budget, BigQuery OLAP cost guardrails and materialized summary roadmap, and the Flutter Web Skwasm + Brotli benchmark plan.

---

## 1. Cloud Run Cold-Start & Lazy-Import Architecture

Cloud Run scales BaroGroove down to zero when idle. Every eagerly imported SDK (`google.cloud.*`, `google.auth`, `firebase_admin`, `mcp`, `grpc`, `vertexai`) adds hundreds of milliseconds to container startup and bloats RSS before the first `/api/health` probe is served.

### Guardrail Policy

- **Zero heavy SDKs at module import time**: All `google.cloud.*`, `google.auth`, `google.oauth2`, `firebase_admin`, `mcp`, `grpc`, and `vertexai` imports MUST happen lazily inside request/helper functions.
- **Deferred internal heavy modules**: `backend/app/almanac/data_qna.py` and `backend/app/dataviz/engine.py` defer importing `backend.app.almanac.scrobbles` and `backend.app.gemini_client` until runtime handlers execute, keeping standalone module imports fast and decoupled.
- **Token refresh transport isolation**: `backend/app/gcp_auth.py` defers `google.auth` until `get_gcp_adc_token()` is called and defers `google.auth.transport.requests` until credentials actually require a refresh.
- **Automated CI enforcement**: `tests/test_perf_guards.py` and `scripts/profile_startup.py --check` fail if any guarded SDK prefix is loaded during cold import.

### Measured Offline Cold-Start Timings

Measured locally on Python 3.13 (`BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1`) using `uv run python -m scripts.profile_startup --target <target> --format json`:

| Target | Cold Import Time | `sys.modules` Delta | Heavy SDKs Loaded |
| :--- | ---: | ---: | :---: |
| `backend.app.gcp_auth` | `81.45 ms` | `+77` | `0` |
| `backend.app.dataviz.engine` | `175.11 ms` | `+171` | `0` |
| `backend.app.almanac.data_qna` | `221.94 ms` | `+192` | `0` |
| `backend.app.main` (module only) | `438.40 ms` | `+405` | `0` |
| `backend.app.main:app` (`create_app()`) | `702.34 ms` | `+492` | `0` |
| `app:app` (ASGI entrypoint) | `768.09 ms` | `+493` | `0` |

### Running the Startup Profiler

```bash
# Print both JSON metrics and Markdown summary table
BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run python -m scripts.profile_startup

# CI guard mode: exit non-zero if any heavy SDK is eagerly loaded
BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run python -m scripts.profile_startup --check

# Optional latency ceiling guard (e.g. 1500 ms)
BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run python -m scripts.profile_startup --check --max-ms 1500
```

---

## 2. BigQuery Cost Guardrails & Materialized Summary Roadmap

### Active Cost Guardrails

BaroGroove's OLAP warehouse (`barogroove-project.barogroove_analytics.scrobbles` and `track_catalog`) enforces defense-in-depth cost controls:

1. **Explicit Query Cache (`useQueryCache: true`)**: Both `backend.app.almanac.data_qna.build_bq_query_config()` and `backend.app.almanac.scrobbles._run_bigquery_rest_query_cached()` explicitly enable BigQuery's 24-hour native query cache so repeated queries bill `$0.00`.
2. **Hard Billing Ceiling (`maximumBytesBilled`)**:
   - `data_qna.build_bq_query_config()` defaults to `DEFAULT_BQ_MAX_BYTES_BILLED = 100_000_000` (100 MB), configurable via `BG_BQ_MAX_BYTES_BILLED` or an explicit per-call `max_bytes_billed` override (invalid or non-positive values safely fall back to the 100 MB default).
   - `scrobbles._run_bigquery_rest_query_cached()` enforces `"maximumBytesBilled": "104857600"` (100 MiB).
3. **Parameterized Queries**: Cohort lookups use BigQuery named `queryParameters` (`parameterMode: "NAMED"` with `UNNEST(@artists)`) to prevent SQL injection and maximize query-plan reuse.
4. **Two-Tier Application Cache**: Bounded in-memory LRU+TTL cache + runtime disk cache (`seed_corpus.RUNTIME_CACHE_DIR`) absorb repeat dashboard and Data QnA turns before hitting BigQuery REST.

### BigQuery Materialized Summary Roadmap

As multi-user scrobble history grows beyond the initial ~160k-row cohort, full-table scans on `scrobbles` will eventually approach the 100 MB per-query guardrail. The planned rollout keeps queries sub-megabyte and sub-second:

| Phase | Artifact | Partitioning / Clustering | Target Workload | Expected Scan Reduction |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 1 (Current)** | Base tables `scrobbles` + `track_catalog` + Two-Tier LRU/Disk Cache + 100 MB `maximumBytesBilled` | Partition by `DATE(played_at)`, cluster by `user_id, weather_theme, artist_norm` | Single-tenant / small cohort OLAP & Data QnA | Baseline (~5–15 MB uncached, 0 B cached) |
| **Phase 2 (Next)** | Materialized View `mv_user_weather_theme_daily` (`user_id`, `play_date`, `weather_theme`, `play_count`, `sum_bpm`, `bpm_count`) | Auto-refreshed incremental MV clustered by `user_id, weather_theme` | Almanac weather affinity, DataViz KPIs, Data QnA theme queries | **> 95%** (< 500 KB per query) |
| **Phase 3 (Scale)** | Materialized View `mv_user_hourly_circadian` + `mv_user_artist_totals` | Incremental MV clustered by `user_id` | 24h circadian heatmap, Top Artists rank, Playlist Cohort matching | **> 98%** (< 250 KB per query) |
| **Phase 4 (Enrichment)** | Scheduled summary table `user_pressure_bpm_rollups` refreshed daily via BigQuery Scheduled Queries | Partition by `month`, cluster by `user_id` | Barometric Pressure vs. BPM scatter & Pressure Sensitivity Index (`|r|`) | Eliminates repeated weather-join scans |

### Materialized Summary DDL & Opt-In Query Router

- **Idempotent DDL**: [`deploy/bigquery/materialized_summaries.sql`](../deploy/bigquery/materialized_summaries.sql) defines all four summary artifacts against scrubbed `barogroove-project.barogroove_analytics`, clustered by `user_id` (with `user_pressure_bpm_rollups` monthly-partitioned via `DATE_TRUNC(month_start, MONTH)`), 60-minute incremental MV refresh options, and a daily `03:00 UTC` Scheduled Query `MERGE` template.
- **Opt-In Router (`BG_BQ_USE_MATERIALIZED_VIEWS`)**: [`backend/app/almanac/bq_summaries.py`](../backend/app/almanac/bq_summaries.py) is disabled by default (`false`, returning `None` so existing query behavior is unchanged). When enabled (`1`/`true`/`yes`/`on`), it builds strictly parameterized `NAMED` queries (`@user_id`, optional `@weather_theme`, `@since_date`, `@limit`) with `useQueryCache: true` and `maximumBytesBilled <= 100_000_000` (100 MB cap). Wired lazily through `backend.app.almanac.data_qna.maybe_build_summary_query()` to preserve zero heavy-SDK cold imports.
- **Offline Verification**: [`tests/test_bq_summaries_and_bench.py`](../tests/test_bq_summaries_and_bench.py) enforces DDL hygiene, scrubbed project IDs, opt-in routing, SQL-injection resistance, and cold-import isolation.

---

## 3. Flutter Web Skwasm & Brotli Benchmark Plan

The Flutter Web client (`frontend/`) is served behind Cloud Run / Firebase Hosting. Rendering backend choice (CanvasKit vs. Skwasm) and asset compression (Gzip vs. Brotli) dominate first-paint latency on cold browser loads.

### Matrix Under Test

| Variant | Build Command | Compression | Target Runtime |
| :--- | :--- | :--- | :--- |
| **Baseline (CanvasKit + Gzip)** | `flutter build web --release` | Cloud Run `GZipMiddleware` | All browsers |
| **CanvasKit + Brotli** | `flutter build web --release` + pre-compressed `.br` assets | Static Brotli (`br`, quality 11) | Modern Chromium / Firefox / Safari |
| **Skwasm + Brotli (Target)** | `flutter build web --wasm --release` + pre-compressed `.br` | Static Brotli (`br`, quality 11) | Chromium / Safari 18+ with WebAssembly GC + COOP/COEP headers |

### Metrics & Acceptance Budgets

1. **Transfer Size**:
   - Measure total initial JS/WASM + `main.dart.wasm` / `main.dart.js` + `skwasm.wasm` transfer bytes (uncompressed, Gzip-6, Brotli-11).
   - **Target**: `>= 25%` transfer size reduction with Skwasm + Brotli vs. CanvasKit + Gzip.
2. **Startup & Paint Latency (Lighthouse CI, throttled Fast 3G & Desktop Cable)**:
   - First Contentful Paint (FCP): **<= 1.8 s** (desktop), **<= 3.0 s** (mobile).
   - Largest Contentful Paint (LCP): **<= 2.5 s** (desktop).
   - First Flutter Frame (`flutter-first-frame` custom performance mark): **<= 2.2 s** (desktop).
3. **Runtime Frame Stability**:
   - Measure 95th-percentile frame build + raster time while animating the Barometric Weather Stage and DataViz charts.
   - **Target**: `p95 <= 16.6 ms` (60 fps) with zero Skwasm shader-compilation jank spikes > 50 ms.
4. **Header & Fallback Verification**:
   - Verify `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Embedder-Policy: credentialless` (or `require-corp`) are compatible with third-party OAuth popups (Spotify / Last.fm / Firebase Auth) before enabling multi-threaded Skwasm in production; confirm automatic fallback to CanvasKit when `SharedArrayBuffer` / WasmGC is unavailable.

### Running the Offline Web Bundle Benchmark

[`scripts/benchmark_web_bundle.py`](../scripts/benchmark_web_bundle.py) reports raw, Gzip-6, and Brotli-11 transfer sizes (JSON + Markdown) against the `>= 25%` Skwasm + Brotli reduction budget. It makes zero network calls and skips live Brotli-11 compression gracefully (`None`) when the optional `brotli` package and `.br` sidecars are absent:

```bash
# Offline deterministic synthetic CanvasKit + Skwasm manifest (CI mode)
BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run python -m scripts.benchmark_web_bundle --fixture

# Analyze a real Flutter Web build output directory
BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run python -m scripts.benchmark_web_bundle --build-dir frontend/build/web

# JSON-only output (optional --strict fails if target budget is not met)
BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1 uv run python -m scripts.benchmark_web_bundle --fixture --format json
```

-- BaroGroove BigQuery Materialized Summary Views & Scheduled Rollup Table
--
-- Dataset: barogroove-project.barogroove_analytics (scrubbed placeholder;
-- substitute your target GCP project ID outside version control when applying).
--
-- All statements are idempotent (`IF NOT EXISTS`) so this script can be safely
-- re-run during bootstrap or CI validation.
--
-- Refresh Cadence & Cost Guardrails:
--   - Incremental Materialized Views (mv_user_weather_theme_daily,
--     mv_user_hourly_circadian, mv_user_artist_totals):
--       * `enable_refresh = true`, `refresh_interval_minutes = 60`
--       * Auto-refreshed incrementally by BigQuery; expected per-query scan is
--         < 500 KB (> 95% reduction vs. base `scrobbles` scans).
--   - Scheduled Rollup Table (user_pressure_bpm_rollups):
--       * Refreshed daily at 03:00 UTC via a BigQuery Scheduled Query reading
--         only the trailing 2 months from `scrobbles_weather_hourly`.
--   - Query Cost Ceilings (enforced by `backend/app/almanac/bq_summaries.py`):
--       * `useQueryCache = true` (BigQuery 24-hour cache -> $0.00 repeat scans)
--       * `maximumBytesBilled <= 100000000` (100 MB hard ceiling per query)
--       * `parameterMode = "NAMED"` (strict @user_id tenant isolation)
--       * Note: BigQuery computes average BPM/energy safely from SUM / COUNT
--         columns to remain compatible with incremental materialized views.

-- ---------------------------------------------------------------------------
-- 1. Daily Weather-Theme Affinity Materialized View (Phase 2)
-- ---------------------------------------------------------------------------
-- Serves Almanac weather affinity, DataViz KPIs, and Data QnA theme breakdowns.
CREATE MATERIALIZED VIEW IF NOT EXISTS
  `barogroove-project.barogroove_analytics.mv_user_weather_theme_daily`
PARTITION BY play_date
CLUSTER BY user_id, weather_theme
OPTIONS (
  enable_refresh = true,
  refresh_interval_minutes = 60,
  description = "Incremental daily scrobble and BPM/energy aggregates keyed by user_id and weather_theme.",
  labels = [("app", "barogroove"), ("layer", "analytics_mv")]
)
AS
SELECT
  user_id,
  played_date AS play_date,
  weather_theme,
  COUNT(*) AS play_count,
  SUM(bpm_estimate) AS sum_bpm,
  COUNT(bpm_estimate) AS bpm_count,
  SUM(energy_estimate) AS sum_energy,
  COUNT(energy_estimate) AS energy_count
FROM `barogroove-project.barogroove_analytics.scrobbles`
GROUP BY
  user_id,
  played_date,
  weather_theme;

-- ---------------------------------------------------------------------------
-- 2. 24-Hour Circadian Listening Materialized View (Phase 3)
-- ---------------------------------------------------------------------------
-- Serves 24-hour circadian heatmaps and time-of-day Data QnA queries.
CREATE MATERIALIZED VIEW IF NOT EXISTS
  `barogroove-project.barogroove_analytics.mv_user_hourly_circadian`
CLUSTER BY user_id, hour_utc
OPTIONS (
  enable_refresh = true,
  refresh_interval_minutes = 60,
  description = "Incremental 24-hour UTC circadian scrobble totals clustered by user_id.",
  labels = [("app", "barogroove"), ("layer", "analytics_mv")]
)
AS
SELECT
  user_id,
  hour_utc,
  COUNT(*) AS play_count,
  SUM(bpm_estimate) AS sum_bpm,
  COUNT(bpm_estimate) AS bpm_count,
  SUM(energy_estimate) AS sum_energy,
  COUNT(energy_estimate) AS energy_count
FROM `barogroove-project.barogroove_analytics.scrobbles`
GROUP BY
  user_id,
  hour_utc;

-- ---------------------------------------------------------------------------
-- 3. Per-User Artist Totals Materialized View (Phase 3)
-- ---------------------------------------------------------------------------
-- Serves Top Artists rankings, Data QnA leaderboards, and Playlist Cohort joins.
CREATE MATERIALIZED VIEW IF NOT EXISTS
  `barogroove-project.barogroove_analytics.mv_user_artist_totals`
CLUSTER BY user_id, artist_norm
OPTIONS (
  enable_refresh = true,
  refresh_interval_minutes = 60,
  description = "Incremental per-user artist scrobble totals and sonic DNA sums clustered by user_id.",
  labels = [("app", "barogroove"), ("layer", "analytics_mv")]
)
AS
SELECT
  user_id,
  artist_norm,
  artist,
  COUNT(*) AS play_count,
  SUM(bpm_estimate) AS sum_bpm,
  COUNT(bpm_estimate) AS bpm_count,
  SUM(energy_estimate) AS sum_energy,
  COUNT(energy_estimate) AS energy_count,
  MIN(played_at) AS first_played_at,
  MAX(played_at) AS last_played_at
FROM `barogroove-project.barogroove_analytics.scrobbles`
GROUP BY
  user_id,
  artist_norm,
  artist;

-- ---------------------------------------------------------------------------
-- 4. Monthly Barometric Pressure vs. BPM Rollup Table (Phase 4)
-- ---------------------------------------------------------------------------
-- Serves Pressure Sensitivity Index (|r|) and barometric scatter visualizations
-- without repeatedly scanning the weather-joined `scrobbles_weather_hourly` table.
CREATE TABLE IF NOT EXISTS
  `barogroove-project.barogroove_analytics.user_pressure_bpm_rollups` (
    user_id STRING NOT NULL,
    month_start DATE NOT NULL,
    pressure_bucket STRING NOT NULL,
    weather_theme STRING,
    sample_size INT64 NOT NULL,
    mean_pressure_msl FLOAT64,
    mean_pressure_trend_6h FLOAT64,
    sum_bpm FLOAT64,
    mean_bpm FLOAT64,
    mean_valence FLOAT64,
    mean_energy FLOAT64,
    mean_spatiality FLOAT64,
    pearson_r_bpm FLOAT64,
    refreshed_at TIMESTAMP NOT NULL
  )
PARTITION BY DATE_TRUNC(month_start, MONTH)
CLUSTER BY user_id, pressure_bucket
OPTIONS (
  description = "Daily-scheduled monthly barometric pressure vs. BPM rollups (<= 100 MB refresh ceiling).",
  labels = [("app", "barogroove"), ("layer", "analytics_rollup")]
);

-- ---------------------------------------------------------------------------
-- Scheduled Query Reference Template (Daily at 03:00 UTC)
-- ---------------------------------------------------------------------------
-- Configure with:
--   * Schedule: `every day 03:00` (UTC)
--   * `useQueryCache = true`
--   * `maximumBytesBilled = 100000000` (100 MB hard ceiling)
--   * Trailing 2-month window keeps daily scans under ~1 MB.
--
-- MERGE `barogroove-project.barogroove_analytics.user_pressure_bpm_rollups` AS target
-- USING (
--   SELECT
--     user_id,
--     DATE_TRUNC(DATE(played_at), MONTH) AS month_start,
--     CASE
--       WHEN pressure_trend_6h < -4.0 THEN 'falling'
--       WHEN pressure_trend_6h > 4.0 THEN 'rising'
--       ELSE 'steady'
--     END AS pressure_bucket,
--     weather_theme,
--     COUNT(*) AS sample_size,
--     AVG(pressure_msl) AS mean_pressure_msl,
--     AVG(pressure_trend_6h) AS mean_pressure_trend_6h,
--     SUM(bpm_estimate) AS sum_bpm,
--     AVG(bpm_estimate) AS mean_bpm,
--     AVG(valence_estimate) AS mean_valence,
--     AVG(energy_estimate) AS mean_energy,
--     AVG(spatiality_estimate) AS mean_spatiality,
--     CORR(pressure_trend_6h, bpm_estimate) AS pearson_r_bpm,
--     CURRENT_TIMESTAMP() AS refreshed_at
--   FROM `barogroove-project.barogroove_analytics.scrobbles_weather_hourly`
--   WHERE DATE(played_at) >= DATE_TRUNC(DATE_SUB(CURRENT_DATE(), INTERVAL 1 MONTH), MONTH)
--     AND pressure_trend_6h IS NOT NULL
--   GROUP BY user_id, month_start, pressure_bucket, weather_theme
-- ) AS src
-- ON target.user_id = src.user_id
--    AND target.month_start = src.month_start
--    AND target.pressure_bucket = src.pressure_bucket
--    AND IFNULL(target.weather_theme, '') = IFNULL(src.weather_theme, '')
-- WHEN MATCHED THEN UPDATE SET
--   sample_size = src.sample_size,
--   mean_pressure_msl = src.mean_pressure_msl,
--   mean_pressure_trend_6h = src.mean_pressure_trend_6h,
--   sum_bpm = src.sum_bpm,
--   mean_bpm = src.mean_bpm,
--   mean_valence = src.mean_valence,
--   mean_energy = src.mean_energy,
--   mean_spatiality = src.mean_spatiality,
--   pearson_r_bpm = src.pearson_r_bpm,
--   refreshed_at = src.refreshed_at
-- WHEN NOT MATCHED THEN INSERT ROW;

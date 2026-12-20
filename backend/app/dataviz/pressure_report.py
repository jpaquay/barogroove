"""Pure offline analytics for BaroGroove's empirical Pressure Sensitivity Index (PSI).

Computes deterministic, honest barometric-to-sonic telemetry metrics from
weather-enriched scrobble records (produced by ``scripts/backfill_scrobble_weather.py``):

- Bucketed BPM, valence, energy, and spatiality means and deltas across:
  * **Falling glass** (``pressure_trend_6h < -4.0 hPa/6h``)
  * **Steady glass** (``-4.0 <= pressure_trend_6h <= +4.0 hPa/6h``)
  * **Rising glass** (``pressure_trend_6h > +4.0 hPa/6h``)
- Measured **Pressure Sensitivity Index (PSI)**: OLS slope, signed Pearson ``r``,
  ``|r|`` magnitude, Student's ``t`` statistic, two-tailed ``p``-value
  approximation (regularized incomplete beta function), and an explicit
  minimum sample size guard (``min_sample_size``, default ``10``).
- **Seasonal** (winter vs summer, plus spring/autumn) and **time-of-day**
  (dusk vs morning, plus afternoon/night) stratification.

Every statistic degrades honestly to ``None`` when data is missing, variance is
zero, or sample size falls below ``min_sample_size``. Zero network calls or
filesystem writes occur in this module.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

FALLING_THRESHOLD_HPA: float = -4.0
RISING_THRESHOLD_HPA: float = 4.0
DEFAULT_MIN_SAMPLE_SIZE: int = 10

PressureBucketId = Literal["falling", "steady", "rising"]
SeasonId = Literal["winter", "spring", "summer", "autumn"]
TimeOfDayId = Literal["morning", "afternoon", "dusk", "night"]

_BUCKET_ORDER: tuple[PressureBucketId, ...] = ("falling", "steady", "rising")
_BUCKET_LABELS: dict[PressureBucketId, str] = {
    "falling": "Falling glass (< -4.0 hPa/6h)",
    "steady": "Steady glass (-4.0 to +4.0 hPa/6h)",
    "rising": "Rising glass (> +4.0 hPa/6h)",
}

_SEASON_ORDER: tuple[SeasonId, ...] = ("winter", "spring", "summer", "autumn")
_SEASON_LABELS: dict[SeasonId, str] = {
    "winter": "Winter (Dec-Feb)",
    "spring": "Spring (Mar-May)",
    "summer": "Summer (Jun-Aug)",
    "autumn": "Autumn (Sep-Nov)",
}

_TOD_ORDER: tuple[TimeOfDayId, ...] = ("morning", "afternoon", "dusk", "night")
_TOD_LABELS: dict[TimeOfDayId, str] = {
    "morning": "Morning (06:00-11:59 UTC)",
    "afternoon": "Afternoon (12:00-16:59 UTC)",
    "dusk": "Dusk (17:00-21:59 UTC)",
    "night": "Night (22:00-05:59 UTC)",
}


class MetricDeltas(BaseModel):
    """Difference in mean sonic features between two regimes or strata."""

    bpm: float | None = Field(default=None, description="Mean BPM difference (left - right).")
    valence: float | None = Field(default=None, description="Mean valence difference (left - right).")
    energy: float | None = Field(default=None, description="Mean energy difference (left - right).")
    spatiality: float | None = Field(default=None, description="Mean spatiality difference (left - right).")


class PressureBucketStats(BaseModel):
    """Aggregated sonic telemetry for one 6-hour barometric trend regime."""

    bucket: PressureBucketId = Field(..., description="Barometric trend bucket id.")
    label: str = Field(..., description="Human-readable bucket description.")
    count: int = Field(default=0, ge=0, description="Number of trend-tagged scrobbles in this bucket.")
    mean_pressure_msl: float | None = Field(default=None, description="Mean sea-level pressure (hPa).")
    mean_pressure_trend_6h: float | None = Field(default=None, description="Mean 6h pressure trend (hPa/6h).")
    mean_bpm: float | None = Field(default=None, description="Mean tempo (BPM).")
    mean_valence: float | None = Field(default=None, description="Mean valence (0.0-1.0).")
    mean_energy: float | None = Field(default=None, description="Mean energy (0.0-1.0).")
    mean_spatiality: float | None = Field(default=None, description="Mean spatiality (0.0-1.0).")
    deltas_vs_steady: MetricDeltas = Field(
        default_factory=MetricDeltas,
        description="Mean sonic deltas relative to the steady glass bucket.",
    )


class BucketDeltas(BaseModel):
    """Pairwise sonic feature deltas across falling, steady, and rising glass."""

    falling_minus_steady: MetricDeltas = Field(default_factory=MetricDeltas)
    rising_minus_steady: MetricDeltas = Field(default_factory=MetricDeltas)
    falling_minus_rising: MetricDeltas = Field(default_factory=MetricDeltas)


class MetricSensitivity(BaseModel):
    """Measured linear sensitivity and Pearson correlation with sample-size guard."""

    x_variable: str = Field(..., description="Independent weather variable (e.g. pressure_trend_6h).")
    y_variable: str = Field(
        ..., description="Dependent sonic variable (e.g. bpm, valence, energy, spatiality)."
    )
    sample_size: int = Field(default=0, ge=0, description="Paired observations available.")
    min_sample_size: int = Field(default=DEFAULT_MIN_SAMPLE_SIZE, ge=3, description="Guardrail threshold.")
    sufficient_sample: bool = Field(default=False, description="True iff sample_size >= min_sample_size.")
    slope: float | None = Field(default=None, description="OLS regression slope (y-units per hPa).")
    intercept: float | None = Field(default=None, description="OLS regression intercept.")
    pearson_r: float | None = Field(default=None, description="Signed Pearson correlation r in [-1, 1].")
    psi: float | None = Field(default=None, description="Pressure Sensitivity Index |r| in [0, 1].")
    r_squared: float | None = Field(default=None, description="Coefficient of determination r^2.")
    t_statistic: float | None = Field(default=None, description="Student's t statistic for r != 0.")
    p_value: float | None = Field(default=None, description="Two-tailed p-value approximation.")
    significant_p05: bool = Field(
        default=False,
        description="True iff sufficient_sample and p_value < 0.05.",
    )
    note: str | None = Field(default=None, description="Diagnostic note when guarded or degenerate.")


class StratumSummary(BaseModel):
    """Stratified weather-to-music metrics for a season or time-of-day slice."""

    stratum: str = Field(..., description="Stratum identifier.")
    label: str = Field(..., description="Human-readable stratum label.")
    count: int = Field(default=0, ge=0, description="Weather-matched scrobbles in this stratum.")
    mean_pressure_msl: float | None = Field(default=None)
    mean_pressure_trend_6h: float | None = Field(default=None)
    mean_bpm: float | None = Field(default=None)
    mean_valence: float | None = Field(default=None)
    mean_energy: float | None = Field(default=None)
    mean_spatiality: float | None = Field(default=None)
    bpm_vs_trend_sensitivity: MetricSensitivity = Field(
        ..., description="PSI of BPM against pressure_trend_6h within this stratum."
    )


class PressureSensitivityReport(BaseModel):
    """Complete empirical Pressure Sensitivity Index report."""

    schema_version: str = Field(default="1.0.0")
    generated_at: str = Field(..., description="UTC ISO-8601 generation timestamp.")
    source: str = Field(default="unknown", description="Dataset source identifier.")
    total_records: int = Field(default=0, ge=0)
    weather_matched_records: int = Field(default=0, ge=0)
    trend_tagged_records: int = Field(default=0, ge=0)
    min_sample_size: int = Field(default=DEFAULT_MIN_SAMPLE_SIZE, ge=3)
    falling_threshold_hpa: float = Field(default=FALLING_THRESHOLD_HPA)
    rising_threshold_hpa: float = Field(default=RISING_THRESHOLD_HPA)
    headline_psi: MetricSensitivity = Field(
        ..., description="Primary PSI: 6-hour pressure trend (hPa/6h) vs BPM."
    )
    pressure_level_psi: MetricSensitivity = Field(
        ..., description="Absolute sea-level pressure (hPa) vs BPM (aligned with DataViz dashboard PSI)."
    )
    metric_sensitivities: dict[str, MetricSensitivity] = Field(
        default_factory=dict,
        description="Sensitivity of bpm, valence, energy, and spatiality against pressure_trend_6h.",
    )
    pressure_buckets: list[PressureBucketStats] = Field(default_factory=list)
    bucket_deltas: BucketDeltas = Field(default_factory=BucketDeltas)
    seasonal_stratification: list[StratumSummary] = Field(default_factory=list)
    winter_vs_summer_deltas: MetricDeltas = Field(default_factory=MetricDeltas)
    time_of_day_stratification: list[StratumSummary] = Field(default_factory=list)
    dusk_vs_morning_deltas: MetricDeltas = Field(default_factory=MetricDeltas)


# ---------------------------------------------------------------------------
# Internal normalization & pure statistical helpers
# ---------------------------------------------------------------------------


def _opt_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return num


def _first_float(record: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        if key in record:
            val = _opt_float(record.get(key))
            if val is not None:
                return val
    return None


def _parse_utc_timestamp(record: dict[str, Any]) -> datetime | None:
    uts = record.get("uts")
    if uts is not None and not isinstance(uts, bool):
        try:
            return datetime.fromtimestamp(int(uts), tz=UTC)
        except (TypeError, ValueError, OSError):
            pass

    for field in ("played_at", "last_played_at", "timestamp"):
        raw = record.get(field)
        if not raw:
            continue
        if isinstance(raw, datetime):
            return raw.astimezone(UTC) if raw.tzinfo else raw.replace(tzinfo=UTC)
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                continue
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            try:
                dt = datetime.fromisoformat(text)
                return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
            except ValueError:
                continue
    return None


def classify_pressure_bucket(
    pressure_trend_6h: float | None,
    *,
    falling_threshold: float = FALLING_THRESHOLD_HPA,
    rising_threshold: float = RISING_THRESHOLD_HPA,
) -> PressureBucketId | None:
    """Classify a 6-hour barometric trend into falling, steady, or rising glass."""
    if pressure_trend_6h is None or not math.isfinite(pressure_trend_6h):
        return None
    if pressure_trend_6h < falling_threshold:
        return "falling"
    if pressure_trend_6h > rising_threshold:
        return "rising"
    return "steady"


def classify_season(dt: datetime | None) -> SeasonId | None:
    """Classify a UTC timestamp into a Northern Hemisphere meteorological season."""
    if dt is None:
        return None
    month = dt.astimezone(UTC).month
    if month in (12, 1, 2):
        return "winter"
    if month in (3, 4, 5):
        return "spring"
    if month in (6, 7, 8):
        return "summer"
    return "autumn"


def classify_time_of_day(dt: datetime | None) -> TimeOfDayId | None:
    """Classify a UTC timestamp into morning, afternoon, dusk, or night."""
    if dt is None:
        return None
    hour = dt.astimezone(UTC).hour
    if 6 <= hour <= 11:
        return "morning"
    if 12 <= hour <= 16:
        return "afternoon"
    if 17 <= hour <= 21:
        return "dusk"
    return "night"


def _betacf(a: float, b: float, x: float) -> float:
    """Evaluate continued fraction for incomplete beta function via modified Lentz's method."""
    max_iter = 200
    eps = 3.0e-12
    fpmin = 1.0e-30

    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d

    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c

        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def _regularized_incomplete_beta(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta function I_x(a, b) for 0 <= x <= 1."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def two_tailed_t_pvalue(t_stat: float, df: int) -> float:
    """Compute the two-tailed Student's t p-value for ``|t_stat|`` with ``df`` degrees of freedom."""
    if df <= 0:
        return 1.0
    t_abs = abs(t_stat)
    if not math.isfinite(t_abs):
        return 0.0
    if t_abs == 0.0:
        return 1.0
    x = df / (df + t_abs * t_abs)
    p_val = _regularized_incomplete_beta(0.5 * df, 0.5, x)
    return max(0.0, min(1.0, p_val))


def compute_metric_sensitivity(
    xs: Sequence[float],
    ys: Sequence[float],
    *,
    x_variable: str,
    y_variable: str,
    min_sample_size: int = DEFAULT_MIN_SAMPLE_SIZE,
) -> MetricSensitivity:
    """Compute OLS slope, Pearson r, PSI (|r|), and two-tailed p-value with a sample-size guard."""
    guard = max(3, int(min_sample_size))
    pairs = [
        (float(x), float(y)) for x, y in zip(xs, ys, strict=True) if math.isfinite(x) and math.isfinite(y)
    ]
    n = len(pairs)
    if n < guard:
        return MetricSensitivity(
            x_variable=x_variable,
            y_variable=y_variable,
            sample_size=n,
            min_sample_size=guard,
            sufficient_sample=False,
            note=f"Insufficient sample size (n={n} < min_sample_size={guard}).",
        )

    mean_x = sum(x for x, _ in pairs) / n
    mean_y = sum(y for _, y in pairs) / n
    var_x = sum((x - mean_x) ** 2 for x, _ in pairs)
    var_y = sum((y - mean_y) ** 2 for _, y in pairs)
    cov_xy = sum((x - mean_x) * (y - mean_y) for x, y in pairs)

    if var_x <= 0.0:
        return MetricSensitivity(
            x_variable=x_variable,
            y_variable=y_variable,
            sample_size=n,
            min_sample_size=guard,
            sufficient_sample=True,
            note=f"Zero variance in {x_variable}; slope and correlation undefined.",
        )

    slope = cov_xy / var_x
    intercept = mean_y - slope * mean_x

    if var_y <= 0.0:
        return MetricSensitivity(
            x_variable=x_variable,
            y_variable=y_variable,
            sample_size=n,
            min_sample_size=guard,
            sufficient_sample=True,
            slope=round(slope, 6),
            intercept=round(intercept, 4),
            pearson_r=0.0,
            psi=0.0,
            r_squared=0.0,
            t_statistic=0.0,
            p_value=1.0,
            significant_p05=False,
            note=f"Zero variance in {y_variable}; correlation is 0.",
        )

    r = max(-1.0, min(1.0, cov_xy / math.sqrt(var_x * var_y)))
    r_sq = r * r
    df = n - 2
    if r_sq >= 1.0 - 1e-12:
        t_stat = math.copysign(1e6, r)
        p_val = 0.0
    else:
        t_stat = r * math.sqrt(df / (1.0 - r_sq))
        p_val = two_tailed_t_pvalue(t_stat, df)

    return MetricSensitivity(
        x_variable=x_variable,
        y_variable=y_variable,
        sample_size=n,
        min_sample_size=guard,
        sufficient_sample=True,
        slope=round(slope, 6),
        intercept=round(intercept, 4),
        pearson_r=round(r, 4),
        psi=round(abs(r), 4),
        r_squared=round(r_sq, 4),
        t_statistic=round(t_stat, 4),
        p_value=round(p_val, 6),
        significant_p05=p_val < 0.05,
    )


def _mean(values: list[float], *, digits: int = 4) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), digits)


def _diff(left: float | None, right: float | None, *, digits: int = 4) -> float | None:
    if left is None or right is None:
        return None
    return round(left - right, digits)


class _NormalizedRow:
    __slots__ = (
        "pressure_msl",
        "pressure_trend_6h",
        "bpm",
        "valence",
        "energy",
        "spatiality",
        "dt",
        "bucket",
        "season",
        "time_of_day",
    )

    def __init__(
        self,
        *,
        pressure_msl: float | None,
        pressure_trend_6h: float | None,
        bpm: float | None,
        valence: float | None,
        energy: float | None,
        spatiality: float | None,
        dt: datetime | None,
        falling_threshold: float,
        rising_threshold: float,
    ) -> None:
        self.pressure_msl = pressure_msl
        self.pressure_trend_6h = pressure_trend_6h
        self.bpm = bpm
        self.valence = valence
        self.energy = energy
        self.spatiality = spatiality
        self.dt = dt
        self.bucket = classify_pressure_bucket(
            pressure_trend_6h,
            falling_threshold=falling_threshold,
            rising_threshold=rising_threshold,
        )
        self.season = classify_season(dt)
        self.time_of_day = classify_time_of_day(dt)


def _normalize_record(
    record: dict[str, Any],
    *,
    falling_threshold: float,
    rising_threshold: float,
) -> _NormalizedRow:
    p_msl = _first_float(record, ("pressure_msl", "pressure_hpa"))
    if p_msl is not None and not (850.0 <= p_msl <= 1085.0):
        p_msl = None

    trend = _first_float(record, ("pressure_trend_6h",))
    bpm = _first_float(record, ("bpm", "bpm_estimate"))
    if bpm is not None and bpm <= 0.0:
        bpm = None

    valence = _first_float(record, ("valence", "valence_estimate"))
    if valence is not None:
        valence = max(0.0, min(1.0, valence))

    energy = _first_float(record, ("energy", "energy_estimate"))
    if energy is not None:
        energy = max(0.0, min(1.0, energy))

    spatiality = _first_float(record, ("spatiality", "spatiality_estimate"))
    if spatiality is not None:
        spatiality = max(0.0, min(1.0, spatiality))

    dt = _parse_utc_timestamp(record)
    return _NormalizedRow(
        pressure_msl=p_msl,
        pressure_trend_6h=trend,
        bpm=bpm,
        valence=valence,
        energy=energy,
        spatiality=spatiality,
        dt=dt,
        falling_threshold=falling_threshold,
        rising_threshold=rising_threshold,
    )


def _extract_pairs(
    rows: list[_NormalizedRow],
    x_attr: str,
    y_attr: str,
) -> tuple[list[float], list[float]]:
    xs: list[float] = []
    ys: list[float] = []
    for row in rows:
        xv = getattr(row, x_attr)
        yv = getattr(row, y_attr)
        if xv is not None and yv is not None:
            xs.append(xv)
            ys.append(yv)
    return xs, ys


def _build_stratum_summary(
    stratum: str,
    label: str,
    rows: list[_NormalizedRow],
    *,
    min_sample_size: int,
) -> StratumSummary:
    xs, ys = _extract_pairs(rows, "pressure_trend_6h", "bpm")
    sens = compute_metric_sensitivity(
        xs,
        ys,
        x_variable="pressure_trend_6h",
        y_variable="bpm",
        min_sample_size=min_sample_size,
    )
    return StratumSummary(
        stratum=stratum,
        label=label,
        count=len(rows),
        mean_pressure_msl=_mean([r.pressure_msl for r in rows if r.pressure_msl is not None], digits=2),
        mean_pressure_trend_6h=_mean(
            [r.pressure_trend_6h for r in rows if r.pressure_trend_6h is not None], digits=3
        ),
        mean_bpm=_mean([r.bpm for r in rows if r.bpm is not None], digits=2),
        mean_valence=_mean([r.valence for r in rows if r.valence is not None], digits=4),
        mean_energy=_mean([r.energy for r in rows if r.energy is not None], digits=4),
        mean_spatiality=_mean([r.spatiality for r in rows if r.spatiality is not None], digits=4),
        bpm_vs_trend_sensitivity=sens,
    )


def _metric_deltas_between(
    left: StratumSummary | PressureBucketStats, right: StratumSummary | PressureBucketStats
) -> MetricDeltas:
    return MetricDeltas(
        bpm=_diff(left.mean_bpm, right.mean_bpm, digits=2),
        valence=_diff(left.mean_valence, right.mean_valence, digits=4),
        energy=_diff(left.mean_energy, right.mean_energy, digits=4),
        spatiality=_diff(left.mean_spatiality, right.mean_spatiality, digits=4),
    )


def build_pressure_sensitivity_report(
    records: Iterable[dict[str, Any]],
    *,
    source: str = "scrobbles_weather",
    min_sample_size: int = DEFAULT_MIN_SAMPLE_SIZE,
    falling_threshold: float = FALLING_THRESHOLD_HPA,
    rising_threshold: float = RISING_THRESHOLD_HPA,
    generated_at: str | None = None,
) -> PressureSensitivityReport:
    """Compute the full empirical Pressure Sensitivity Index report from weather-enriched scrobbles."""
    guard = max(3, int(min_sample_size))
    ts = generated_at or datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    all_rows = [
        _normalize_record(
            rec,
            falling_threshold=falling_threshold,
            rising_threshold=rising_threshold,
        )
        for rec in records
    ]
    weather_rows = [r for r in all_rows if r.pressure_msl is not None]
    trend_rows = [r for r in all_rows if r.pressure_trend_6h is not None]

    # Headline PSI (6h trend vs BPM) & absolute pressure level PSI (pressure_msl vs BPM)
    t_xs, t_ys = _extract_pairs(trend_rows, "pressure_trend_6h", "bpm")
    headline_psi = compute_metric_sensitivity(
        t_xs,
        t_ys,
        x_variable="pressure_trend_6h",
        y_variable="bpm",
        min_sample_size=guard,
    )
    p_xs, p_ys = _extract_pairs(weather_rows, "pressure_msl", "bpm")
    pressure_level_psi = compute_metric_sensitivity(
        p_xs,
        p_ys,
        x_variable="pressure_msl",
        y_variable="bpm",
        min_sample_size=guard,
    )

    metric_sensitivities: dict[str, MetricSensitivity] = {}
    for metric in ("bpm", "valence", "energy", "spatiality"):
        m_xs, m_ys = _extract_pairs(trend_rows, "pressure_trend_6h", metric)
        metric_sensitivities[metric] = compute_metric_sensitivity(
            m_xs,
            m_ys,
            x_variable="pressure_trend_6h",
            y_variable=metric,
            min_sample_size=guard,
        )

    # Pressure trend buckets
    buckets_map: dict[PressureBucketId, list[_NormalizedRow]] = {b: [] for b in _BUCKET_ORDER}
    for row in trend_rows:
        if row.bucket is not None:
            buckets_map[row.bucket].append(row)

    raw_bucket_stats: dict[PressureBucketId, PressureBucketStats] = {}
    for bucket_id in _BUCKET_ORDER:
        b_rows = buckets_map[bucket_id]
        raw_bucket_stats[bucket_id] = PressureBucketStats(
            bucket=bucket_id,
            label=_BUCKET_LABELS[bucket_id],
            count=len(b_rows),
            mean_pressure_msl=_mean([r.pressure_msl for r in b_rows if r.pressure_msl is not None], digits=2),
            mean_pressure_trend_6h=_mean(
                [r.pressure_trend_6h for r in b_rows if r.pressure_trend_6h is not None], digits=3
            ),
            mean_bpm=_mean([r.bpm for r in b_rows if r.bpm is not None], digits=2),
            mean_valence=_mean([r.valence for r in b_rows if r.valence is not None], digits=4),
            mean_energy=_mean([r.energy for r in b_rows if r.energy is not None], digits=4),
            mean_spatiality=_mean([r.spatiality for r in b_rows if r.spatiality is not None], digits=4),
        )

    steady_stats = raw_bucket_stats["steady"]
    pressure_buckets: list[PressureBucketStats] = []
    for bucket_id in _BUCKET_ORDER:
        st = raw_bucket_stats[bucket_id]
        deltas = _metric_deltas_between(st, steady_stats)
        pressure_buckets.append(st.model_copy(update={"deltas_vs_steady": deltas}))

    bucket_deltas = BucketDeltas(
        falling_minus_steady=_metric_deltas_between(raw_bucket_stats["falling"], steady_stats),
        rising_minus_steady=_metric_deltas_between(raw_bucket_stats["rising"], steady_stats),
        falling_minus_rising=_metric_deltas_between(raw_bucket_stats["falling"], raw_bucket_stats["rising"]),
    )

    # Seasonal stratification
    season_map: dict[SeasonId, list[_NormalizedRow]] = {s: [] for s in _SEASON_ORDER}
    for row in weather_rows:
        if row.season is not None:
            season_map[row.season].append(row)

    seasonal_list = [
        _build_stratum_summary(s, _SEASON_LABELS[s], season_map[s], min_sample_size=guard)
        for s in _SEASON_ORDER
    ]
    seasonal_by_id = {item.stratum: item for item in seasonal_list}
    winter_vs_summer_deltas = _metric_deltas_between(seasonal_by_id["winter"], seasonal_by_id["summer"])

    # Time-of-day stratification
    tod_map: dict[TimeOfDayId, list[_NormalizedRow]] = {t: [] for t in _TOD_ORDER}
    for row in weather_rows:
        if row.time_of_day is not None:
            tod_map[row.time_of_day].append(row)

    tod_list = [
        _build_stratum_summary(t, _TOD_LABELS[t], tod_map[t], min_sample_size=guard) for t in _TOD_ORDER
    ]
    tod_by_id = {item.stratum: item for item in tod_list}
    dusk_vs_morning_deltas = _metric_deltas_between(tod_by_id["dusk"], tod_by_id["morning"])

    return PressureSensitivityReport(
        generated_at=ts,
        source=source,
        total_records=len(all_rows),
        weather_matched_records=len(weather_rows),
        trend_tagged_records=len(trend_rows),
        min_sample_size=guard,
        falling_threshold_hpa=falling_threshold,
        rising_threshold_hpa=rising_threshold,
        headline_psi=headline_psi,
        pressure_level_psi=pressure_level_psi,
        metric_sensitivities=metric_sensitivities,
        pressure_buckets=pressure_buckets,
        bucket_deltas=bucket_deltas,
        seasonal_stratification=seasonal_list,
        winter_vs_summer_deltas=winter_vs_summer_deltas,
        time_of_day_stratification=tod_list,
        dusk_vs_morning_deltas=dusk_vs_morning_deltas,
    )


def _fmt(val: float | None, *, digits: int = 3, signed: bool = False) -> str:
    if val is None:
        return "—"
    fmt_spec = f"{'+' if signed else ''}.{digits}f"
    return format(val, fmt_spec)


def render_markdown_summary(report: PressureSensitivityReport) -> str:
    """Render a deterministic human-readable Markdown summary of a PressureSensitivityReport."""
    h = report.headline_psi
    pl = report.pressure_level_psi
    lines: list[str] = [
        "# BaroGroove Empirical Pressure Sensitivity Report",
        "",
        f"- **Generated (UTC)**: `{report.generated_at}`",
        f"- **Source**: `{report.source}`",
        f"- **Records**: `{report.total_records}` total · `{report.weather_matched_records}` weather-matched · `{report.trend_tagged_records}` trend-tagged",
        f"- **Sample Size Guard**: `n >= {report.min_sample_size}`",
        "",
        "## 1. Headline Pressure Sensitivity Index (PSI)",
        "",
        "| Metric Pair | n | Guard | Slope (per hPa) | Pearson r | PSI (|r|) | p-value | p < 0.05 |",
        "| :--- | ---: | :---: | ---: | ---: | ---: | ---: | :---: |",
        (
            f"| `pressure_trend_6h` vs `bpm` | {h.sample_size} | {'PASS' if h.sufficient_sample else 'GUARDED'} "
            f"| {_fmt(h.slope, digits=4, signed=True)} | {_fmt(h.pearson_r, digits=4, signed=True)} "
            f"| {_fmt(h.psi, digits=4)} | {_fmt(h.p_value, digits=6)} | {'yes' if h.significant_p05 else 'no'} |"
        ),
        (
            f"| `pressure_msl` vs `bpm` | {pl.sample_size} | {'PASS' if pl.sufficient_sample else 'GUARDED'} "
            f"| {_fmt(pl.slope, digits=4, signed=True)} | {_fmt(pl.pearson_r, digits=4, signed=True)} "
            f"| {_fmt(pl.psi, digits=4)} | {_fmt(pl.p_value, digits=6)} | {'yes' if pl.significant_p05 else 'no'} |"
        ),
    ]

    for key in ("valence", "energy", "spatiality"):
        ms = report.metric_sensitivities.get(key)
        if ms is not None:
            lines.append(
                f"| `pressure_trend_6h` vs `{key}` | {ms.sample_size} | {'PASS' if ms.sufficient_sample else 'GUARDED'} "
                f"| {_fmt(ms.slope, digits=5, signed=True)} | {_fmt(ms.pearson_r, digits=4, signed=True)} "
                f"| {_fmt(ms.psi, digits=4)} | {_fmt(ms.p_value, digits=6)} | {'yes' if ms.significant_p05 else 'no'} |"
            )

    lines.extend(
        [
            "",
            "## 2. Barometric Regime Buckets (`<-4`, Steady, `>+4 hPa/6h`)",
            "",
            "| Bucket | n | Mean Trend (hPa/6h) | Mean BPM | ΔBPM vs Steady | Mean Valence | ΔValence | Mean Energy | ΔEnergy | Mean Spatiality | ΔSpatiality |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for b in report.pressure_buckets:
        d = b.deltas_vs_steady
        lines.append(
            f"| {b.label} | {b.count} | {_fmt(b.mean_pressure_trend_6h, digits=2, signed=True)} "
            f"| {_fmt(b.mean_bpm, digits=2)} | {_fmt(d.bpm, digits=2, signed=True)} "
            f"| {_fmt(b.mean_valence, digits=3)} | {_fmt(d.valence, digits=3, signed=True)} "
            f"| {_fmt(b.mean_energy, digits=3)} | {_fmt(d.energy, digits=3, signed=True)} "
            f"| {_fmt(b.mean_spatiality, digits=3)} | {_fmt(d.spatiality, digits=3, signed=True)} |"
        )

    fmr = report.bucket_deltas.falling_minus_rising
    lines.extend(
        [
            "",
            (
                f"**Falling minus Rising deltas**: "
                f"BPM `{_fmt(fmr.bpm, digits=2, signed=True)}`, "
                f"Valence `{_fmt(fmr.valence, digits=3, signed=True)}`, "
                f"Energy `{_fmt(fmr.energy, digits=3, signed=True)}`, "
                f"Spatiality `{_fmt(fmr.spatiality, digits=3, signed=True)}`."
            ),
            "",
            "## 3. Seasonal Stratification (Winter vs Summer)",
            "",
            "| Season | n | Mean BPM | Mean Valence | Mean Energy | Mean Spatiality | Trend-vs-BPM PSI | p-value |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for s in report.seasonal_stratification:
        lines.append(
            f"| {s.label} | {s.count} | {_fmt(s.mean_bpm, digits=2)} "
            f"| {_fmt(s.mean_valence, digits=3)} | {_fmt(s.mean_energy, digits=3)} "
            f"| {_fmt(s.mean_spatiality, digits=3)} "
            f"| {_fmt(s.bpm_vs_trend_sensitivity.psi, digits=4)} "
            f"| {_fmt(s.bpm_vs_trend_sensitivity.p_value, digits=6)} |"
        )

    wvs = report.winter_vs_summer_deltas
    lines.extend(
        [
            "",
            (
                f"**Winter minus Summer deltas**: "
                f"BPM `{_fmt(wvs.bpm, digits=2, signed=True)}`, "
                f"Valence `{_fmt(wvs.valence, digits=3, signed=True)}`, "
                f"Energy `{_fmt(wvs.energy, digits=3, signed=True)}`, "
                f"Spatiality `{_fmt(wvs.spatiality, digits=3, signed=True)}`."
            ),
            "",
            "## 4. Time-of-Day Stratification (Dusk vs Morning)",
            "",
            "| Time of Day (UTC) | n | Mean BPM | Mean Valence | Mean Energy | Mean Spatiality | Trend-vs-BPM PSI | p-value |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for t in report.time_of_day_stratification:
        lines.append(
            f"| {t.label} | {t.count} | {_fmt(t.mean_bpm, digits=2)} "
            f"| {_fmt(t.mean_valence, digits=3)} | {_fmt(t.mean_energy, digits=3)} "
            f"| {_fmt(t.mean_spatiality, digits=3)} "
            f"| {_fmt(t.bpm_vs_trend_sensitivity.psi, digits=4)} "
            f"| {_fmt(t.bpm_vs_trend_sensitivity.p_value, digits=6)} |"
        )

    dvm = report.dusk_vs_morning_deltas
    lines.extend(
        [
            "",
            (
                f"**Dusk minus Morning deltas**: "
                f"BPM `{_fmt(dvm.bpm, digits=2, signed=True)}`, "
                f"Valence `{_fmt(dvm.valence, digits=3, signed=True)}`, "
                f"Energy `{_fmt(dvm.energy, digits=3, signed=True)}`, "
                f"Spatiality `{_fmt(dvm.spatiality, digits=3, signed=True)}`."
            ),
            "",
        ]
    )
    return "\n".join(lines)


__all__ = [
    "BucketDeltas",
    "DEFAULT_MIN_SAMPLE_SIZE",
    "FALLING_THRESHOLD_HPA",
    "MetricDeltas",
    "MetricSensitivity",
    "PressureBucketId",
    "PressureBucketStats",
    "PressureSensitivityReport",
    "RISING_THRESHOLD_HPA",
    "SeasonId",
    "StratumSummary",
    "TimeOfDayId",
    "build_pressure_sensitivity_report",
    "classify_pressure_bucket",
    "classify_season",
    "classify_time_of_day",
    "compute_metric_sensitivity",
    "render_markdown_summary",
    "two_tailed_t_pvalue",
]

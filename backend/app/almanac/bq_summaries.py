"""Opt-in BigQuery materialized summary query router.

Pure stdlib module with zero eager heavy-SDK imports. Controlled by the
``BG_BQ_USE_MATERIALIZED_VIEWS`` environment variable (default ``false``): when
disabled, every builder returns ``None`` so callers retain existing behavior.

When enabled, builders emit strictly parameterized BigQuery REST ``jobs.query``
request bodies targeting ``barogroove-project.barogroove_analytics`` summary
views/tables defined in ``deploy/bigquery/materialized_summaries.sql`` with:

- ``useLegacySql: False``
- ``useQueryCache: True``
- ``parameterMode: "NAMED"`` (zero string interpolation of user inputs)
- ``maximumBytesBilled <= 100_000_000`` (hard 100 MB ceiling)
"""

from __future__ import annotations

import os
import re
from datetime import date
from typing import Any, Literal

#: Environment variable gating materialized-view query routing (default: false).
ENV_USE_MATERIALIZED_VIEWS = "BG_BQ_USE_MATERIALIZED_VIEWS"

#: Hard maximum bytes billed allowed for materialized summary queries (100 MB).
MAX_SUMMARY_BYTES_BILLED: int = 100_000_000

#: Default artist leaderboard limit when querying ``mv_user_artist_totals``.
DEFAULT_ARTIST_LIMIT: int = 25
MAX_ARTIST_LIMIT: int = 500

MV_WEATHER_THEME_DAILY = "mv_user_weather_theme_daily"
MV_HOURLY_CIRCADIAN = "mv_user_hourly_circadian"
MV_ARTIST_TOTALS = "mv_user_artist_totals"
TABLE_PRESSURE_BPM_ROLLUPS = "user_pressure_bpm_rollups"

ALL_SUMMARY_TABLES: tuple[str, ...] = (
    MV_WEATHER_THEME_DAILY,
    MV_HOURLY_CIRCADIAN,
    MV_ARTIST_TOTALS,
    TABLE_PRESSURE_BPM_ROLLUPS,
)

SummaryQueryKind = Literal[
    "weather_theme_daily",
    "hourly_circadian",
    "artist_totals",
    "pressure_bpm_rollups",
]

_KIND_TO_TABLE: dict[SummaryQueryKind, str] = {
    "weather_theme_daily": MV_WEATHER_THEME_DAILY,
    "hourly_circadian": MV_HOURLY_CIRCADIAN,
    "artist_totals": MV_ARTIST_TOTALS,
    "pressure_bpm_rollups": TABLE_PRESSURE_BPM_ROLLUPS,
}

_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def is_materialized_views_enabled() -> bool:
    """Return ``True`` only when ``BG_BQ_USE_MATERIALIZED_VIEWS`` is explicitly enabled."""
    raw = (os.environ.get(ENV_USE_MATERIALIZED_VIEWS) or "").strip().lower()
    return raw in _TRUTHY_VALUES


def _validate_bq_identifier(value: str, *, field_name: str) -> str:
    cleaned = value.strip()
    if not _SAFE_IDENT_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid BigQuery {field_name}: {value!r}")
    return cleaned


def _validate_user_id(user_id: str) -> str:
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("user_id must be a non-empty string")
    return user_id.strip()


def _normalize_since_date(since_date: str | date | None) -> str | None:
    if since_date is None:
        return None
    if isinstance(since_date, date):
        return since_date.isoformat()
    cleaned = since_date.strip()
    if not cleaned:
        return None
    # Validate strict ISO-8601 calendar date (YYYY-MM-DD) before binding.
    parsed = date.fromisoformat(cleaned)
    return parsed.isoformat()


def _string_param(name: str, value: str) -> dict[str, Any]:
    return {
        "name": name,
        "parameterType": {"type": "STRING"},
        "parameterValue": {"value": value},
    }


def _date_param(name: str, iso_date: str) -> dict[str, Any]:
    return {
        "name": name,
        "parameterType": {"type": "DATE"},
        "parameterValue": {"value": iso_date},
    }


def _int64_param(name: str, value: int) -> dict[str, Any]:
    return {
        "name": name,
        "parameterType": {"type": "INT64"},
        "parameterValue": {"value": str(int(value))},
    }


def _resolve_coordinates(
    project_id: str | None = None,
    dataset_id: str | None = None,
) -> tuple[str, str]:
    raw_project = (
        project_id
        or os.environ.get("BG_GCP_PROJECT")
        or os.environ.get("GOOGLE_CLOUD_PROJECT")
        or "barogroove-project"
    )
    raw_dataset = dataset_id or os.environ.get("BAROGROOVE_BQ_DATASET") or "barogroove_analytics"
    return (
        _validate_bq_identifier(raw_project, field_name="project_id"),
        _validate_bq_identifier(raw_dataset, field_name="dataset_id"),
    )


def _clamp_max_bytes(max_bytes_billed: int | None) -> int:
    from .data_qna import get_bq_max_bytes_billed

    resolved = get_bq_max_bytes_billed(max_bytes_billed)
    return min(resolved, MAX_SUMMARY_BYTES_BILLED)


def build_summary_query(
    kind: SummaryQueryKind,
    *,
    user_id: str,
    weather_theme: str | None = None,
    since_date: str | date | None = None,
    limit: int | None = None,
    max_bytes_billed: int | None = None,
    project_id: str | None = None,
    dataset_id: str | None = None,
) -> dict[str, Any] | None:
    """Build a parameterized BigQuery REST query body targeting a summary artifact.

    Returns ``None`` when ``BG_BQ_USE_MATERIALIZED_VIEWS`` is disabled (default).
    All caller-provided filter values are bound exclusively via named BigQuery
    parameters (``@user_id``, optional ``@weather_theme``, ``@since_date``,
    ``@limit``) with zero string interpolation into SQL text.
    """
    if not is_materialized_views_enabled():
        return None

    table_name = _KIND_TO_TABLE[kind]
    safe_project, safe_dataset = _resolve_coordinates(project_id=project_id, dataset_id=dataset_id)
    fqn = f"{safe_project}.{safe_dataset}.{table_name}"
    bound_user_id = _validate_user_id(user_id)
    bound_since_date = _normalize_since_date(since_date)
    bound_theme = weather_theme.strip() if isinstance(weather_theme, str) and weather_theme.strip() else None

    params: list[dict[str, Any]] = [_string_param("user_id", bound_user_id)]
    where_clauses: list[str] = ["user_id = @user_id"]

    if kind == "weather_theme_daily":
        if bound_theme is not None:
            where_clauses.append("weather_theme = @weather_theme")
            params.append(_string_param("weather_theme", bound_theme))
        if bound_since_date is not None:
            where_clauses.append("play_date >= @since_date")
            params.append(_date_param("since_date", bound_since_date))
        where_sql = " AND ".join(where_clauses)
        sql = (
            "SELECT weather_theme,\n"
            "       SUM(play_count) AS scrobble_count,\n"
            "       SAFE_DIVIDE(SUM(sum_bpm), NULLIF(SUM(bpm_count), 0)) AS avg_bpm\n"
            f"FROM `{fqn}`\n"
            f"WHERE {where_sql}\n"
            "GROUP BY weather_theme\n"
            "ORDER BY scrobble_count DESC"
        )
    elif kind == "hourly_circadian":
        sql = (
            "SELECT hour_utc,\n"
            "       SUM(play_count) AS scrobble_count,\n"
            "       SAFE_DIVIDE(SUM(sum_bpm), NULLIF(SUM(bpm_count), 0)) AS avg_bpm\n"
            f"FROM `{fqn}`\n"
            "WHERE user_id = @user_id\n"
            "GROUP BY hour_utc\n"
            "ORDER BY hour_utc ASC"
        )
    elif kind == "artist_totals":
        raw_limit = DEFAULT_ARTIST_LIMIT if limit is None else int(limit)
        clamped_limit = max(1, min(raw_limit, MAX_ARTIST_LIMIT))
        params.append(_int64_param("limit", clamped_limit))
        sql = (
            "SELECT artist_norm,\n"
            "       MAX(artist) AS artist,\n"
            "       SUM(play_count) AS scrobble_count,\n"
            "       SAFE_DIVIDE(SUM(sum_bpm), NULLIF(SUM(bpm_count), 0)) AS avg_bpm\n"
            f"FROM `{fqn}`\n"
            "WHERE user_id = @user_id\n"
            "GROUP BY artist_norm\n"
            "ORDER BY scrobble_count DESC\n"
            "LIMIT @limit"
        )
    elif kind == "pressure_bpm_rollups":
        if bound_theme is not None:
            where_clauses.append("weather_theme = @weather_theme")
            params.append(_string_param("weather_theme", bound_theme))
        if bound_since_date is not None:
            where_clauses.append("month_start >= @since_date")
            params.append(_date_param("since_date", bound_since_date))
        where_sql = " AND ".join(where_clauses)
        sql = (
            "SELECT month_start,\n"
            "       pressure_bucket,\n"
            "       SUM(sample_size) AS sample_size,\n"
            "       SAFE_DIVIDE(SUM(sum_bpm), NULLIF(SUM(sample_size), 0)) AS mean_bpm,\n"
            "       AVG(mean_pressure_msl) AS mean_pressure_msl,\n"
            "       AVG(mean_pressure_trend_6h) AS mean_pressure_trend_6h,\n"
            "       AVG(pearson_r_bpm) AS pearson_r_bpm\n"
            f"FROM `{fqn}`\n"
            f"WHERE {where_sql}\n"
            "GROUP BY month_start, pressure_bucket\n"
            "ORDER BY month_start DESC, pressure_bucket ASC"
        )
    else:  # pragma: no cover - exhaustive Literal guard
        raise ValueError(f"Unsupported summary query kind: {kind!r}")

    from .data_qna import build_bq_query_config

    return build_bq_query_config(
        sql,
        query_parameters=params,
        use_query_cache=True,
        max_bytes_billed=_clamp_max_bytes(max_bytes_billed),
        labels={"surface": "almanac_mv", "summary_view": table_name},
    )


def infer_summary_kind(question: str) -> SummaryQueryKind | None:
    """Map a Data QnA question to a matching materialized summary kind, if any."""
    q_low = question.strip().lower()
    if not q_low:
        return None
    if any(token in q_low for token in ("pressure", "barometer", "barometric", "psi", "hpa")):
        return "pressure_bpm_rollups"
    if any(token in q_low for token in ("weather", "theme", "atmosphere", "solar")):
        return "weather_theme_daily"
    if any(token in q_low for token in ("hour", "circadian", "24", "time of day", "morning", "night")):
        return "hourly_circadian"
    if any(token in q_low for token in ("top artist", "artists", "most played artist", "rank")):
        return "artist_totals"
    return None


def build_data_qna_summary_query(
    question: str,
    *,
    user_id: str,
    weather_theme: str | None = None,
    since_date: str | date | None = None,
    limit: int | None = None,
    max_bytes_billed: int | None = None,
    project_id: str | None = None,
    dataset_id: str | None = None,
) -> dict[str, Any] | None:
    """Optionally route a natural-language Data QnA question to a summary view.

    Returns ``None`` when ``BG_BQ_USE_MATERIALIZED_VIEWS`` is disabled or when no
    summary view matches the question.
    """
    if not is_materialized_views_enabled():
        return None
    kind = infer_summary_kind(question)
    if kind is None:
        return None
    return build_summary_query(
        kind,
        user_id=user_id,
        weather_theme=weather_theme,
        since_date=since_date,
        limit=limit,
        max_bytes_billed=max_bytes_billed,
        project_id=project_id,
        dataset_id=dataset_id,
    )

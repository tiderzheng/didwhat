from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from didwhat.report_models import ReportError, local_now, normalize_request
from didwhat.usage_metrics import TOKEN_FIELDS
from didwhat.source_filter import provenance_filter, source_parts


def metrics(rows):
    values = {name: sum(r[name] or 0 for r in rows) if not rows or any(r[name] is not None for r in rows) else None
        for name in TOKEN_FIELDS}
    latency = [r["duration_ms"] for r in rows if r.get("duration_ms") is not None]
    cache_rows = [r for r in rows if r["input_tokens"] is not None and r["cache_read_tokens"] is not None]
    cache_input = sum(r["input_tokens"] for r in cache_rows)
    values.update(record_count=len(rows), failed_count=sum(bool(r["failed"]) for r in rows),
        session_count=len({r["uid"] for r in rows if r.get("uid")}),
        usage_covered_records=sum(r["total_tokens"] is not None for r in rows),
        avg_duration_ms=round(sum(latency) / len(latency)) if latency else None,
        cache_covered_records=len(cache_rows),
        cache_hit_rate=sum(r["cache_read_tokens"] for r in cache_rows) / cache_input if cache_input else None)
    return values


def grouped(rows, keys):
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row.get(key) for key in keys)].append(row)
    return sorted((dict(zip(keys, key), **metrics(items),
        sources=sorted({r["source"] for r in items}),
        actual_models=sorted({r["actual_model"] for r in items if r.get("actual_model")})) for key, items in groups.items()),
        key=lambda r: (-(r["total_tokens"] or 0), -r["record_count"], str(r.get(keys[-1]) or "")))


def source_clause(source):
    return provenance_filter(source)


def source_cte(source):
    clause, params = source_clause(source)
    sql = f"""WITH metered AS (
        SELECT u.source_id,p.session_uid,COUNT(*) AS records,
        SUM(u.total_tokens) AS token_all,
        SUM(CASE WHEN u.timestamp_ms IS NOT NULL THEN u.total_tokens ELSE 0 END) AS token_dated,
        SUM(u.timestamp_ms IS NOT NULL) AS dated_records
        FROM source_model_usage u JOIN session_provenance p ON p.source_id=u.source_id
        WHERE {clause} GROUP BY u.source_id
    ), ranked AS (
        SELECT *, ROW_NUMBER() OVER(PARTITION BY session_uid ORDER BY dated_records DESC,records DESC,source_id) AS rank FROM metered
    ), chosen AS (SELECT * FROM ranked WHERE rank=1) """
    return sql, params


def get_usage(service, *, date=None, date_from=None, date_to=None, preset=None, timezone="local",
              scope="sessions", source=None, model=None, project_id=None, all_time=False):
    if scope not in {"sessions", "reports"}:
        raise ReportError("invalid_usage_scope", "Choose sessions or reports.")
    validated_zone = local_now(timezone).tzinfo
    zone = None if timezone == "local" else validated_zone
    if all_time:
        if date or date_from or date_to or preset:
            raise ReportError("invalid_period", "Choose all_time or an explicit reporting period.")
        first = last = before = after = None
    else:
        period = {k: v for k, v in {"date": date, "date_from": date_from, "date_to": date_to, "preset": preset}.items() if v}
        if not period:
            period = {"preset": "7d"}
        period = normalize_request(dict(period, timezone=timezone))
        first, last = period["date_from"], period["date_to"]
        before = int(datetime.fromisoformat(first).replace(tzinfo=zone).timestamp() * 1000)
        after = int((datetime.fromisoformat(last) + timedelta(days=1)).replace(tzinfo=zone).timestamp() * 1000)
    project_id = service.store.canonical_project_id(project_id) if project_id else None
    conditions, args = [], []
    if before is not None:
        conditions.append("u.timestamp_ms >= ? AND u.timestamp_ms < ?")
        args.extend([before, after])
    if project_id and scope == "sessions":
        conditions.append("s.project_id=?")
        args.append(project_id)
    where = " AND ".join(conditions) or "1=1"
    undated_reports = []
    historical_job_attempts = 0
    with service.store.connection() as conn:
        if scope == "sessions":
            cte, base_args = source_cte(source)
            rows = [dict(row) for row in conn.execute(cte + f"""SELECT u.*,p.session_uid AS uid,
                p.source_tool || CASE WHEN p.instance_name='default' THEN '' ELSE ':'||p.instance_name END AS source,
                s.project_id,s.project_name FROM chosen c JOIN source_model_usage u ON u.source_id=c.source_id
                JOIN session_provenance p ON p.source_id=u.source_id JOIN sessions s ON s.uid=p.session_uid
                WHERE u.timestamp_ms IS NOT NULL AND {where}""", base_args + args)]
            # Old indexes retain whole-session counters. Keep the unlocated remainder
            # separate from calendar-day usage, including known undated usage records.
            clause, snapshot_args = source_clause(source)
            eligible_clause, eligible_args = provenance_filter(source, "eligible")
            snapshot_args.extend(eligible_args)
            snapshot_conditions = ["snapshot.rank=1"]
            if before is not None:
                snapshot_conditions.append("s.started_at_ms < ? AND s.ended_at_ms >= ?")
                snapshot_args.extend([after, before])
            if project_id:
                snapshot_conditions.append("s.project_id=?")
                snapshot_args.append(project_id)
            snapshots = [dict(row) for row in conn.execute(cte + f""", snapshot AS (
                SELECT p.session_uid,json_extract(p.payload_json,'$.model') AS model,
                COALESCE(json_extract(p.payload_json,'$.tokens_used'),0) AS tokens,
                ROW_NUMBER() OVER(PARTITION BY p.session_uid ORDER BY COALESCE(json_extract(p.payload_json,'$.tokens_used'),0) DESC,p.source_id) AS rank
                FROM session_provenance p WHERE {clause})
                SELECT s.uid,snapshot.model,snapshot.tokens,
                EXISTS(SELECT 1 FROM session_provenance eligible WHERE eligible.session_uid=s.uid
                    AND eligible.source_tool IN ('codex','claude','dsh','pi','opencode','zcode')
                    AND COALESCE(json_extract(eligible.payload_json,'$.usage_collected'),0)=0 AND {eligible_clause}) AS eligible,
                COALESCE(c.token_all,0) AS token_all,
                COALESCE(c.token_dated,0) AS token_dated,COALESCE(c.records,0) AS records
                FROM snapshot JOIN sessions s ON s.uid=snapshot.session_uid LEFT JOIN chosen c ON c.session_uid=s.uid
                WHERE {' AND '.join(snapshot_conditions)}""", base_args + snapshot_args)]
            model_options = sorted({row[0] or "未注明模型" for row in conn.execute("SELECT DISTINCT model FROM source_model_usage UNION SELECT DISTINCT model FROM sessions")})
            source_options = sorted({r[0] + (":" + r[1] if r[1] != "default" else "") for r in conn.execute("SELECT DISTINCT source_tool,instance_name FROM session_provenance")})
        else:
            rows = [dict(row, source="didwhat", uid=None) for row in conn.execute(f"SELECT u.* FROM report_model_usage u WHERE u.timestamp_ms IS NOT NULL AND {where}", args)]
            undated_reports = [dict(row, source="didwhat", uid=None) for row in conn.execute("SELECT * FROM report_model_usage WHERE timestamp_ms IS NULL")
                if not model or row["model"] == model]
            model_options = [row[0] for row in conn.execute("SELECT DISTINCT model FROM report_model_usage ORDER BY model")]
            source_options, snapshots = ["didwhat"], []
            if not project_id:
                legacy_where, legacy_args = "", []
                if model:
                    legacy_where = " AND (json_extract(settings_json,'$.writing_model')=? AND (kind='rewrite' OR json_extract(settings_json,'$.extraction_model')=?))"
                    legacy_args = [model, model]
                historical_job_attempts = conn.execute("""SELECT COALESCE(SUM(json_extract(progress_json,'$.calls')),0) FROM report_jobs
                    WHERE report_id IS NULL AND json_extract(progress_json,'$.runtime.capabilities.model_usage') IS NULL
                    AND json_extract(progress_json,'$.calls')>0""" + legacy_where, legacy_args).fetchone()[0]
            if source and source.strip().lower() != "didwhat":
                rows = []
                undated_reports = []
                historical_job_attempts = 0
        project_options = [dict(row) for row in conn.execute("SELECT project_id,display_name AS project_name FROM projects WHERE merged_into IS NULL ORDER BY display_name")]
        if scope == "reports":
            catalog = {row["project_id"]: dict(row) for row in conn.execute("SELECT * FROM projects")}
            for row in rows + undated_reports:
                identity = row["project_id"]
                while identity in catalog and catalog[identity]["merged_into"]:
                    identity = catalog[identity]["merged_into"]
                if identity in catalog:
                    row["project_id"], row["project_name"] = identity, catalog[identity]["display_name"]
            rows = [row for row in rows if not project_id or row["project_id"] == project_id]
            undated_reports = [row for row in undated_reports if not project_id or row["project_id"] == project_id]
    rows = [row for row in rows if not model or row["model"] == model]
    undated = defaultdict(lambda: {"session_count": 0, "total_tokens": 0})
    unmetered = 0
    pending = 0
    for snapshot in snapshots:
        if model and (snapshot["model"] or "未注明模型") != model:
            continue
        if snapshot["eligible"] and (not source or source_parts(source)[0] in {"codex", "claude", "dsh", "pi", "opencode", "zcode"}):
            pending += 1
        remainder = snapshot["token_all"] - snapshot["token_dated"] if snapshot["records"] else snapshot["tokens"]
        if remainder > 0:
            item = undated[snapshot["model"] or "未注明模型"]
            item["session_count"] += 1
            item["total_tokens"] += remainder
        elif not snapshot["records"] and not snapshot["tokens"]:
            unmetered += 1
    unallocated_models = sorted((dict(model=key, **item) for key, item in undated.items()), key=lambda r: -r["total_tokens"])
    dated = defaultdict(list)
    for row in rows:
        day = datetime.fromtimestamp(row["timestamp_ms"] / 1000, zone).date().isoformat()
        dated[day].append(row)
    dates = sorted(dated)
    first_series, last_series = first or (dates[0] if dates else None), last or (dates[-1] if dates else None)
    series = []
    granularity = "day"
    if first_series and last_series:
        start, end = datetime.fromisoformat(first_series).date(), datetime.fromisoformat(last_series).date()
        granularity = "month" if (end - start).days > 120 else "day"
        buckets = defaultdict(list)
        for day, items in dated.items():
            buckets[day[:7] if granularity == "month" else day].extend(items)
        current = start.replace(day=1) if granularity == "month" else start
        while current <= end:
            key = current.isoformat()[:7] if granularity == "month" else current.isoformat()
            complete = [row for row in buckets[key] if row["total_tokens"] is not None]
            token_parts = {name: sum(row[name] or 0 for row in complete) for name in
                ("input_tokens", "output_tokens", "other_tokens")}
            token_parts["cache_read_tokens"] = sum(row["cache_read_tokens"] or 0 for row in complete if row["input_tokens"] is not None)
            series.append(dict(date=key, token_parts=token_parts, **metrics(buckets[key])))
            current = (current.replace(day=28) + timedelta(days=4)).replace(day=1) if granularity == "month" else current + timedelta(days=1)
    return dict(scope=scope, date_from=first, date_to=last, timezone=timezone, granularity=granularity,
        summary=metrics(rows), series=series, models=grouped(rows, ("model",)),
        projects=grouped(rows, ("project_id", "project_name")), sources=grouped(rows, ("source",)),
        stages=grouped(rows, ("stage",)) if scope == "reports" else [],
        model_options=model_options, source_options=source_options, project_options=project_options,
        legacy_report_records=sum(row.get("origin") == "legacy_report" for row in rows),
        unallocated_report_usage=metrics(undated_reports),
        historical_job_attempts=historical_job_attempts,
        unallocated=dict(total_tokens=sum(r["total_tokens"] for r in unallocated_models),
            session_count=sum(r["session_count"] for r in unallocated_models), unmetered_sessions=unmetered, backfill_session_count=pending, models=unallocated_models))

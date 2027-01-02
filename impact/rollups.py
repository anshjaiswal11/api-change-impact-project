"""Closed-hour summaries. All ranges are half open and all keys are scoped."""
from datetime import datetime, timedelta, timezone

from .business_store import BusinessLimit
from .models import RuntimeDiagnostics, utc_timestamp
from .runtime_store import Sample

# Upper-bound percentiles, never an average of percentiles. Keep the original
# histogram boundaries exact. Merge identical bands across disjoint windows.
def _ceil(expr):
    return f"(CAST({expr} AS BIGINT) + CASE WHEN {expr}>CAST({expr} AS BIGINT) THEN 1 ELSE 0 END)"


BAND = f"""CASE WHEN duration_ms <= 1000 THEN {_ceil('duration_ms')}
               WHEN duration_ms <= 2500 THEN 1000+{_ceil('(duration_ms-1000)/10.0')}
               ELSE 1150+{_ceil('(duration_ms-2500)/100.0')} END"""
KEYS = "method,path_template,api_version,consumer_id,status_code,error,sample_rate"
TOTALS = "COUNT(*),MIN(duration_ms),MAX(duration_ms),SUM(duration_ms),MIN(observed_at),MAX(observed_at)"


def rebuild(store, service, env, now=None):
    """Bound one pass to one day. Serialize with ingestion, including late arrivals."""
    end = (now or datetime.now(timezone.utc)).replace(minute=0,second=0,microsecond=0)
    with store._connection() as conn:
        store._lock_service_write(conn, service)
        scope = (service, env)
        row = store._execute(conn, "SELECT through_at FROM runtime_watermarks WHERE service_id=? AND environment=?", scope).fetchone()
        if row:
            start = datetime.fromisoformat(row[0])
        else:
            earliest = store._execute(conn, "SELECT MIN(observed_at) FROM runtime_events WHERE service_id=? AND environment=?", scope).fetchone()[0]
            if not earliest:
                return None
            start = datetime.fromisoformat(earliest).replace(minute=0,second=0,microsecond=0)
        if start >= end:
            return utc_timestamp(start)
        stop = min(end, start+timedelta(days=1))
        args = (*scope, utc_timestamp(start), utc_timestamp(stop))
        store._execute(conn, """DELETE FROM runtime_rollups WHERE service_id=? AND environment=?
                              AND bucket>=? AND bucket<?""", args)
        for grain, length, suffix in [(60, 16, ":00.000000+00:00"),(3600,13,":00:00.000000+00:00")]:
            bucket = f"substr(observed_at,1,{length}) || '{suffix}'"
            store._execute(conn, f"""INSERT INTO runtime_rollups
                SELECT service_id,environment,{grain},{bucket},{KEYS},{BAND},{TOTALS}
                FROM runtime_events WHERE service_id=? AND environment=? AND observed_at>=? AND observed_at<?
                GROUP BY service_id,environment,{bucket},{KEYS},{BAND}""", args)
        store._execute(conn, """INSERT INTO runtime_watermarks VALUES (?,?,?)
            ON CONFLICT(service_id,environment) DO UPDATE SET through_at=excluded.through_at""",
            (*scope,utc_timestamp(stop)))
        return utc_timestamp(stop)


def _intervals(start, stop, through):
    """Use raw edges, minutes, then hours. Never overlap adjacent buckets."""
    while start < stop:
        grain, end = 0, stop
        if start < through:
            minute = start.replace(second=0,microsecond=0)
            hour = minute.replace(minute=0)
            limit = min(through,stop)
            if start == hour and hour+timedelta(hours=1)<=limit:
                grain, end = 3600, limit.replace(minute=0,second=0,microsecond=0)
            elif start == minute and minute+timedelta(minutes=1)<=limit:
                grain, end = 60, min(hour+timedelta(hours=1),limit.replace(second=0,microsecond=0))
            else:
                end = min(minute+timedelta(minutes=1),limit)
        yield grain,utc_timestamp(start),utc_timestamp(end)
        start = end


def compressed(session, start, end, slots=20, *, issues=False):
    """Summarize in SQL before crossing the raw sample guard."""
    store, conn = session.store, session.conn
    scope = session.scope[1:]
    lower = session.since(start)
    if not store._execute(conn, """SELECT 1 FROM runtime_events WHERE service_id=? AND environment=?
            AND observed_at>=? AND observed_at<? LIMIT 1 OFFSET 100000""", (*scope,lower,utc_timestamp(end))).fetchone():
        return None, None
    mark = store._execute(conn, "SELECT through_at FROM runtime_watermarks WHERE service_id=? AND environment=?", scope).fetchone()
    through = datetime.fromisoformat(mark[0]) if mark and not issues else start
    diagnostics_bytes = 0
    cutoff = datetime.fromisoformat(lower)
    owners = dict(session.execute("""SELECT consumer_id,customer_id FROM business_consumer_mappings
        WHERE tenant_id=? AND service_id=? AND environment=? LIMIT 10001"""))
    if len(owners)>10000:
        raise BusinessLimit("Narrow the customer scope.")
    step = (end-start)/slots
    result = []
    for index in range(slots):
        left, right = max(cutoff,start+index*step), start+(index+1)*step
        for grain, lo, hi in _intervals(left,right,through):
            if issues:
                sql = f"""SELECT {KEYS},{TOTALS},diagnostics_json FROM runtime_events
                    WHERE service_id=? AND environment=? AND observed_at>=? AND observed_at<?
                    GROUP BY {KEYS},diagnostics_json"""
            elif grain:
                sql = f"""SELECT {KEYS},SUM(n),MIN(fastest),MAX(slowest),SUM(total_ms),MIN(first_at),MAX(last_at)
                    FROM runtime_rollups WHERE service_id=? AND environment=? AND grain={grain}
                    AND bucket>=? AND bucket<? GROUP BY {KEYS},latency_band"""
            else:
                sql = f"""SELECT {KEYS},{TOTALS} FROM runtime_events
                    WHERE service_id=? AND environment=? AND observed_at>=? AND observed_at<?
                    GROUP BY {KEYS},{BAND}"""
            for row in store.evidence._stream(conn,sql,(*scope,lo,hi)):
                method,path,version,consumer,status,error,rate,n,fast,slow,total,first,last = row[:13]
                detail = None
                if issues and row[-1]:
                    diagnostics_bytes += len(row[-1])
                    if diagnostics_bytes > 32 * 1024 * 1024:
                        raise BusinessLimit("Narrow diagnostics to 32 MiB or less.")
                    detail = RuntimeDiagnostics.model_validate_json(row[-1])
                if len(result)>=100000:
                    raise BusinessLimit("Narrow the window or filter the route. Too many summary groups.")
                result.append(Sample(datetime.fromisoformat(last),method,path,version,consumer,owners.get(consumer),
                                     status,slow,error,rate,detail,int(n),datetime.fromisoformat(first),fast,total))
    return result, {"through":mark[0] if mark else None, "latency":"upper bound per merged band",
                    "summary_groups":len(result)}

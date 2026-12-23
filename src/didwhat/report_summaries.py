"""Structured period summaries reuse exact covered sets, never historical Markdown."""
from __future__ import annotations

from datetime import date, timedelta

from didwhat.report_fact_policy import POLICY_REVISION, state_history


def weekly_buckets(days):
    buckets = {}
    for day, value in sorted(days.items()):
        d = date.fromisoformat(day)
        monday = (d - timedelta(days=d.weekday())).isoformat()
        buckets.setdefault(monday, {})[day] = value
    return list(buckets.values())


class SummaryCache:
    def __init__(self, pipeline):
        self.p = pipeline

    def identity(self, project, days, snapshots):
        from didwhat.report_v2 import fact_unit_key, material_key
        p, pid = self.p, project["project_id"]
        units = [fact_unit_key(p.plan["units"][pid, day, session["uid"]], session, pid, day, p.request, p.extraction_spec)
            for day, value in days.items() for session in value["sessions"]]
        selected = [s for s in snapshots if s["date_from"] in days]
        scope = {"project_id": pid, "timezone": p.request["timezone"], "source": p.request.get("source"), "search": p.request.get("search"),
            "days": [[day, value["manifest"]] for day, value in sorted(days.items())],
            "snapshots": [[s["snapshot_id"], s["revision"]] for s in selected], "units": sorted(units), "rules": POLICY_REVISION}
        return material_key("period", [scope, p.extraction_spec]), scope, units

    def load(self, key, project, days):
        p, pid = self.p, project["project_id"]
        payload = p.repo.material(key)
        if payload is None:
            return None
        machine = {f["fact_id"]: f for f in p.repo.material_facts(payload["fact_materials"])}
        machine.update({f["fact_id"]: f for f in payload["external_facts"]})
        if set(payload["fact_ids"]) - set(machine):
            raise RuntimeError("A retained period summary lost a protected fact dependency")
        with p._lock:
            p.stats["period_summary_hits"] += 1
            p.stats["cache_hits"] += payload["packet_count"]
            p.stats["snapshot_hits"] += len(payload["snapshot_inputs"])
            p.snapshot_inputs.extend(payload["snapshot_inputs"])
            p.day_manifests.update({pid + ":" + day: value["manifest"] for day, value in days.items()})
            p.state["session_current"] += sum(len(v["sessions"]) for v in days.values())
        p.local.dependencies.append(key)
        p.local.decisions.extend(payload.get("decisions", []))
        p.repo.finish_step(key, "summary", key, pid, key, reused=True)
        p.update()
        return [machine[i] for i in payload["fact_ids"]]

    def save(self, key, scope, units, project, days, facts, snapshots):
        p, pid = self.p, project["project_id"]
        units = list(dict.fromkeys(units + [key for decision in p.local.decisions if decision["date"] in days
            for key in decision.get("material_keys", [])]))
        materials = [(unit, p.repo.material(unit)) for unit in units]
        available = [unit for unit, value in materials if value is not None]
        snapshot_ids = {s["snapshot_id"] for s in snapshots if s["date_from"] in days}
        with p._lock:
            inputs = [s for s in p.snapshot_inputs if s[0] in snapshot_ids]
        payload = {"fact_materials": available, "fact_ids": [f["fact_id"] for f in facts],
            "external_facts": [f for f in facts if not f["fact_id"].startswith("f:")], "snapshot_inputs": inputs,
            "packet_count": sum(value["packet_count"] for _, value in materials if value is not None),
            "state_history": state_history(facts), "coverage": sorted(days),
            "decisions": [d for d in p.local.decisions if d["date"] in days]}
        with p.service.store.batch():
            p.repo.save_material(key, "period", pid, dict(p.request, date_from=min(days), date_to=max(days)), scope,
                {"rules": POLICY_REVISION, "extraction": p.extraction_spec}, payload,
                available + [f"snapshot:{sid}:{rev}" for sid, rev in inputs])
            p.repo.finish_step(key, "summary", key, pid, key)
        p.local.dependencies.append(key)

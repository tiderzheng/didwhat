"""Runtime limits use durable reference trees, never concatenate or resend good halves."""
import json
import re

import httpx
import pytest

from didwhat.models import NormalizedMessage
from didwhat.report_models import ReportError
from didwhat.service import DidWhatService
from report_fixtures import ms, put
from report_v2_fixtures import configured
from report_acceptance_evidence import record_mock_evidence
from test_report_v2_review import ReviewSupplier


TS = ms("2026-12-04T10:00:00Z")
WEEK = dict(date_from="2026-12-01", date_to="2026-12-07", timezone="UTC")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "offline-runtime-only")
    monkeypatch.setattr("didwhat.generation._backoff_seconds", lambda *args: 0)


def response(request, output, reason="stop"):
    return httpx.Response(200, json={"id": "offline", "model": json.loads(request.read())["model"],
        "choices": [{"finish_reason": reason, "message": {"content": json.dumps(output)}}]})


def fourteen(service, rollback=True):
    put(service, "runtime", [NormalizedMessage(i + 1, "assistant", f"OPS-{10+i%7} check {i} " +
        ("ROLLBACK blocked" if rollback and i == 7 else "passed"), TS + i) for i in range(14)])


class RuntimeSupplier(ReviewSupplier):
    def __init__(self, limit="context", invalid=None):
        super().__init__(split_states=True)
        self.limit, self.invalid = limit, invalid
        self.writes, self.urls, self.outputs = [], [], []

    def handle(self, request):
        data = json.loads(json.loads(request.read())["messages"][-1]["content"])
        if "facts" not in data:
            return super().handle(request)
        self.calls.append(data)
        self.urls.append(str(request.url))
        self.writes.append(data)
        if len(self.writes) == 1:
            if self.limit == "context":
                return httpx.Response(400, json={"error": {"message": "maximum context length exceeded"}})
            return httpx.Response(200, json={"id": "offline", "model": "write", "choices": [{
                "finish_reason": "length", "message": {"content": '{"priority":80,"items":['}}]})
        if all(i.startswith("F") for row in data["facts"] for i in row["fact_ids"]):
            output = {"priority": 80, "items": [{"text": f["work"], "status": f["status"],
                "fact_ids": f["fact_ids"]} for f in data["facts"]]}
        else:
            groups = {}
            for row in data["facts"]:
                groups.setdefault((re.search(r"OPS-\d+", row["work"])[0], row["status"]), []).extend(row["fact_ids"])
            output = {"priority": 80, "items": [{"text": ticket + " " + status, "status": status,
                "fact_ids": list(dict.fromkeys(ids))} for (ticket, status), ids in groups.items()]}
            if self.invalid == "reference":
                output["items"][0]["fact_ids"].append("Gforeign")
            elif self.invalid == "completion":
                next(i for i in output["items"] if i["status"] == "blocked")["status"] = "completed"
        self.outputs.append(output)
        return response(request, output)


@pytest.mark.parametrize("limit", ["context", "output"])
def test_runtime_limits_restart_with_one_root_call_and_full_citations(tmp_path, limit):
    s, m = configured(tmp_path, supplier=RuntimeSupplier(limit))
    try:
        fourteen(s)
        s.preprocess_report(**WEEK, wait=True)
        s.configure_reports(dict(s.reports.settings(), max_calls=3))
        with pytest.raises(ReportError) as failure:
            s.generate_report(**WEEK, wait=True)
        assert failure.value.code == "call_budget"
        assert [len(c["facts"]) for c in m.writes] == [14, 7, 7]
        assert len(m.outputs) == 2 and not s.list_reports()["reports"]
        with s.store.connection() as conn:
            assert conn.execute("SELECT count(*) FROM report_materials WHERE kind='split_plan'").fetchone()[0] == 1
            assert conn.execute("SELECT count(*) FROM report_materials WHERE kind='summary'").fetchone()[0] == 2
        s.reports.stop()
        s = DidWhatService(s.config)
        s.reports.provider_factory = m.provider
        s.configure_reports(dict(s.reports.settings(), max_calls=1))
        before = len(m.calls)
        doc = s.retry_report_job(failure.value.job_id, wait=True)
        assert len(m.calls) - before == 1 and len(m.calls[-1]["facts"]) == 14
        assert all(i.startswith("G") for row in m.calls[-1]["facts"] for i in row["fact_ids"])
        items = doc["projects"][0]["items"]
        assert len(items) == 7 and len({i for item in items for i in item["fact_ids"]}) == 14
        assert {r["seq"] for item in items for r in item["references"]} == set(range(1, 15))
        assert next(i for i in items if "OPS-10" in i["text"])["status"] == "blocked"
        assert len(s.list_reports()["reports"]) == 1
        before = len(m.calls)
        hot = s.generate_report(**WEEK, wait=True)
        assert len(m.calls) == before and hot["content_md"] == doc["content_md"]
        print("RUNTIME_RECOVERY", {"limit": limit, "initial_writes": [14, 7, 7], "new_extract": 0,
            "new_write": 1, "citations": 14, "items": 7, "blocked_ticket": "OPS-10"})
    finally:
        s.reports.stop()


@pytest.mark.parametrize("invalid,code", [("reference", "invalid_fact_reference"),
    ("completion", "unsupported_report_completion")])
def test_runtime_parent_keeps_reference_and_current_status_validation(tmp_path, invalid, code):
    s, m = configured(tmp_path, supplier=RuntimeSupplier(invalid=invalid))
    try:
        fourteen(s)
        s.preprocess_report(**WEEK, wait=True)
        with pytest.raises(ReportError) as failure:
            s.generate_report(**WEEK, wait=True)
        assert failure.value.code == code and not s.list_reports()["reports"]
        assert [len(c["facts"]) for c in m.writes[:3]] == [14, 7, 7]
        before = len(m.calls)
        m.invalid = None
        doc = s.retry_report_job(failure.value.job_id, wait=True)
        assert len(m.calls) - before == 1
        assert len({r["seq"] for i in doc["projects"][0]["items"] for r in i["references"]}) == 14
    finally:
        s.reports.stop()


def test_legacy_halves_plan_reuses_successful_children(tmp_path):
    s, m = configured(tmp_path, supplier=RuntimeSupplier())
    try:
        fourteen(s)
        s.preprocess_report(**WEEK, wait=True)
        s.configure_reports(dict(s.reports.settings(), max_calls=3))
        with pytest.raises(ReportError) as failure:
            s.generate_report(**WEEK, wait=True)
        with s.store.batch() as conn:
            conn.execute("UPDATE report_materials SET payload_json=json_remove(payload_json,'$.strategy') WHERE kind='split_plan'")
        s.configure_reports(dict(s.reports.settings(), max_calls=1))
        before = len(m.calls)
        doc = s.retry_report_job(failure.value.job_id, wait=True)
        assert len(m.calls) - before == 1 and len(doc["projects"][0]["items"]) == 7
    finally:
        s.reports.stop()


class MultiLevelSupplier(RuntimeSupplier):
    """Large legal children, including repeated citations, require a second tree level."""
    def __init__(self, text_size=850):
        super().__init__()
        self.first_merge = True
        self.text_size = text_size

    def handle(self, request):
        data = json.loads(json.loads(request.read())["messages"][-1]["content"])
        if "facts" not in data or not self.writes:
            return super().handle(request)
        self.calls.append(data)
        self.writes.append(data)
        self.urls.append(str(request.url))
        if all(i.startswith("F") for row in data["facts"] for i in row["fact_ids"]):
            output = {"priority": 80, "items": [{"text": f["work"] + " " + "x" * self.text_size,
                "status": f["status"], "fact_ids": f["fact_ids"]} for f in data["facts"]]}
        elif self.first_merge:
            self.first_merge = False
            items = [{"text": "checks passed", "status": "completed", "fact_ids": f["fact_ids"]} for f in data["facts"]]
            output = {"priority": 80, "items": items + [dict(items[0], text="Additional verification detail")]}
        else:
            output = {"priority": 80, "items": [{"text": "All checks passed", "status": "completed",
                "fact_ids": list(dict.fromkeys(i for f in data["facts"] for i in f["fact_ids"]))}]}
        self.outputs.append(output)
        return response(request, output)


def test_multilevel_runtime_aliases_do_not_replace_unprocessed_child_lineage(tmp_path):
    s, m = configured(tmp_path, supplier=MultiLevelSupplier())
    try:
        fourteen(s, rollback=False)
        s.preprocess_report(**WEEK, wait=True)
        s.configure_reports(dict(s.reports.settings(), input_chars=7000))
        doc = s.generate_report(**WEEK, wait=True)
        assert len(m.writes) > 4 and [len(c["facts"]) for c in m.writes[:3]] == [14, 7, 7]
        assert len({r["seq"] for i in doc["projects"][0]["items"] for r in i["references"]}) == 14
        assert all(len(json.dumps(c, ensure_ascii=False, separators=(",", ":"))) < 7000 for c in m.writes)
        print("MULTILEVEL_RUNTIME", {"packet_sizes": [len(c["facts"]) for c in m.writes], "citations": 14})
    finally:
        s.reports.stop()


def test_long_valid_children_are_assembled_losslessly_without_an_unnecessary_parent_send(tmp_path):
    s, m = configured(tmp_path, supplier=MultiLevelSupplier(text_size=1800))
    try:
        put(s, "runtime", [NormalizedMessage(i + 1, "assistant", f"OPS-{10+i} passed", TS + i) for i in range(2)])
        s.preprocess_report(**WEEK, wait=True)
        s.configure_reports(dict(s.reports.settings(), input_chars=4000))
        doc = s.generate_report(**WEEK, wait=True)
        assert [len(c["facts"]) for c in m.writes] == [2, 1, 1]
        assert len(doc["projects"][0]["items"]) == 2
        assert all(len(i["text"]) > 1800 for i in doc["projects"][0]["items"])
        with s.store.connection() as conn:
            outputs = [json.loads(r[0])["output"] for r in conn.execute("SELECT payload_json FROM report_materials WHERE kind='summary'")]
        assert len(outputs) == 3 and all(len(o["items"][0]["text"]) > 1800 for o in outputs)
        before = len(m.calls)
        s.generate_report(**WEEK, wait=True)
        assert len(m.calls) == before
    finally:
        s.reports.stop()


def test_nested_runtime_limit_keeps_each_successful_subtree_and_all_original_refs(tmp_path):
    class NestedSupplier(RuntimeSupplier):
        limited_child = False

        def handle(self, request):
            data = json.loads(json.loads(request.read())["messages"][-1]["content"])
            if self.writes and not self.limited_child and len(data.get("facts", [])) == 7:
                self.limited_child = True
                self.calls.append(data)
                self.writes.append(data)
                self.urls.append(str(request.url))
                return httpx.Response(400, json={"error": {"message": "maximum context length exceeded"}})
            return super().handle(request)

    s, m = configured(tmp_path, supplier=NestedSupplier())
    try:
        fourteen(s)
        s.preprocess_report(**WEEK, wait=True)
        doc = s.generate_report(**WEEK, wait=True)
        assert [len(c["facts"]) for c in m.writes] == [14, 7, 3, 4, 7, 14]
        assert len({r["seq"] for i in doc["projects"][0]["items"] for r in i["references"]}) == 14
        assert len(doc["projects"][0]["items"]) == 7
    finally:
        s.reports.stop()


def test_oversized_reference_node_reports_a_gap_and_retains_successful_children(tmp_path):
    class ExpandedChildren(RuntimeSupplier):
        def handle(self, request):
            data = json.loads(json.loads(request.read())["messages"][-1]["content"])
            if "facts" not in data or not self.writes:
                return super().handle(request)
            self.calls.append(data)
            self.writes.append(data)
            self.urls.append(str(request.url))
            output = {"priority": 80, "items": [{"text": "Verified detail " + "x"*1800, "status": "completed",
                "fact_ids": list(dict.fromkeys(i for f in data["facts"] for i in f["fact_ids"]))} for _ in range(8)]}
            self.outputs.append(output)
            return response(request, output)

    s, m = configured(tmp_path, supplier=ExpandedChildren())
    try:
        put(s, "runtime", [NormalizedMessage(i+1, "assistant", f"OPS-{10+i} passed", TS+i) for i in range(2)])
        s.preprocess_report(**WEEK, wait=True)
        s.configure_reports(dict(s.reports.settings(), input_chars=4000))
        with pytest.raises(ReportError) as failure:
            s.generate_report(**WEEK, wait=True)
        assert failure.value.code == "input_budget" and "成功子包已保留" in str(failure.value)
        assert [len(c["facts"]) for c in m.writes] == [2, 1, 1] and not s.list_reports()["reports"]
        with s.store.connection() as conn:
            outputs = [json.loads(r[0])["output"] for r in conn.execute("SELECT payload_json FROM report_materials WHERE kind='summary'")]
        assert len(outputs) == 2 and all(len(o["items"]) == 8 and len(o["items"][0]["text"]) > 1800 for o in outputs)
        before = len(m.calls)
        with pytest.raises(ReportError) as again:
            s.retry_report_job(failure.value.job_id, wait=True)
        assert again.value.code == "input_budget" and len(m.calls) == before
    finally:
        s.reports.stop()

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from didwhat.config import DidWhatConfig
from didwhat.models import FrictionSignals, NormalizedMessage, NormalizedSession, SourceDescriptor
from didwhat.service import DidWhatService, resolve_date_range


def ms(value: str) -> int:
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)


def service(tmp_path: Path) -> DidWhatService:
    return DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))


def put(svc, native, messages, turns=2, tool="codex"):
    dated = [m.timestamp_ms for m in messages if m.timestamp_ms]
    value = NormalizedSession(tool, "default", native, min(dated), max(dated),
        title=native, turn_count=turns, messages=messages,
        friction=FrictionSignals(tool_error_count=50, retry_count=2))
    return svc.store.upsert_session(value, "project", "Project", None)[0]


def test_period_evidence_is_included_and_date_scoped_without_redefining_review(tmp_path):
    svc = service(tmp_path)
    day1, day2 = ms("2026-12-08T10:00:00Z"), ms("2026-12-09T10:00:00Z")
    uid = put(svc, "cross-day", [
        NormalizedMessage(1, "user", "Day one request", day1),
        NormalizedMessage(2, "assistant", "Day one delivery", day1 + 1),
        NormalizedMessage(3, "user", "Day two request", day2),
        NormalizedMessage(4, "tool", "Timed failure", day2 + 1, is_error=True, meta={"event": "tool_result"}),
        NormalizedMessage(5, "assistant", "Day two delivery", day2 + 2),
        NormalizedMessage(6, "assistant", "Context with no reliable date"),
    ])
    excluded = put(svc, "excluded", [NormalizedMessage(1, "user", "EXCLUDED", day1)], turns=50)
    svc.set_session_included(excluded, False)
    review = svc.query_sessions(single_date="2026-12-08", included_only=True)
    assert review["counter_scope"] == "session"
    assert review["sessions"][0]["turn_count"] == 2
    assert len(svc.get_session_detail(uid)["messages"]) == 6

    report = svc.get_report_evidence(single_date="2026-12-08", timezone="UTC")
    group = report["projects"][0]
    assert report["included_only"] and report["counter_scope"] == "period"
    assert (group["session_count"], group["turn_count"], group["friction_events"]) == (1, 1, 0)
    assert group["dated_message_count"] == 2 and group["undated_message_count"] == 1
    assert {m["content"] for m in group["evidence"]} == {
        "Day one request", "Day one delivery", "Context with no reliable date"}
    assert group["evidence"][-1]["scope"] == "undated_context"
    assert not report["input_complete"]
    assert all(m["evidence_id"] and m["source_id"] for m in group["evidence"])
    second = svc.get_report_evidence(single_date="2026-12-09", timezone="UTC")
    assert second["projects"][0]["friction_events"] == 1
    previous_revision = report["input_revision"]
    svc.set_session_included(uid, False)
    after = svc.get_report_evidence(single_date="2026-12-08", timezone="UTC")
    assert after["projects"] == [] and after["input_revision"] != previous_revision


def test_timezone_boundary_selects_actual_message_dates(tmp_path):
    svc = service(tmp_path)
    put(svc, "boundary", [NormalizedMessage(1, "assistant", "Shanghai next day", ms("2026-12-08T18:00:00Z"))])
    assert svc.get_report_evidence(single_date="2026-12-08", timezone="UTC")["total_message_count"] == 1
    assert svc.get_report_evidence(single_date="2026-12-08", timezone="Asia/Shanghai")["total_message_count"] == 0
    chosen = svc.get_report_evidence(single_date="2026-12-09", timezone="Asia/Shanghai")
    assert chosen["period_start"] == "2026-12-09T00:00:00+08:00"
    with pytest.raises(ValueError, match="timezone"):
        svc.get_report_evidence(single_date="2026-12-09", timezone="Not/A_Timezone")


def test_no_hidden_storage_or_fts_tail_cap(tmp_path):
    svc = service(tmp_path)
    timestamp = ms("2026-12-09T03:00:00Z")
    messages = [NormalizedMessage(i, "assistant", f"Evidence {i}", timestamp + i) for i in range(1, 502)]
    messages[-1].content = "TAILONLYEVIDENCE delivery verified"
    uid = put(svc, "long-history", messages)
    assert svc.query_sessions(search="TAILONLYEVIDENCE")["total"] == 1
    first = svc.get_session_detail(uid, max_messages=400, max_chars=200000)
    assert first["message_count"] == first["stored_message_count"] == 501
    assert first["messages_truncated"] and first["next_offset"] == 400
    last = svc.get_session_detail(uid, offset=400, max_messages=400, max_chars=200000)
    assert len(last["messages"]) == 101 and not last["has_more"]
    assert last["messages"][-1]["content"].startswith("TAILONLYEVIDENCE")
    evidence = svc.get_report_evidence(single_date="2026-12-09", timezone="UTC", max_chars=200000)
    assert evidence["total_message_count"] == 501 and evidence["has_more"]
    tail = svc.get_report_evidence(single_date="2026-12-09", timezone="UTC", offset=evidence["next_offset"], max_chars=200000)
    assert sum(len(g["evidence"]) for g in tail["projects"]) == 101 and not tail["has_more"]


@pytest.mark.parametrize("kind", ["detail", "report"])
@pytest.mark.parametrize("control", ["", "\x00TAIL"])
def test_first_long_message_character_pagination_reaches_the_whole_unicode_body(tmp_path, kind, control):
    svc = service(tmp_path)
    text = ("Delivery 🐋 完成" + control + "\n") * 250
    uid = put(svc, "large-message", [NormalizedMessage(1, "assistant", text, ms("2026-12-09T03:00:00Z"))])
    if control:
        assert svc.query_sessions(search="TAIL")["total"] == 1
    offset, char_offset, pieces = 0, 0, []
    for _ in range(20):
        if kind == "detail":
            page = svc.get_session_detail(uid, offset=offset, char_offset=char_offset, max_chars=500)
            messages = page["messages"]
        else:
            page = svc.get_report_evidence(single_date="2026-12-09", timezone="UTC", offset=offset,
                char_offset=char_offset, max_chars=500)
            messages = page["projects"][0]["evidence"]
        assert page["content_chars_used"] <= 500
        assert messages[0]["content_offset"] == len("".join(pieces))
        pieces.append(messages[0]["content"])
        if not page["has_more"]:
            break
        assert page["next_char_offset"] > char_offset
        offset, char_offset = page["next_offset"], page["next_char_offset"]
    else:
        pytest.fail("Pagination failed to progress")
    assert "".join(pieces) == text
    with pytest.raises(ValueError, match="char_offset"):
        svc.get_session_detail(uid, char_offset=len(text) + 1, max_chars=500)


def test_calendar_nul_and_uid_prefix_boundaries(tmp_path):
    svc = service(tmp_path)
    for date in ("2026-02-31", "2026-13-01", "2026-00-01"):
        with pytest.raises(ValueError):
            resolve_date_range(single_date=date)
    with pytest.raises(ValueError, match="explicit date"):
        svc.get_report_evidence()
    with pytest.raises(ValueError, match="NUL"):
        svc.query_sessions(search="bad\x00query")
    for prefix in ("%", "_", "abc%", "not-hex"):
        with pytest.raises(ValueError, match="hexadecimal"):
            svc.get_session_detail(prefix)
    timestamp = ms("2026-12-09T03:00:00Z")
    uids = [put(svc, f"prefix-{n}", [NormalizedMessage(1, "assistant", "Done", timestamp)]) for n in range(20)]
    prefix = next(uid[0] for uid in uids if sum(other.startswith(uid[0]) for other in uids) > 1)
    with pytest.raises(ValueError, match="Ambiguous"):
        svc.get_session_detail(prefix)


def test_failed_unindexed_source_is_not_reported_as_complete_input(tmp_path):
    svc = service(tmp_path)
    put(svc, "pi-work", [NormalizedMessage(1, "assistant", "Done", ms("2026-12-09T03:00:00Z"))], tool="pi")
    desc = SourceDescriptor("codex:default", "codex", "default", "Codex", str(tmp_path), True)
    svc.store.upsert_source_status(desc, "error", "Transcript read failed")
    evidence = svc.get_report_evidence(single_date="2026-12-09", timezone="UTC")
    assert evidence["source_sync_errors"] == {"codex:default": "Transcript read failed"}
    assert not evidence["input_complete"]
    filtered = svc.get_report_evidence(single_date="2026-12-09", timezone="UTC", source="pi")
    assert filtered["source_sync_errors"] == {} and filtered["input_complete"]

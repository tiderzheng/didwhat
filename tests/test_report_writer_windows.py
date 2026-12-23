"""Small neighboring days share stable bounded packets; only affected quarters change."""
import pytest

from didwhat.models import NormalizedMessage
from report_fixtures import ms, put
from report_v2_fixtures import configured
from report_acceptance_evidence import record_mock_evidence
from test_report_v2_recheck import CompactWriter


YEAR = dict(date_from="2026-01-01", date_to="2026-12-31", report_type="yearly", timezone="UTC")


def test_cross_window_same_day_and_next_day_only_rewrite_the_changed_band_and_root(tmp_path, monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "offline-window-only")
    s, m = configured(tmp_path, supplier=CompactWriter())
    try:
        start = ms("2026-01-01T10:00:00Z")
        messages = [NormalizedMessage(n+1, "assistant", f"Check {n:03d} " + "x"*685,
            start + (n//5)*14*86400000 + n) for n in range(117)]
        _, session = put(s, "boundary", messages)
        records = []
        for label in ("first_cross_window", "same_day", "next_day"):
            if label != "first_cross_window":
                stamp = messages[-1].timestamp_ms + (100 if label == "same_day" else 86400000)
                session.messages.append(NormalizedMessage(len(session.messages)+1, "assistant", label + " " + "x"*685, stamp))
                s.store.upsert_session(session, "core", "Core", None)
            s.preprocess_report(**YEAR, wait=True)
            preview = s.preflight_report(**YEAR)
            before = len(m.calls)
            doc = s.generate_report(**YEAR, wait=True)
            delta = m.calls[before:]
            assert all("facts" in c for c in delta)
            assert len(delta) == (5 if label == "first_cross_window" else 2)
            assert preview["estimated_calls"][0] == len(delta)
            assert len({r["seq"] for i in doc["projects"][0]["items"] for r in i["references"]}) == len(session.messages)
            if label != "first_cross_window":
                # The changed leaf contains only fourth-quarter work; previous bands hit.
                leaf = next(c for c in delta if all(i.startswith("F") for f in c["facts"] for i in f["fact_ids"]))
                assert min(f["observed_at_ms"] for f in leaf["facts"]) >= ms("2026-10-01T00:00:00Z")
                assert doc["generation"]["summary_cache_hits"] == 3
            records.append({"case": label, "facts": len(session.messages), "writes": len(delta),
                "cached_packets": doc["generation"]["summary_cache_hits"]})
        print("WINDOW_INCREMENT", records)
    finally:
        s.reports.stop()

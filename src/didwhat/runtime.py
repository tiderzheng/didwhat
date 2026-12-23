from __future__ import annotations

import os
import sys
from pathlib import Path

from didwhat import __version__


BUILD_ID = "2026-12-23-v7-oss"


def runtime_info(db_path: Path):
    return {"version": __version__, "build_id": BUILD_ID, "process_id": os.getpid(),
        "executable": sys.executable, "code_path": str(Path(__file__).resolve().parent),
        "db_path": str(db_path), "capabilities": {
            "evidence_policy": "dated_only", "independent_heartbeat": True,
            "sync_commit_scope": "source_item", "resumable_sync": True,
            "orca_incremental": "session", "drizzle_incremental": "session_and_delete",
            "harness_registry": "declarative_with_unadapted_detection",
            "source_toggles": True, "schema_version": 7,
            "storage_hygiene": "doctor_and_compact",
            "archive_export": "incremental_markdown",
            "automatic_model_retry": True,
            "provider_retry": "exponential_backoff_2", "evidence_packets": "full_budget",
            "source_failure_policy": "committed_evidence", "json_recovery": "packet_once",
            "validation_recovery": "packet_once", "json_extraction": "fenced_and_last_object",
            "schema_normalization": "lossless_defaults", "adaptive_packet_split": True,
            "extraction_concurrency": True, "multi_provider": "dsh_custom_providers",
            "reporting_backlog": "ai_scientific_spread", "proxy_environment": "client_local_ipv6",
            "model_usage": "dated_events", "report_engine": 2,
            "report_types": ["daily", "weekly", "monthly", "quarterly", "yearly"],
            "project_checkpoints": True, "scope_first_materials": True, "background_preprocessing": "opt_in",
            "report_diagnostics": "redacted_stages"}}

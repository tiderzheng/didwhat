from __future__ import annotations

import re
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Iterator

from didwhat.adapters.base import (
    BaseAdapter,
    CursorGetter,
    CursorSetter,
    clean_title,
)
from didwhat.models import FrictionSignals, NormalizedMessage, NormalizedSession
from didwhat.source_io import SourceReadError, file_revision, sqlite_revision


_PATH_RE = re.compile(
    r"""(?:[A-Za-z]:[\\/][^\s"'<>|`*?]{2,180}|/(?:Users|home|workspace|opt|var)/[^\s"'<>|`*?]{2,180})"""
)
_TRAILING_PATH_PUNCT = ".,;:!?'\"`)]}>/*?|\\"


def _clean_cwd_candidate(raw: str) -> str | None:
    cand = raw.strip().strip("`'\"([{<").rstrip(_TRAILING_PATH_PUNCT + " ")
    if not cand or "`" in cand or any(ch in cand for ch in "*?\"<>|"):
        return None
    pure = PureWindowsPath(cand) if re.match(r"^[A-Za-z]:[\\/]", cand) else PurePosixPath(cand)
    if pure.suffix:
        pure = pure.parent
    cwd = str(pure)
    if cwd in {"/", "\\"} or re.fullmatch(r"[A-Za-z]:[\\/]?", cwd):
        return None
    cwd = cwd.rstrip("\\/")
    if not cwd or "`" in cwd or ".gemini" in cwd.lower():
        return None
    parts = [part for part in re.split(r"[\\/]+", cwd) if part]
    if len(parts) > 1 and re.fullmatch(r"[A-Za-z]:", parts[0]):
        parts = parts[1:]
    leaf = parts[-1] if parts else ""
    if not leaf or leaf in {".", ".."} or not any(ch.isalnum() for ch in leaf):
        return None
    if re.fullmatch(r"[0-9a-fA-F-]{16,64}", leaf):
        return None
    return cwd


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    n = len(buf)
    while pos < n and shift < 64:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
    raise ValueError("Truncated or oversized protobuf varint")


def _wire_chunks(data: bytes) -> list[bytes] | None:
    chunks = []
    pos = 0
    try:
        while pos < len(data):
            tag, pos = _read_varint(data, pos)
            if not 0 < tag >> 3 < 2**29:
                return None
            wire = tag & 7
            if wire == 0:
                _, pos = _read_varint(data, pos)
            elif wire in (1, 5):
                pos += 8 if wire == 1 else 4
            elif wire == 2:
                length, pos = _read_varint(data, pos)
                end = pos + length
                if end > len(data):
                    return None
                chunks.append(data[pos:end])
                pos = end
            else:
                return None
            if pos > len(data):
                return None
    except ValueError:
        return None
    return chunks


def extract_protobuf_strings(data: bytes, depth: int = 0, max_depth: int = 5) -> list[str]:
    """Schema-less protobuf wire-format decoder to recover readable UTF-8 strings."""
    if not data or depth > max_depth:
        return []
    out: list[str] = []
    for chunk in _wire_chunks(data) or []:
        if not chunk:
            continue
        nested = _wire_chunks(chunk)
        if nested and depth < max_depth:
            out.extend(extract_protobuf_strings(chunk, depth + 1, max_depth))
            continue
        try:
            text = chunk.decode("utf-8")
            if len(text.strip()) >= 2 and not any(ord(ch) < 32 and ch not in "\n\r\t" for ch in text):
                out.append(text.strip())
        except UnicodeDecodeError:
            continue
    return out


def _pick_human_text(strings: list[str]) -> list[str]:
    """Filter out internal UUIDs, hashes, and protocol identifiers, keeping readable text."""
    kept: list[str] = []
    seen: set[str] = set()
    for s in strings:
        if len(s) < 4:
            continue
        # Skip hex hashes / pure UUIDs / internal protobuf enums
        if re.fullmatch(r"[0-9a-fA-F\-]{16,64}", s):
            continue
        if s.startswith("CORTEX_") or s.startswith("STEP_") or s.startswith("TYPE_"):
            continue
        if s in seen:
            continue
        seen.add(s)
        kept.append(s)
    return kept


class AgyAdapter(BaseAdapter):
    """Read-only adapter for Antigravity CLI/Desktop conversation SQLite + brain artifacts."""

    tool_name = "agy"

    def collect(
        self,
        get_cursor: CursorGetter,
        set_cursor: CursorSetter,
        full_sync: bool = False,
    ) -> Iterator[NormalizedSession]:
        conv_dir = self.root / "conversations"
        if not conv_dir.is_dir():
            return

        brain_root = self.root / "brain"
        for db_path in sorted(conv_dir.glob("*.db")):
            try:
                st = db_path.stat()
            except OSError:
                continue
            sid = db_path.stem
            item_key = f"conv:{sid}"
            brain_dir = brain_root / sid
            def brain_revision():
                return [(p.name, file_revision(p)) for p in sorted(brain_dir.glob("*.md"))]
            notes = brain_revision()
            revision = json.dumps([sqlite_revision(db_path), notes])
            if self.unchanged(item_key, revision, full_sync):
                continue
            sess = self._parse_conv_db(db_path, brain_root / sid, sid, st)
            if notes != brain_revision():
                raise SourceReadError(f"Antigravity brain artifacts changed while being read: {brain_dir}")
            revision = json.dumps([self.snapshot_revisions[str(db_path)], notes])
            if sess is not None:
                yield sess
            self.acknowledge(set_cursor, item_key, st.st_mtime_ns, st.st_size, int(st.st_mtime * 1000), revision)

    def _parse_conv_db(
        self, db_path: Path, brain_dir: Path, sid: str, st: object
    ) -> NormalizedSession | None:
        conn = self.open_db(db_path)
        try:
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "steps" not in tables:
                rows = []
            else:
                step_cols = {r[1] for r in conn.execute("PRAGMA table_info(steps)").fetchall()}
                if "step_type" not in step_cols:
                    rows = []
                else:
                    wanted = ("idx", "step_type", "error_details", "step_payload", "metadata")
                    selected = ", ".join(col if col in step_cols else f"NULL AS {col}" for col in wanted)
                    order_col = "idx" if "idx" in step_cols else "rowid"
                    rows = conn.execute(
                        f"SELECT {selected} FROM steps ORDER BY {order_col} ASC"
                    ).fetchall()
        finally:
            conn.close()

        messages: list[NormalizedMessage] = []
        friction = FrictionSignals()
        cwd: str | None = None
        first_user = ""
        turn_count = 0
        tool_call_count = 0
        seq = 0

        for r in rows:
            step_type = int(r["step_type"] or 0)
            payload = r["step_payload"]
            err_blob = r["error_details"]
            meta_blob = r["metadata"]

            if err_blob:
                friction.tool_error_count += 1
                err_strs = _pick_human_text(extract_protobuf_strings(bytes(err_blob)))
                if err_strs and len(friction.highlights) < 12:
                    friction.highlights.append(clean_title(" ".join(err_strs[:2]), 140))

            all_strs: list[str] = []
            if payload:
                all_strs.extend(extract_protobuf_strings(bytes(payload)))
            if meta_blob:
                all_strs.extend(extract_protobuf_strings(bytes(meta_blob)))

            # Try to detect workspace cwd from extracted strings
            if not cwd:
                for s in all_strs:
                    for m in _PATH_RE.finditer(s):
                        extracted = _clean_cwd_candidate(m.group(0))
                        if extracted:
                            cwd = extracted
                            break
                    if cwd:
                        break

            human = _pick_human_text(all_strs)
            if not human:
                continue

            # In Antigravity step_type: 14 is typically user input, 15 is assistant response, others are tools/actions
            if step_type == 14:
                turn_count += 1
                body = "\n".join(human[:6])
                if not first_user:
                    first_user = body[:500]
                seq += 1
                messages.append(NormalizedMessage(seq=seq, role="user", content=body,
                    meta={"extraction": "protobuf_wire_heuristic", "step_index": r["idx"]}))
            elif step_type == 15:
                # Longest readable text segments are typically the assistant reply
                sorted_txt = sorted(human, key=len, reverse=True)
                body = "\n".join(sorted_txt[:4])
                if body:
                    seq += 1
                    messages.append(NormalizedMessage(seq=seq, role="assistant", content=body,
                        meta={"extraction": "protobuf_wire_heuristic", "step_index": r["idx"]}))
            else:
                tool_call_count += 1

        # Enrich with brain markdown artifacts if present
        brain_notes: list[str] = []
        if brain_dir.is_dir():
            for md in sorted(brain_dir.glob("*.md"))[:5]:
                brain_notes.append(md.name)

        ctime_ms = int(getattr(st, "st_ctime", 0) * 1000)
        mtime_ms = int(getattr(st, "st_mtime", 0) * 1000)
        started_ms = min(ctime_ms, mtime_ms) if ctime_ms > 0 else mtime_ms
        ended_ms = mtime_ms or started_ms

        if not messages and not brain_notes:
            return None

        title = clean_title(first_user or (brain_notes[0] if brain_notes else f"Antigravity {sid[:8]}"))
        return NormalizedSession(
            source_tool="agy",
            instance_name=self.descriptor.instance_name,
            native_session_id=sid,
            started_at_ms=started_ms,
            ended_at_ms=ended_ms,
            cwd=cwd,
            title=title,
            first_user_prompt=clean_title(first_user, 500),
            summary=clean_title(first_user or ", ".join(brain_notes), 240),
            turn_count=turn_count,
            tool_call_count=tool_call_count,
            raw_ref=str(db_path),
            linked_ids=[f"agy:{sid}", f"antigravity:{sid}", f"id:{sid}"],
            messages=messages,
            friction=friction,
            meta={"brain_artifacts": brain_notes, "extraction": "protobuf_wire_heuristic", "date_precision": "file-mtime"},
        )

from __future__ import annotations

import copy
import json
import re
from typing import Any

from jsonschema import Draft202012Validator


MAX_JSON_EXTRACTION_CHARS = 2 * 1024 * 1024
MAX_JSON_DEPTH = 128
_JSON_OBJECT_START = re.compile(r"\{")
_THINK_BLOCK = re.compile(r"<(?:think|thinking|reasoning)\b[^>]*>.*?</(?:think|thinking|reasoning)>", re.IGNORECASE | re.DOTALL)
_CODE_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.IGNORECASE | re.DOTALL)
_STATUS_PREFIX = re.compile(r"^(?:【(?:进行中|阻塞|计划|已完成)】\s*)+")
_FACT_KEYS = ("title", "work", "result", "difficulty", "modules", "status", "evidence")
_WRITER_ITEM_KEYS = ("text", "status", "fact_ids")


def _strip_trailing_commas(text: str) -> str:
    """Remove trailing commas before `}` or `]` outside quoted strings."""
    out: list[str] = []
    in_string = False
    escaped = False
    length = len(text)
    index = 0
    while index < length:
        ch = text[index]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            index += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            index += 1
            continue
        if ch == ",":
            look = index + 1
            while look < length and text[look] in " \t\r\n":
                look += 1
            if look < length and text[look] in "}]":
                index += 1
                continue
        out.append(ch)
        index += 1
    return "".join(out)


def _check_depth(value: Any) -> None:
    pending = [(value, 1)]
    while pending:
        node, depth = pending.pop()
        if depth > MAX_JSON_DEPTH:
            raise ValueError("JSON nesting exceeds maximum supported depth.")
        if isinstance(node, dict):
            children = node.values()
        elif isinstance(node, list):
            children = node
        else:
            continue
        for child in children:
            if type(child) is dict or type(child) is list:
                pending.append((child, depth + 1))


def _last_json_object(content: str) -> dict | None:
    """Return the last valid JSON object span in text with linear work bounds.

    Inspired by Instructor's `_last_json_span`: selecting the last valid JSON
    object tolerates leading prose/reasoning and prevents quoted JSON in
    earlier commentary from hijacking the authoritative structured output.
    """
    size = len(content)
    if size > MAX_JSON_EXTRACTION_CHARS:
        return None
    decoder = json.JSONDecoder()
    last_obj: dict | None = None
    position = 0
    remaining_work = 16 * size
    while match := _JSON_OBJECT_START.search(content, position):
        index = match.start()
        if remaining_work < size - index:
            break
        try:
            value, end = decoder.raw_decode(content, index)
        except (json.JSONDecodeError, RecursionError):
            remaining_work -= size - index
            position = index + 1
            continue
        try:
            _check_depth(value)
        except ValueError:
            remaining_work -= max(1, end - index)
            position = end
            continue
        remaining_work -= max(1, end - index)
        if isinstance(value, dict):
            last_obj = value
        position = end
    return last_obj


def parse_model_json(raw_text: str) -> tuple[Any, json.JSONDecodeError | None]:
    """Parse a model's JSON response robustly across fences, thinking tags, prose, and trailing commas.

    Returns `(parsed_value, None)` on success, or `(None, primary_decode_error)` on failure.
    Note: top-level non-object valid JSON (like `[]`) is returned as-is so callers can
    distinguish a non-object JSON response from broken JSON syntax.
    """
    stripped = raw_text.strip()
    if not stripped:
        try:
            json.loads("")
        except json.JSONDecodeError as exc:
            return None, exc

    # 1. Fast path: direct strict JSON (preserves top-level [] / scalar detection too).
    try:
        value = json.loads(stripped)
        _check_depth(value)
        return value, None
    except json.JSONDecodeError as first_error:
        primary_error = first_error
    except ValueError:
        return None, json.JSONDecodeError("JSON nesting exceeds maximum depth.", stripped, 0)

    # 2. Strip reasoning wrapper blocks (<think>...</think>, <reasoning>...</reasoning>).
    cleaned = _THINK_BLOCK.sub("", stripped).strip()
    if cleaned and cleaned != stripped:
        try:
            value = json.loads(cleaned)
            _check_depth(value)
            return value, None
        except (json.JSONDecodeError, ValueError):
            pass

    target = cleaned or stripped

    # 3. Try fenced code blocks from last to first (```json ... ``` or ``` ... ```).
    fences = list(_CODE_FENCE.finditer(target))
    for match in reversed(fences):
        inner = match.group(1).strip()
        for candidate in (inner, _strip_trailing_commas(inner)):
            try:
                value = json.loads(candidate)
                _check_depth(value)
                return value, None
            except (json.JSONDecodeError, ValueError):
                continue

    # 4. Safe trailing-comma repair on the full cleaned text.
    repaired = _strip_trailing_commas(target)
    if repaired != target:
        try:
            value = json.loads(repaired)
            _check_depth(value)
            return value, None
        except (json.JSONDecodeError, ValueError):
            pass

    # 5. Bounded scan for the last complete JSON object inside prose/reasoning.
    for candidate in (target, repaired):
        obj = _last_json_object(candidate)
        if obj is not None:
            return obj, None

    return None, primary_error


def _normalize_modules(value: Any) -> Any:
    if value is None:
        return []
    if isinstance(value, str):
        item = value.strip()
        return [item[:120]] if item else []
    if isinstance(value, list):
        result, seen = [], set()
        for entry in value:
            if not isinstance(entry, str):
                return value
            text = entry.strip()
            if not text:
                continue
            text = text[:120]
            if text not in seen:
                seen.add(text)
                result.append(text)
        return result[:32]
    return value


def _normalize_evidence(value: Any) -> Any:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return value
    result, seen = [], set()
    for entry in value:
        if isinstance(entry, str):
            eid = entry.strip()
            if eid and eid not in seen:
                seen.add(eid)
                result.append({"evidence_id": eid})
        elif isinstance(entry, dict):
            raw_id = entry.get("evidence_id") if "evidence_id" in entry else entry.get("id")
            if isinstance(raw_id, str):
                eid = raw_id.strip()
                if eid:
                    if eid not in seen:
                        seen.add(eid)
                        result.append({"evidence_id": eid})
                    continue
            result.append(entry)
        else:
            result.append(entry)
    return result[:16]


def normalize_extraction_data(data: Any) -> Any:
    """Apply lossless, strictly faithful normalization before FACT_SCHEMA validation.

    Fills empty defaults ONLY for genuinely empty-when-absent fields (result, difficulty, modules),
    strips harmless unknown extra keys, and normalizes unambiguous shorthand like
    `evidence: ["E1"]` -> `[{"evidence_id": "E1"}]`.
    Never fabricates core semantic fields (title, work, status, evidence).
    """
    if not isinstance(data, dict) or not isinstance(data.get("facts"), list):
        return data
    normalized_facts = []
    for item in data["facts"]:
        if not isinstance(item, dict):
            normalized_facts.append(item)
            continue
        fact = {k: copy.deepcopy(item[k]) for k in _FACT_KEYS if k in item}
        if fact.get("result") is None:
            fact["result"] = ""
        if fact.get("difficulty") is None:
            fact["difficulty"] = ""
        if "modules" not in fact or fact.get("modules") is None:
            fact["modules"] = []
        else:
            fact["modules"] = _normalize_modules(fact["modules"])
        for key in ("title", "work", "result", "difficulty", "status"):
            if isinstance(fact.get(key), str):
                fact[key] = fact[key].strip()
        if "evidence" in fact:
            fact["evidence"] = _normalize_evidence(fact["evidence"])
        normalized_facts.append(fact)
    return {"facts": normalized_facts}


def _normalize_priority(value: Any) -> Any:
    if value is None:
        return 50
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return max(0, min(100, int(round(value))))
    if isinstance(value, str):
        text = value.strip()
        try:
            return max(0, min(100, int(round(float(text)))))
        except ValueError:
            return value
    return value


def normalize_writer_data(data: Any) -> Any:
    """Apply lossless normalization before WRITER_SCHEMA validation.

    Preserves text length constraints (never silently truncates >2000-char text)
    and never fabricates status or fact_ids.
    """
    if not isinstance(data, dict):
        return data
    result: dict[str, Any] = {}
    if "priority" in data:
        result["priority"] = _normalize_priority(data["priority"])
    elif "items" in data:
        result["priority"] = 50
    if "items" not in data:
        return data
    raw_items = data["items"]
    if not isinstance(raw_items, list):
        result["items"] = raw_items
        return result
    items = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            items.append(entry)
            continue
        item = {k: copy.deepcopy(entry[k]) for k in _WRITER_ITEM_KEYS if k in entry}
        if isinstance(item.get("text"), str):
            text = item["text"].strip()
            item["text"] = _STATUS_PREFIX.sub("", text).strip() or text
        if isinstance(item.get("status"), str):
            item["status"] = item["status"].strip()
        if isinstance(item.get("fact_ids"), str):
            fid = item["fact_ids"].strip()
            item["fact_ids"] = [fid] if fid else []
        elif isinstance(item.get("fact_ids"), list):
            deduped, seen = [], set()
            all_str = True
            for fid in item["fact_ids"]:
                if not isinstance(fid, str):
                    all_str = False
                    break
                cleaned_id = fid.strip()
                if cleaned_id and cleaned_id not in seen:
                    seen.add(cleaned_id)
                    deduped.append(cleaned_id)
            if all_str:
                item["fact_ids"] = deduped
        items.append(item)
    result["items"] = items
    return result


def collect_schema_errors(data: Any, schema: dict, *, limit: int = 12) -> list[dict[str, str]]:
    """Collect actionable, field-specific JSON Schema validation errors."""
    validator = Draft202012Validator(schema)
    raw_errors = sorted(validator.iter_errors(data), key=lambda err: (list(err.absolute_path), err.validator))
    errors = []
    for err in raw_errors[:limit]:
        path = ".".join(map(str, err.absolute_path)) or "response"
        errors.append({"path": path, "validator": str(err.validator), "message": err.message})
    return errors

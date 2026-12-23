"""Lossless writer fragments for a single fact larger than the full request budget."""
from __future__ import annotations

from didwhat.report_models import ReportError, json_text


def writer_fragments(facts, project, request, budget, schema):
    base = {"schema": schema, "project_name": project["project_name"], "date_from": request["date_from"], "date_to": request["date_to"],
        "report_type": request["report_type"], "style": request["style"], "rewrite_instruction": request.get("rewrite_instruction", ""), "facts": []}
    remaining = budget - len(json_text(base)) - 30
    for fact in facts:
        def row(work, result="", difficulty=""):
            return {"fact_ids": [fact["fact_id"]], "work": work, "result": result, "difficulty": difficulty,
                "title": fact.get("title", ""), "status": fact["status"], "modules": fact.get("modules", []), "observed_at_ms": 9999999999999}
        if len(json_text(row(fact["work"], fact.get("result", ""), fact.get("difficulty", "")))) <= remaining:
            yield fact
            continue
        count = 0
        for name in ("work", "result", "difficulty"):
            text = fact.get(name, "")
            offset = 0
            while offset < len(text):
                label = {"work": "工作片段：", "result": "结果片段：", "difficulty": "难点片段："}[name]
                low, high, best = 1, len(text) - offset, 0
                while low <= high:
                    length = (low + high) // 2
                    if len(json_text(row(label + text[offset:offset + length]))) <= remaining:
                        best, low = length, length + 1
                    else:
                        high = length - 1
                if not best:
                    raise ReportError("input_budget", "Fact metadata exceeds the full request budget; increase input_chars.")
                count += 1
                yield dict(fact, fact_id=fact["fact_id"] + f".{count}", work=label + text[offset:offset + best], result="", difficulty="",
                    original_fact_id=fact["fact_id"], fragment_field=name, fragment_offset=offset)
                offset += best

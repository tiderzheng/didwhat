"""Bounded synthesis with local, durable reference groups instead of leaf-ID inflation."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from didwhat.generation import STATUS_LABELS, validate_model
from didwhat.report_fact_packets import writer_fragments
from didwhat.report_fact_policy import POLICY_REVISION, observed, state_history, validate_current_completion, writer_context
from didwhat.report_json import normalize_writer_data
from didwhat.report_models import ReportError, json_text
from didwhat.report_packets import iter_packets
from didwhat.report_prompts import WRITER_SCHEMA, WRITING_PROMPT


WRITER_REVISION = "reference-groups-v1"
GROUP_PROMPT = WRITING_PROMPT + "\nG 编号代表已校验的下层事项集合，本地会展开到全部原事实和原文；只引用本包提供的编号，不枚举下层编号。保留不同事项、状态变化和风险，不能为压缩而把不同事项写成同一个结论。observed_status 是历史事件状态，status/current_status 是本期最新状态。"


def writer_base(project, request, instruction=""):
    return {"schema": WRITER_SCHEMA, "project_name": project["project_name"], "date_from": request["date_from"],
        "date_to": request["date_to"], "report_type": request["report_type"], "style": request["style"], "rewrite_instruction": instruction}


def writer_row(fact):
    row = {"fact_ids": [fact["fact_id"]], "work": fact["work"], "result": fact.get("result", ""),
        "difficulty": fact.get("difficulty", ""), "title": fact.get("title", ""), "status": fact["status"],
        "modules": fact.get("modules", []), "observed_at_ms": observed(fact)}
    if fact.get("current_status") != fact.get("observed_status"):
        row.update({k: fact[k] for k in ("observed_status", "current_status") if k in fact})
    return row


def fact_day(fact, request):
    stamp = observed(fact)
    if not stamp:
        return request["date_from"]
    moment = datetime.fromtimestamp(stamp / 1000).astimezone() if request["timezone"] == "local" else datetime.fromtimestamp(stamp / 1000, ZoneInfo(request["timezone"]))
    return moment.date().isoformat()


def writing_inputs(project, facts, request, input_chars, instruction=""):
    compact = [dict(f, fact_id=f"F{i}") for i, f in enumerate(writer_context(facts), 1)]
    base = writer_base(project, request, instruction)
    budget = input_chars - len(WRITING_PROMPT) - 600
    compact = list(writer_fragments(compact, project, dict(request, rewrite_instruction=instruction), budget, WRITER_SCHEMA))
    rows = [writer_row(f) for f in compact]
    # Keep the one-request path. Neighboring small days share a stable calendar-quarter
    # band; a day requiring multiple packets retains its existing independent packets.
    direct = list(iter_packets(rows, base, "facts", budget))
    if len(direct) == 1:
        return compact, direct, WRITING_PROMPT, budget
    budget = input_chars - len(GROUP_PROMPT) - 600
    compact = list(writer_fragments([dict(f, fact_id=f"F{i}") for i, f in enumerate(writer_context(facts), 1)],
        project, dict(request, rewrite_instruction=instruction), budget, WRITER_SCHEMA))
    days = {}
    for fact in compact:
        days.setdefault(fact_day(fact, request), []).append(writer_row(fact))
    quarters = {}
    for day, selected in sorted(days.items()):
        quarters.setdefault((day[:4], (int(day[5:7]) - 1) // 3), []).append(selected)
    packets = []
    for selected_days in quarters.values():
        pending = []
        for selected in selected_days:
            daily = list(iter_packets(selected, base, "facts", budget))
            if len(daily) > 1:
                packets.extend(iter_packets(pending, base, "facts", budget))
                pending = []
                packets.extend(daily)
            else:
                pending.extend(selected)
        packets.extend(iter_packets(pending, base, "facts", budget))
    return compact, packets, GROUP_PROMPT, budget


def writing_plan(project, facts, request, input_chars, instruction=""):
    _, packets, prompt, budget = writing_inputs(project, facts, request, input_chars, instruction)
    count, rounds = len(packets), [len(packets)]
    base = writer_base(project, request, instruction)
    while count > 1:
        minimal = [{"fact_ids": [f"G{i}"], "work": "摘要", "status": "reviewed", "observed_at_ms": 0} for i in range(count)]
        after = len(list(iter_packets(minimal, base, "facts", budget)))
        if after >= count:
            raise ReportError("input_budget", "当前窗口连两个最小归并节点也无法容纳；首个写稿请求未发送，请缩小项目范围或明确调整输入窗口。")
        rounds.append(after)
        count = after
    minimum = sum(rounds)
    return {"mode": "direct" if prompt == WRITING_PROMPT else "reference_tree", "leaf_packets": rounds[0],
        "partition": "direct" if prompt == WRITING_PROMPT else "stable_calendar_quarter_v2",
        "minimum_round_packets": rounds, "estimated_calls": [minimum, minimum * 5],
        "estimate_basis": "actual_ready_facts; one_compact_item_per_packet_lower_bound; five_attempts_per_node_estimate; actual_items_may_add_nodes"}


def summary_identity(p, data, prompt):
    return summary_key(p.request, p.writing_spec, p.local.stable_fact_ids, data, prompt)


def summary_key(request, spec, stable, data, prompt):
    from didwhat.report_v2 import material_key
    selected = {i for f in data["facts"] for i in f["fact_ids"]}
    reverse = {stable[i]: i for i in selected}
    canonical = dict(data, facts=[dict(f, fact_ids=[stable[i] for i in f["fact_ids"]]) for f in data["facts"]])
    scope = {k: request.get(k) for k in ("date_from", "date_to", "timezone", "source", "search")}
    return material_key("summary", [scope, canonical, spec, prompt, WRITER_REVISION]), reverse


def group_key(scope, project_id, spec, stable_leaves, text, status):
    from didwhat.report_v2 import material_key
    return material_key("reference_group", [scope, project_id, spec, WRITER_REVISION, sorted(stable_leaves), text, status])


def validate_output(p, raw, allowed):
    candidate = normalize_writer_data(raw)
    validate_model(candidate, WRITER_SCHEMA, "writing")
    by_id = {f["fact_id"]: f for f in p.local.writer_all_facts}
    for item in candidate["items"]:
        if set(item["fact_ids"]) - allowed:
            raise ReportError("invalid_fact_reference", "归并引用了本包之外的节点。", 502)
        cited = [by_id[i] for handle in item["fact_ids"] for i in p.local.writer_handles[handle]]
        if item["status"] == "completed" and not any(f["status"] == "completed" for f in cited):
            raise ReportError("unsupported_report_completion", "归并没有可支持完成的事实。", 502)
        validate_current_completion(item, cited, p.local.writer_all_facts)
    p.validate_writer_coverage(candidate, allowed)
    return candidate, []


def save_history(p, group_key_value, fact_ids, facts, request):
    from didwhat.report_v2 import material_key
    history = state_history([facts[i] for i in fact_ids])
    key = material_key("reference_history", [group_key_value, POLICY_REVISION, history])
    p.repo.save_material(key, "reference_history", p.local.project_id, request, {},
        {"policy_revision": POLICY_REVISION}, {"fact_ids": fact_ids, "state_history": history,
            "policy_revision": POLICY_REVISION}, [group_key_value])
    return key, history


def refresh_cached_groups(p, project, request):
    groups = project.get("reference_groups", [])
    if not any(g.get("history_revision") != POLICY_REVISION for g in groups):
        return project, []
    facts = {f["fact_id"]: f for f in writer_context(project["facts"])}
    updated, histories = [], []
    for group in groups:
        payload = p.repo.material(group["key"])
        key, _ = save_history(p, group["key"], payload["fact_ids"], facts, request)
        histories.append(key)
        updated.append(dict(group, history_key=key, history_revision=POLICY_REVISION))
    return dict(project, reference_groups=updated), histories


def promote_items(p, output, writer_key, request, level, prefix, offset=0):
    nodes = []
    by_id = {f["fact_id"]: f for f in p.local.writer_all_facts}
    scope = {k: request.get(k) for k in ("date_from", "date_to", "timezone", "source", "search", "style", "report_type")}
    for item in output["items"]:
        leaves = list(dict.fromkeys(i for handle in item["fact_ids"] for i in p.local.writer_handles[handle]))
        key = group_key(scope, p.local.project_id, p.writing_spec, [p.local.stable_fact_ids[i] for i in leaves], item["text"], item["status"])
        handle = f"{prefix}.{offset + len(nodes) + 1}"
        p.local.writer_handles[handle], p.local.stable_fact_ids[handle] = leaves, key
        ids = list(dict.fromkeys(p.local.writer_original_ids[i] for i in leaves))
        dependencies = [p.local.stable_fact_ids[i] for i in item["fact_ids"] if i.startswith("G")]
        dependencies.extend(p.local.writer_materials[i] for i in ids if i in p.local.writer_materials)
        selected = [by_id[i] for i in leaves]
        with p.service.store.batch():
            history_key, history = save_history(p, key, ids, p.local.writer_current_facts, request)
            node = {"key": key, "level": level, "child_ids": [p.local.stable_fact_ids[i] for i in item["fact_ids"]],
                "fact_ids": ids, "text": item["text"], "status": item["status"],
                "coverage": sorted({fact_day(f, request) for f in selected}), "state_history": history,
                "writer_revision": WRITER_REVISION, "history_key": history_key, "policy_revision": POLICY_REVISION}
            p.repo.save_material(key, "reference_group", p.local.project_id, request, scope, p.writing_spec,
                node, dependencies + [writer_key])
        p.local.writer_groups.append({"key": key, "history_key": history_key, "history_revision": POLICY_REVISION,
            "level": level, "fact_ids": ids, "coverage": node["coverage"]})
        p.local.summary_keys.extend([key, history_key])
        nodes.append({"fact_ids": [handle], "work": item["text"], "status": item["status"],
            "observed_at_ms": max(observed(f) for f in selected)})
    return nodes


def split_and_merge(p, model, prompt, data, validator, slot):
    """Reuse validated halves, then synthesize their short handles under the same schema."""
    original_stage, middle = p.local.writer_stage, len(data["facts"]) // 2
    children = []
    for rows in (data["facts"][:middle], data["facts"][middle:]):
        allowed = {i for row in rows for i in row["fact_ids"]}
        output, _ = p.call(model, prompt, dict(data, facts=rows),
            validator=lambda raw, selected=allowed: validate_output(p, raw, selected), slot=slot)
        children.append((output, p.local.summary_keys[-1]))
    combined = {"priority": max(output["priority"] for output, _ in children),
        "items": [item for output, _ in children for item in output["items"]]}
    if len(combined["items"]) <= WRITER_SCHEMA["properties"]["items"]["maxItems"]:
        # Preserve the original small-split contract. Local assembly still runs the
        # parent's full schema, reference, current-state and coverage validation.
        return validator(combined) if validator else validate_output(p, combined,
            {i for row in data["facts"] for i in row["fact_ids"]})[0]
    nodes, parents = [], {}
    serial = p.local.writer_split_serial
    p.local.writer_split_serial += 1
    prefix = f"Gsplit{serial}"
    for output, writer_key in children:
        created = promote_items(p, output, writer_key, p.request, 0, prefix + "L0", len(nodes))
        for node, item in zip(created, output["items"]):
            parents[node["fact_ids"][0]] = item["fact_ids"]
        nodes.extend(created)
    base = {k: v for k, v in data.items() if k != "facts"}
    budget = p.settings["input_chars"] - len(GROUP_PROMPT) - 600
    level = 1
    try:
        while True:
            try:
                packets = list(iter_packets(nodes, base, "facts", budget))
            except ReportError as error:
                if error.code != "input_budget":
                    raise
                raise ReportError("input_budget", "已验证子包的单项表达超过归并窗口；成功子包已保留，未截断内容。请核对表达或当前输入窗口后继续。") from error
            following = []
            p.local.writer_stage = "merge"
            for packet in packets:
                allowed = {i for row in packet["facts"] for i in row["fact_ids"]}
                output, _ = p.call(model, GROUP_PROMPT, packet,
                    validator=lambda raw, selected=allowed: validate_output(p, raw, selected), slot=slot)
                if len(packets) == 1:
                    result = dict(output, items=[dict(item, fact_ids=list(dict.fromkeys(i for handle in item["fact_ids"]
                        for i in parents[handle]))) for item in output["items"]])
                    return validator(result) if validator else result
                # Every level has its own aliases. An output can legitimately repeat
                # citations, so its item count need not be smaller than its input count.
                created = promote_items(p, output, p.local.summary_keys[-1], p.request, level,
                    f"{prefix}L{level}", len(following))
                for node, item in zip(created, output["items"]):
                    parents[node["fact_ids"][0]] = list(dict.fromkeys(i for handle in item["fact_ids"] for i in parents[handle]))
                following.extend(created)
            if len(following) >= len(nodes) and len(json_text(following)) >= len(json_text(nodes)):
                raise ReportError("input_budget", "运行时归并未收敛；成功子包保留，请调整范围或表达后继续。")
            nodes, level = following, level + 1
    finally:
        p.local.writer_stage = original_stage


def handles_for(compact, facts):
    originals = {f"F{i}": f["fact_id"] for i, f in enumerate(facts, 1)}
    handles = {f["fact_id"]: [f["fact_id"]] for f in compact}
    stable = {f["fact_id"]: json_text([originals[f.get("original_fact_id", f["fact_id"])],
        f.get("fragment_field"), f.get("fragment_offset")]) for f in compact}
    original_ids = {f["fact_id"]: originals[f.get("original_fact_id", f["fact_id"])] for f in compact}
    return handles, stable, original_ids


def cached_writing_plan(repo, spec, project, facts, request, input_chars, instruction=""):
    """Follow verified cached nodes; unknown outputs use a minimum-size placeholder.

    No model is instantiated, and no missing node is computed by this read-only plan.
    """
    plan = writing_plan(project, facts, request, input_chars, instruction)
    compact, packets, prompt, budget = writing_inputs(project, facts, request, input_chars, instruction)
    handles, stable, _ = handles_for(compact, facts)
    by_id = {f["fact_id"]: f for f in compact}
    base = writer_base(project, request, instruction)
    scope = {k: request.get(k) for k in ("date_from", "date_to", "timezone", "source", "search", "style", "report_type")}
    unknown, cached_count, missing, level = set(), 0, 0, 0
    while True:
        nodes = []
        for packet in packets:
            selected = {i for row in packet["facts"] for i in row["fact_ids"]}
            pending = bool(selected & unknown)
            key, reverse = summary_key(request, spec, stable, dict(packet, project_id=project["project_id"]), prompt)
            cached = None if pending else repo.material(key)
            if cached is not None:
                cached_count += 1
                items = [dict(i, fact_ids=[reverse[s] for s in i["fact_ids"]]) for i in cached["output"]["items"]]
            else:
                missing += 1
                pending = True
                items = [{"text": "x", "status": "planned", "fact_ids": sorted(selected)}]
            if len(packets) == 1:
                break
            for item in items:
                leaves = list(dict.fromkeys(i for handle in item["fact_ids"] for i in handles[handle]))
                key = group_key(scope, project["project_id"], spec, [stable[i] for i in leaves], item["text"], item["status"])
                handle = f"G{level}.{len(nodes) + 1}"
                handles[handle], stable[handle] = leaves, key
                if pending:
                    unknown.add(handle)
                nodes.append({"fact_ids": [handle], "work": item["text"], "status": item["status"],
                    "observed_at_ms": 0 if pending else max(observed(by_id[i]) for i in leaves)})
        if len(packets) == 1:
            break
        after = list(iter_packets(nodes, base, "facts", budget))
        if len(after) >= len(packets) and len(json_text(nodes)) >= sum(len(json_text(packet["facts"])) for packet in packets):
            raise ReportError("input_budget", "已缓存节点无法继续缩小到写稿窗口；请核对表达或范围。")
        packets, level = after, level + 1
    return dict(plan, cached_writer_packets=cached_count, estimated_calls=[missing, missing * 5],
        estimate_basis="exact_cached_node_keys; minimum_missing_outputs; actual_items_and_retries_may_add_nodes")


def synthesize(p, project, facts, request, instruction=""):
    plan = writing_plan(project, facts, request, p.settings["input_chars"], instruction)
    compact, packets, prompt, budget = writing_inputs(project, facts, request, p.settings["input_chars"], instruction)
    p.local.writer_all_facts = compact
    p.local.writer_handles, p.local.stable_fact_ids, original_ids = handles_for(compact, facts)
    p.local.writer_original_ids = original_ids
    p.local.writer_current_facts = {f["fact_id"]: f for f in writer_context(facts)}
    p.local.writer_split_serial = 0
    p.local.active_splits = set()
    remaining = min(p.settings["max_calls"], p.service.reports.settings()["max_calls"]) - p.call_guard.calls
    cached_leaves = any(p.repo.material(summary_identity(p, dict(packet, project_id=p.local.project_id), prompt)[0]) is not None for packet in packets)
    if not cached_leaves and remaining < plan["estimated_calls"][0]:
        raise ReportError("call_budget", f"该项目至少需要 {plan['estimated_calls'][0]} 次写稿请求，当前剩余 {remaining} 次；已准备事实保留，首个写稿请求未发送。")
    by_id = {f["fact_id"]: f for f in compact}
    with p.service.store.connection() as conn:
        materials = {r["fact_id"]: r["material_key"] for r in conn.execute("SELECT fact_id,material_key FROM report_facts WHERE project_id=? AND fact_id IN (SELECT value FROM json_each(?))",
            (project["project_id"], json_text([f["fact_id"] for f in facts])))}
    p.local.summary_keys = []
    groups, level, output = [], 0, None
    p.local.writer_groups, p.local.writer_materials = groups, materials
    base = writer_base(project, request, instruction)
    p.update(stage="write", project_name=project["project_name"], project_id=project["project_id"], writing_plan=plan)
    while True:
        p.local.writer_stage = "write" if len(packets) == 1 else "merge"
        nodes = []
        for packet in packets:
            allowed = {i for row in packet["facts"] for i in row["fact_ids"]}

            def validate(raw, selected=allowed):
                return validate_output(p, raw, selected)

            output, _ = p.call(p.settings["writing_model"], prompt, packet, validator=validate, slot="writing")
            if len(packets) == 1:
                break
            nodes.extend(promote_items(p, output, p.local.summary_keys[-1], request, level, f"G{level}", len(nodes)))
        if len(packets) == 1:
            break
        after = list(iter_packets(nodes, base, "facts", budget))
        if len(after) >= len(packets) and len(json_text(nodes)) >= sum(len(json_text(packet["facts"])) for packet in packets):
            raise ReportError("input_budget", "归并内容未缩小到可写窗口；成功节点已保存，继续可复用，请调整表达或范围。")
        packets, level = after, level + 1
    used, items = set(), []
    original_facts = {f["fact_id"]: f for f in facts}
    for item in output["items"]:
        leaves = list(dict.fromkeys(i for handle in item["fact_ids"] for i in p.local.writer_handles[handle]))
        used.update(leaves)
        ids = list(dict.fromkeys(original_ids[i] for i in leaves))
        refs = {json_text(ref): ref for i in ids for ref in original_facts[i]["references"]}
        label = STATUS_LABELS.get(item["status"], "")
        text = item["text"] if not label or item["text"].startswith(label) else label + item["text"]
        items.append(dict(item, text=text, fact_ids=ids, references=list(refs.values())))
    if set(by_id) - used:
        raise ReportError("unaccounted_facts", "终稿没有覆盖全部事实片段；不能发布。", 502)
    return {"project_id": project["project_id"], "project_name": project["project_name"], "priority": output["priority"],
        "facts": facts, "items": items, "content_md": "\n\n".join(f"{i}. {item['text']}" for i, item in enumerate(items, 1)),
        "edited": False, "reference_groups": groups, "writing_plan": plan, "writer_revision": WRITER_REVISION}

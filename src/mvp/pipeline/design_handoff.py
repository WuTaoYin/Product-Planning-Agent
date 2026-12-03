"""Evidence-preserving research handoff to the four-stage artwork workflow.

Design directions are operator inputs.  This module never rewrites a research
conclusion to agree with a proposed product and never marks real-world work as
finished.  GET projections read registered snapshots without creating folders.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import uuid
from pathlib import Path

from . import store

SCHEMA_VERSION = "design_handoff_v1"
_DIRECTION_KEYS = ("culture_ip", "prototype_id", "product", "product_value", "style", "style_value",
                   "notes", "original_text")
_STAGES = ("wave1", "wave2", "survey", "survey_wave2", "cleaning_wave1", "cleaning",
           "expectations_wave1", "expectations_wave2", "industrial_wave1", "industrial_wave2", "planning")


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _statuses(state: dict) -> dict:
    statuses = {row.get("key"): row.get("status") for row in state.get("stages", []) if isinstance(row, dict)}
    for key, parent in (("expectations_wave1", "cleaning_wave1"), ("expectations_wave2", "cleaning")):
        if key not in statuses and statuses.get(parent) == "completed" and isinstance(state.get("results", {}).get(key), dict):
            statuses[key] = "completed"
    return statuses


def _blocked(state: dict) -> bool:
    dispatch = state.get("agent_dispatch") or {}
    return bool(dispatch.get("requires_reconciliation") or dispatch.get("status") == "unknown"
                or state.get("status") == "requires_reconciliation")


def _direction(state: dict) -> dict:
    saved = state.get("design_direction")
    if isinstance(saved, dict):
        return {**{key: copy.deepcopy(saved.get(key, "")) for key in _DIRECTION_KEYS},
                "origin": "user_proposed", "classification": "DESIGN_INPUT",
                "input_id": saved.get("input_id"), "saved_at": saved.get("saved_at"),
                "status": "proposed"}
    return {"culture_ip": "", "prototype_id": "", "product": "", "product_value": "",
            "style": "", "style_value": "", "origin": "awaiting_user_direction",
            "classification": "DESIGN_INPUT", "status": "needs_direction",
            "basis": "请自行选择设计原型、产品和风格"}


def _prototype(direction: dict) -> dict | None:
    configured = os.environ.get("MVP_CREATIVE_MATERIAL_CATALOG", "").strip()
    if not configured or not direction.get("prototype_id"):
        return None
    try:
        catalog = json.loads(Path(configured).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    for row in catalog if isinstance(catalog, list) else []:
        if isinstance(row, dict) and row.get("id") == direction.get("prototype_id"):
            return {key: copy.deepcopy(row[key]) for key in
                    ("id", "name", "file", "description", "material", "culture", "date", "objectUrl",
                     "imageUrl", "sourceProvider", "credit", "license") if key in row}
    return None


def _ids(value) -> list[str]:
    return list(dict.fromkeys(item for item in value if isinstance(item, str) and item)) if isinstance(value, list) else []


def _rows(value) -> list[dict]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _workflow(direction: dict, has_prototype: bool) -> list[dict]:
    ready = direction.get("status") != "needs_direction"
    groups = [
        ("culture", "文化素材收集与 IP 确定", [
            ("1.1", "从文化素材资源库选择文化 IP", "文化原型、图片来源与授权", "已选文化原型及素材记录", "选择或更换文化素材"),
            ("1.2", "文化 IP 与产品结合", "预设产品、风格、调研对照材料", "文化 IP × 产品 × 风格设计简报", "核对设计方向与研究证据"),
            ("1.3", "完成初步视觉方案", "文化原型参考图与设计提示词", "多张候选效果图及真实生成任务记录", "进入图片创作生成候选图"),
        ]),
        ("review", "团队讨论与定稿", [
            ("2.1", "调出候选图片供团队讨论", "真实生成的候选图", "候选图集与评审记录", "提交候选图进行讨论"),
            ("2.2", "产品岗评审", "候选造型与调研风格、需求证据", "产品岗原始意见", "记录造型与需求是否匹配"),
            ("2.3", "视频岗评审", "候选姿态、轮廓与宣传用途", "视频岗原始意见", "记录动画和宣传视频可用性"),
            ("2.4", "直播岗评审", "候选图与直播展示场景", "直播岗原始意见", "记录抓眼程度和展示效果"),
            ("2.5", "美工岗评审", "候选线条、纹饰和编辑素材", "美工岗原始意见与精修工作量", "记录线条纹饰及人工精修要求"),
            ("2.6", "综合意见选定最终参考款", "各岗位真实评审记录", "人工确认的参考款与决定记录", "确认参考款并留存定稿意见"),
        ]),
        ("manufacturing", "厂家沟通与人工精修", [
            ("3.1", "询问商家图片与工艺要求", "参考效果图与拟采用工艺", "厂家真实沟通记录、工艺难点及三视图要求", "录入厂家反馈与原始附件"),
            ("3.2", "使用智能体简化并生成线稿", "厂家真实修改要求与参考款", "简化线稿、正侧背视图及版本记录", "依据实际反馈修改并生成线稿"),
            ("3.3", "人工精修", "线稿、工艺要求、颜色参考", "人工描摹、填色与清理路径后的矢量文件", "上传人工精修文件并记录修改"),
            ("3.4", "交付商家生产", "已确认矢量文件与制作要求", "真实交付记录、样品及实物成品", "经人工确认后交付并上传成品记录"),
        ]),
        ("detail", "制作商品详情页", [
            ("4", "制作商品详情页", "真实成品图、规格、材质、价格及来源", "供直播上架使用的商品详情页", "依据已确认信息制作并人工审核详情页"),
        ]),
    ]
    workflow = []
    for group_id, title, specs in groups:
        steps = [{"id": sid, "title": name, "status": "ready" if ready and
                  (sid == "1.1" and has_prototype or sid == "1.2") else "pending",
                  "input": source, "output": output, "action": action}
                 for sid, name, source, output, action in specs]
        workflow.append({"id": group_id, "title": title,
                         "status": "ready" if group_id == "culture" and ready else "pending", "steps": steps})
    return workflow


def build_design_brief(state: dict, stage_payloads: dict | None = None) -> dict:
    """Pure projection of completed research into actionable design inputs.

    stage_payloads is an explicit stage->payload map.  Only completed stages are
    consumed even if a caller passes an old snapshot.  With no map, current
    in-memory results are used; HTTP readers must use get_design_brief instead.
    """
    statuses = _statuses(state)
    payloads = stage_payloads if stage_payloads is not None else state.get("results", {})
    payloads = payloads if isinstance(payloads, dict) else {}
    # Local references are read-only. Copy only fields that leave this builder;
    # cloning complete cleaning snapshots several times is expensive on real
    # runs with tens of thousands of records.
    data = {key: value for key, value in payloads.items()
            if statuses.get(key) == "completed" and isinstance(value, dict)} if not _blocked(state) else {}
    planning = data.get("planning", {})
    # Planning envelopes can outlive invalidated upstream nodes.  Never publish
    # their old nested wave while that wave is pending/recomputing.
    for key in ("wave1", "wave2", "industrial_wave1", "industrial_wave2", "survey", "survey_wave2"):
        if key not in data and statuses.get(key) == "completed" and isinstance(planning.get(key), dict):
            data[key] = planning[key]
    direction = _direction(state)
    prototype = _prototype(direction)
    inputs, mapping, conflicts = [], [], []

    def add_input(key, title, value, evidence_ids=None, gap="", usage_note=""):
        inputs.append({"id": f"input-{key}", "source_stage": key, "title": title,
                       "status": "available" if value else "missing", "observations": copy.deepcopy(value),
                       "evidence_ids": _ids(evidence_ids or []), "gap": "" if value else gap,
                       "usage_note": usage_note if value else "",
                       "source_kind": "research_snapshot", "classification": "RESEARCH_INPUT"})

    wave1, wave2 = data.get("wave1", {}), data.get("wave2", {})
    ranking = _rows(wave1.get("ranking"))
    add_input("wave1", "第一波品类观察与原选品依据", {"ranking": ranking, "recommendation": wave1.get("recommendation"),
              "selection_decision": copy.deepcopy(state.get("selection_decision", state.get("decision")))} if wave1 else {},
              gap="没有已完成的第一波结果；预设设计方向不等同于第一波优胜品类",
              usage_note="原候选和原选品分别记录；品类观察不证明预设设计最优")
    selected = state.get("selected")
    if selected and direction.get("product") and str(selected).strip() != direction["product"]:
        conflicts.append({"type": "selected_product_differs", "research_selected": selected,
                          "design_product": direction["product"], "status": "needs_confirmation",
                          "message": "原研究选品与预设设计产品不同。保留原选品，现有证据需核对对新设计的适用性。"})
    if prototype and prototype.get("name") != direction.get("culture_ip"):
        conflicts.append({"type": "prototype_name_differs", "status": "needs_confirmation",
                          "message": "文化 IP 名称与所选素材名称不同，请核对原型。"})
    if direction["status"] == "needs_direction":
        conflicts.append({"type": "direction_required", "status": "needs_input", "message": direction["basis"]})
    pains = _rows(wave2.get("pain_ranking"))
    add_input("wave2", "第二波痛点、样本人群与价格观察", {
        "pain_ranking": pains, "target_audience": wave2.get("target_audience"),
        "price_bands": wave2.get("price_bands", []), "recommended_band": wave2.get("recommended_band"),
        "concept": wave2.get("concept"), "caveats": wave2.get("caveats", [])} if wave2 else {}, wave2.get("evidence", []),
        "第二波尚无已完成材料；不展示旧痛点或旧价格结论",
        usage_note="这些观察来自原研究对象；价格观察不证明预设设计成本或回报")
    for pain in pains:
        label = pain.get("pain")
        if not isinstance(label, str) or not label.strip():
            continue
        refs = _ids(pain.get("evidence_ids"))
        mapping.append({"id": f"pain-{len(mapping)+1}", "source_stage": "wave2", "research_observation": label,
                        "statistics": {key: copy.deepcopy(pain[key]) for key in
                                       ("count", "comment_count", "content_count", "denominator", "share") if key in pain},
                        "original_quotes": copy.deepcopy(pain.get("representative_comments", [])),
                        "evidence_ids": refs, "design_requirement": f"围绕“{label}”提出并验证设计改进",
                        "verification_status": "pending", "classification": "DESIGN_HYPOTHESIS",
                        "support_status": "source_linked_observation" if refs else "missing_evidence_reference",
                        "gap": "需检验该观察是否适用于预设设计；未完成用户和制造验证"})
    for key in ("expectations_wave1", "expectations_wave2", "industrial_wave1", "industrial_wave2"):
        value = data.get(key, {})
        rows = _rows(value.get("rows"))
        add_input(key, "消费者期望" if key.startswith("expectations") else "工业流程与技术要求对照",
                  {"rows": rows, "source_register": value.get("source_register", []),
                   "limitations": value.get("limitations", [])} if value else {},
                  [eid for row in rows for eid in _ids(row.get("evidence_ids"))] +
                  [row["evidence_id"] for row in rows if isinstance(row.get("evidence_id"), str)],
                  "该节点尚无已完成材料，未作为设计支持",
                  usage_note="公开方法摘要不等于产品认证" if key.startswith("industrial") else
                             "消费者期望只反映已登记样本，向预设设计迁移仍需核对")
        for row in rows:
            refs = _ids(row.get("evidence_ids")) or _ids([row.get("evidence_id")])
            observation = row.get("need") or row.get("desired_outcome") or row.get("dimension")
            if not observation:
                continue
            mapping.append({"id": f"requirement-{len(mapping)+1}", "source_stage": key,
                            "research_observation": observation, "evidence_ids": refs,
                            "original_quotes": [row.get("original_text") or row.get("evidence_quote")] if
                            row.get("original_text") or row.get("evidence_quote") else [],
                            "design_requirement": row.get("technical_requirement") or row.get("desired_outcome") or observation,
                            "verification_status": "pending", "classification": "DESIGN_HYPOTHESIS",
                            "support_status": "source_linked_observation" if refs else "missing_evidence_reference",
                            "gap": "引用原节点建议，尚待本设计适用性、厂家工艺及样品验证"})
    for key in ("survey", "survey_wave2"):
        survey = data.get(key, {})
        source = survey.get("source") or {}
        add_input(key, "问卷原口径统计", {field: copy.deepcopy(survey[field]) for field in
                  ("status", "sample_size", "age_distribution", "occupation_distribution", "premium_distribution",
                   "category_preferences", "sampling_limitations", "source") if field in survey},
                  [source.get("evidence_id")], "该波问卷尚无已完成的适用材料",
                  usage_note="问卷编码未映射时保留编码；溢价意愿不换算成绝对售价")
    for key in ("cleaning_wave1", "cleaning"):
        retained = [row for row in _rows(data.get(key, {}).get("rows")) if row.get("keep") is True]
        preview = [{field: copy.deepcopy(row[field]) for field in
                    ("evidence_id", "original_text", "text", "platform", "source_url", "published_at",
                     "parent_title", "context_relevance") if field in row} for row in retained[:30]]
        add_input(key, "已保留评论原文预览", {"retained_count": len(retained), "preview": preview,
                  "preview_limit": 30} if key in data else {},
                  [row.get("evidence_id") for row in retained], "该波清洗尚无已完成材料",
                  usage_note="原文只做对照材料，不自动认定支持预设产品")
    for material in inputs:
        stage = material["source_stage"]
        material["target_steps"] = (["3.1", "3.2", "3.3"] if stage.startswith("industrial") else
                                    ["1.2", "2.2"] if stage.startswith("survey") or stage == "wave1" else
                                    ["1.2", "1.3", "2.2", "3.2"])
    for item in mapping:
        item["target_steps"] = (["3.1", "3.2", "3.3"] if item["source_stage"].startswith("industrial") else
                                ["1.2", "1.3", "2.2", "3.2"])
    prompt = ""
    if direction["status"] != "needs_direction":
        prompt = (f"以「{direction['culture_ip']}」为文化原型，设计{direction['style']}的{direction['product']}。"
                  "保留可识别的原型姿态与主要纹样，明确轮廓、比例、连接结构、材质与工艺。"
                  "材质和制造工艺需结合本次证据与设计要求；量产可行性留待验证。"
                  "生成主体完整、背景简洁的单品效果图，不添加虚构的销量、认证、团队意见或厂家反馈。")
        if direction.get("notes"):
            prompt += "补充设计要求：" + direction["notes"]
        if mapping:
            prompt += "\n研究中提出的设计核对项（属于待验证要求，不代表本方案已获得支持）：\n"
            prompt += "\n".join(
                f"- {str(item['design_requirement'])[:300]}（原来源 {item['source_stage']}；证据 "
                + "、".join(item["evidence_ids"][:4]) + "）" for item in mapping[:5])
        if selected and direction.get("product") != str(selected).strip():
            prompt += f"\n原研究对象为{str(selected)[:100]}；这些观察向当前产品的迁移适用性尚未验证，请保留文化原型并人工核对改进要求。"
    blocked = _blocked(state)
    availability = "requires_reconciliation" if blocked else "available" if wave2 else "partial" if wave1 else "waiting_research"
    synthetic = bool(state.get("synthetic") or any(value.get("synthetic") or value.get("mixed_synthetic_inputs")
                                                  for value in data.values()))
    return {"schema_version": SCHEMA_VERSION, "run_id": state.get("id"), "synthetic": synthetic,
            "availability": availability, "direction": direction, "prototype": prototype,
            "research_selected": selected, "research_inputs": inputs, "evidence_mapping": mapping, "conflicts": conflicts,
            "workflow": _workflow(direction, prototype is not None), "image_prompt": prompt,
            "input_footprints": [copy.deepcopy(item) for item in state.get("inputs", [])
                                 if isinstance(item, dict) and item.get("kind") == "design_direction"],
            "limitations": ["预设方案先于证据对照；研究原始结果、选品和分数未改写。",
                            "AI 设计建议不等于真人评审、厂家答复、实物生产或验证完成。",
                            "没有真实图像任务、人工意见和工艺记录时，后续节点保持待执行。"]}


def _registered_payload(state: dict, root: Path, stage: str) -> tuple[dict, dict]:
    artifacts = [row for row in state.get("artifacts", []) if row.get("stage") == stage]
    ids = {row.get("snapshot_id") for row in artifacts}
    if len(ids) != 1 or not re.fullmatch(r"[a-fA-F0-9]{32}", str(next(iter(ids), ""))):
        raise ValueError(f"设计衔接输入 {stage} 缺少唯一已登记快照")
    sid = next(iter(ids))
    json_items = [row for row in artifacts if row.get("media_type") == "application/json"]
    if len(json_items) != 1:
        raise ValueError(f"设计衔接输入 {stage} 缺少唯一结构化报告")
    artifact = json_items[0]
    path = Path(artifact.get("path", "")).resolve()
    history = (root / "history" / f"{stage}_{sid}.json").resolve()
    if not path.is_relative_to(root) or not history.is_relative_to(root / "history"):
        raise ValueError("设计衔接输入路径越出任务目录")
    try:
        content = path.read_bytes()
        if _digest(content) != artifact.get("sha256"):
            raise ValueError("设计衔接输入报告哈希不匹配")
        exported, snapshot = json.loads(content), json.loads(history.read_bytes())
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"设计衔接输入 {stage} 无法读取") from exc
    if (not isinstance(snapshot, dict) or not isinstance(exported, dict)
            or snapshot.get("stage") != stage or snapshot.get("snapshot_id") != sid
            or exported.get("stage") != stage or not isinstance(snapshot.get("payload"), dict)
            or snapshot["payload"] != exported.get("payload")
            or snapshot.get("rows") is not None and snapshot["rows"] != exported.get("rows")):
        raise ValueError("设计衔接输入登记与历史快照不一致")
    payload = snapshot["payload"]
    if payload.get("run_id") != state["id"] or payload.get("project_id") != state.get("project_id"):
        raise ValueError("设计衔接输入任务身份不匹配")
    if stage in {"wave2", "planning"} and payload.get("selected") != state.get("selected"):
        raise ValueError("设计衔接输入与当前研究选品不匹配")
    result = (state.get("results") or {}).get(stage)
    if isinstance(result, dict):
        matches_payload = all(payload.get(key) == value for key, value in result.items())
        validation = payload.get("validation", {})
        projection = ({**validation, **({"design_brief": payload["design_brief"]} if "design_brief" in payload else {})}
                      if stage == "planning" and isinstance(validation, dict)
                      else payload.get("summary", {}) if stage in {"cleaning_wave1", "cleaning"} else {})
        matches_summary = stage in {"planning", "cleaning_wave1", "cleaning"} and all(
            projection.get(key) == value for key, value in result.items())
        if not matches_payload and not matches_summary:
            raise ValueError("设计衔接输入与当前节点结果不一致")
    return payload, {"stage": stage, "snapshot_id": sid, "artifact_id": artifact.get("id"),
            "sha256": artifact["sha256"], "url": f"/api/v1/research/runs/{state['id']}/artifacts/{artifact.get('id')}"}


def _read_identity(state: dict) -> dict:
    # store.get returns an independent deserialized state. Equality is enough
    # for the second read; another full clone adds no isolation.
    return {key: state.get(key) for key in
            ("id", "project_id", "category", "category_scope", "selected", "stages", "results", "artifacts",
             "agent_dispatch", "status", "design_direction", "inputs")}


def get_design_brief(run_id: str) -> dict:
    """Read only completed, integrity-checked currently registered inputs."""
    uuid.UUID(run_id)
    state = store.get(run_id)
    statuses = _statuses(state)
    payloads, refs = {}, []
    if not _blocked(state):
        from .archive import resolve_run_path
        root = resolve_run_path(state, legacy_root=store.root_dir()).resolve()
        for key in _STAGES:
            if statuses.get(key) != "completed":
                continue
            registered = any(row.get("stage") == key for row in state.get("artifacts", []))
            # A completed node without published material is a visible gap,
            # never a reason to trust a leftover run.results value.
            if not registered:
                continue
            payloads[key], ref = _registered_payload(state, root, key)
            refs.append(ref)
    brief = build_design_brief(state, payloads)
    brief["source_register"] = refs
    source_by_stage = {item["stage"]: item for item in refs}
    for material in [*brief["research_inputs"], *brief["evidence_mapping"]]:
        if material["source_stage"] in source_by_stage:
            material["source_snapshot"] = copy.deepcopy(source_by_stage[material["source_stage"]])
    brief["revision"] = _digest(json.dumps({"direction": brief["direction"], "sources": refs},
                                          sort_keys=True, ensure_ascii=False).encode("utf-8"))
    if _read_identity(store.get(run_id)) != _read_identity(state):
        raise ValueError("设计衔接输入读取期间已变化，请刷新后重试")
    return brief


def _validate_direction(direction: dict) -> dict:
    if not isinstance(direction, dict) or set(direction).difference(_DIRECTION_KEYS):
        raise ValueError("设计方向字段无效")
    checked = {}
    for key in _DIRECTION_KEYS:
        value = direction.get(key, "")
        maximum = 4000 if key in {"notes", "original_text"} else 180
        if not isinstance(value, str) or len(value) > maximum:
            raise ValueError(f"设计方向 {key} 必须为不超过 {maximum} 字符的文字")
        checked[key] = value.strip()
    if any(not checked[key] for key in ("culture_ip", "product", "style")):
        raise ValueError("请填写文化 IP、产品和风格")
    return checked


def save_design_direction(run_id: str, direction: dict) -> dict:
    """Persist only operator design input and its original operation footprint."""
    checked = _validate_direction(direction)
    # Reject corrupt existing evidence before persisting a new operation.
    get_design_brief(run_id)
    state = store.get(run_id)
    from .archive import resolve_run_path
    root = resolve_run_path(state, legacy_root=store.root_dir()).resolve()
    input_id, now = uuid.uuid4().hex, store.utcnow()
    path = root / "inputs" / "design_direction" / f"{input_id}.json"
    record = {"schema_version": SCHEMA_VERSION, "run_id": run_id, "project_id": state.get("project_id"),
              "input_id": input_id, "actor": "user", "created_at": now,
              "original_input": copy.deepcopy(direction), "direction": checked,
              "operation": "propose_design_direction", "research_results_changed": False}
    store.write_json(path, record)
    footprint = {"id": input_id, "kind": "design_direction", "name": "设计方向原始输入.json", "path": str(path),
                 "sha256": _digest(path.read_bytes()), "created_at": now, "raw_evidence": True,
                 "source_kind": "user_operation", "platform": "用户设计输入"}
    def save(current):
        current["design_direction"] = {**checked, "origin": "user_proposed", "input_id": input_id, "saved_at": now}
        current.setdefault("inputs", []).append(copy.deepcopy(footprint))
        store.event(current, "已保存预设设计方向；研究选品、统计结果与评分保持原记录", input_id=input_id)
    store.mutate(run_id, save)
    return get_design_brief(run_id)

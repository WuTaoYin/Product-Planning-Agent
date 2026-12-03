"""Versioned research questionnaires and importable text, never fabricated answers."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
import uuid
from pathlib import Path

from . import store

SCHEMA_VERSION = "questionnaire_v1"
TYPES = {"single": "单选题", "multiple": "多选题", "scale": "量表题", "matrix": "矩阵题",
         "ranking": "排序题", "fill": "填空题", "text": "简答题"}
FIELDS = {"age", "occupation", "experience", "category_preferences", "pain_points", "purchase_factors",
          "premium", "absolute_price", "satisfaction", "priority", "suggestion", "other"}
_locks_guard = threading.Lock()
_locks: dict[str, threading.RLock] = {}
_TERMINAL = {"completed", "completed_with_gaps", "cancelled"}


def _lock(run_id):
    with _locks_guard:
        return _locks.setdefault(run_id, threading.RLock())


def _line(value, limit=500):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("问卷题干或选项格式无效")
    if any(character in value for character in ("\r", "\n", "\x00")):
        raise ValueError("问卷题干与每个选项须独占一行")
    return value.strip()


def _wave_field(base, wave):
    if wave not in (1, 2):
        raise ValueError("问卷波次只能是1或2")
    return base if wave == 1 else f"{base}_wave2"


def _wave_state(state, base, wave):
    return state.get(_wave_field(base, wave))


def _wave_settings(state, base, wave):
    return state.get("settings", {}).get(_wave_field(base, wave))


def is_enabled(state, wave=1):
    """Read the independent opt-in flag for a questionnaire wave."""
    return _wave_settings(state, "survey_enabled", wave) is not False


def allows_supplement(state, wave=1):
    """A completed product may adopt supplementary evidence in the same run."""
    dispatch = state.get("agent_dispatch") or {}
    return (wave == 2 and state.get("settings", {}).get("research_track") == "product"
            and state.get("status") in {"completed", "completed_with_gaps"}
            and not state.get("synthetic") and bool(state.get("selected"))
            and (state.get("category_scope") or {}).get("status") == "confirmed"
            and dispatch.get("status") not in {"queued", "running", "unknown"}
            and not dispatch.get("requires_reconciliation"))


def _wave_inputs(state, wave):
    kind = "survey" if wave == 1 else "survey_wave2"
    return [item for item in state.get("inputs", []) if item.get("kind") == kind]


def scope_hash(state, wave=1):
    scope = state.get("category_scope") or {}
    identity = {"category": state["category"], **{key: scope.get(key) for key in ("description", "geography", "exclusions")}}
    if wave == 2:
        selected = state.get("selected")
        if not selected:
            raise ValueError("请先确认具体产品，再生成第二波问卷")
        identity["wave"] = 2
        identity["selected"] = selected
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def normalize(raw):
    """Validate model/template structure before it becomes an import or codebook."""
    if not isinstance(raw, dict) or not isinstance(raw.get("questions"), list) or not 3 <= len(raw["questions"]) <= 40:
        raise ValueError("问卷应包含3到40道结构化题目")
    questions, ids, common_fields = [], set(), set()
    for index, value in enumerate(raw["questions"], 1):
        if not isinstance(value, dict) or value.get("type") not in TYPES:
            raise ValueError("问卷题型无效")
        qid = value.get("id") or f"q{index}"
        if not isinstance(qid, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,39}", qid) or qid in ids:
            raise ValueError("问卷题目ID须唯一")
        ids.add(qid)
        field = value.get("field", "other")
        if field not in FIELDS:
            raise ValueError("问卷统计字段无效")
        if field in {"age", "occupation", "premium", "category_preferences", "pain_points", "purchase_factors"}:
            if field in common_fields:
                raise ValueError("问卷基础统计字段重复")
            common_fields.add(field)
        kind = value["type"]
        if field in {"age", "occupation", "premium"} and kind != "single":
            raise ValueError("年龄、职业和溢价编码须对应单选题")
        if field in {"category_preferences", "pain_points", "purchase_factors"} and kind not in {"multiple", "single"}:
            raise ValueError("偏好、痛点和购买因素须对应选择题")
        question = {"id": qid, "title": _line(value.get("title")), "type": kind, "field": field}
        if kind not in {"text", "fill"}:
            options = value.get("options")
            if not isinstance(options, list) or not 2 <= len(options) <= 30:
                raise ValueError("选择题应包含2到30个选项")
            normalized, codes, labels = [], set(), set()
            for number, option in enumerate(options, 1):
                label = _line(option.get("label") if isinstance(option, dict) else option, 200)
                code = str(option.get("code", number)) if isinstance(option, dict) else str(number)
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", code) or code in codes or label in labels:
                    raise ValueError("问卷选项编码与内容须唯一")
                codes.add(code); labels.add(label)
                excluded = bool(re.search(r"不适用|未使用过|尚未发现|没有.*需求", label))
                if isinstance(option, dict) and "exclude_from_insights" in option:
                    if type(option["exclude_from_insights"]) is not bool:
                        raise ValueError("问卷选项统计标记须为布尔值")
                    excluded = option["exclude_from_insights"]
                normalized.append({"code": code, "label": label, "exclude_from_insights": excluded})
            question["options"] = normalized
        if kind == "matrix":
            rows = value.get("rows")
            if not isinstance(rows, list) or not 1 <= len(rows) <= 20:
                raise ValueError("矩阵题缺少评价对象")
            question["rows"] = [_line(row, 200) for row in rows]
            if len(set(question["rows"])) != len(question["rows"]):
                raise ValueError("矩阵题评价对象重复")
        questions.append(question)
    return {"questions": questions}


def render_txt(structure):
    blocks = []
    for number, question in enumerate(normalize(structure)["questions"], 1):
        lines = [f"{number}.{question['title']}[{TYPES[question['type']]}]"]
        if question["type"] == "matrix":
            lines.append(" ".join(option["label"] for option in question["options"]))
            lines.extend(question["rows"])
        else:
            lines.extend(option["label"] for option in question.get("options", []))
        blocks.append("\r\n".join(lines))
    return "\r\n\r\n".join(blocks) + "\r\n"


def _baseline(category, selected=None):
    subject = selected or category
    def q(qid, title, kind, field, options=None, rows=None):
        value = {"id": qid, "title": title, "type": kind, "field": field}
        if options is not None: value["options"] = options
        if rows is not None: value["rows"] = rows
        return value
    return {"questions": [
        q("q1", f"过去一年，您是否购买或使用过{subject}？", "single", "experience",
          ["购买并使用过", "使用过，但没有自己购买", "购买过但尚未使用", "没有购买或使用过"]),
        q("q2", f"您购买或考虑购买{subject}主要用于哪些场景？", "multiple", "category_preferences",
          ["个人日常使用", "学习或工作", "礼物赠送", "收藏或展示", "出行或旅行", "其他", "目前没有购买需求"]),
        q("q3", f"选择{subject}时，您主要关注哪些因素？", "multiple", "purchase_factors",
          ["功能与实用性", "外观设计", "产品品质", "价格", "使用便利性", "材质与耐用性", "品牌或文化元素", "其他"]),
        q("q4", f"在使用{subject}时，您遇到过哪些问题？未使用过请选择不适用。", "multiple", "pain_points",
          ["使用效果不符合预期", "不够耐用", "使用不方便", "设计选择相似", "价格偏高", "实物与宣传不一致", "尚未发现明显问题", "其他", "未使用过，不适用"]),
        q("q5", f"您对目前使用过的{subject}的整体体验如何？", "scale", "satisfaction",
          ["很不满意", "不满意", "一般", "满意", "很满意", "未使用过，不适用"]),
        q("q6", f"请评价您使用过的{subject}在以下方面的体验。未使用过可选不适用。", "matrix", "other",
          ["很不满意", "不满意", "一般", "满意", "很满意", "不适用"], ["功能表现", "使用便利", "品质与耐用性", "外观设计"]),
        q("q7", f"如考虑购买{subject}，您更希望优先改善哪些方面？请按优先程度排序。", "ranking", "priority",
          ["功能效果", "品质与耐用性", "使用便利", "外观设计", "价格"]),
        q("q8", f"对于能解决您实际问题的{subject}，相较同类普通商品您愿意额外支付多少？", "single", "premium",
          ["不接受额外溢价", "10%以内", "11%–20%", "21%–30%", "31%–50%", "50%以上", "视具体产品而定"]),
        q("q9", f"如果购买{subject}，您目前考虑的单件预算是多少元？可填写区间，没有预算可留空。", "fill", "absolute_price"),
        q("q10", "您的年龄范围是？", "single", "age", ["18岁及以下", "19–25岁", "26–30岁", "31–40岁", "41岁及以上", "不愿透露"]),
        q("q11", "您的主要职业或身份是？", "single", "occupation", ["在校学生", "企业职员", "专业技术人员", "个体经营或自由职业", "其他", "不愿透露"]),
        q("q12", f"对于{subject}，您还有哪些具体需求或改进建议？", "text", "suggestion"),
    ]}


def _create_structure(state, wave=1):
    from mvp.services import llm_client
    selected = state.get("selected") if wave == 2 else None
    baseline = _baseline(state["category"], selected)
    if selected == "毛绒玩偶" and state.get("settings", {}).get("research_track") == "product":
        by_field = {question["field"]: question for question in baseline["questions"]}
        by_field["category_preferences"]["options"] = ["收藏或展示", "随身携带或作挂件", "陪伴或把玩", "礼物赠送", "其他", "目前没有购买需求"]
        by_field["purchase_factors"]["options"] = ["造型与文化原型", "绒面和手感", "尺寸与重量", "缝线和耐用性", "清洗护理", "价格和配置", "其他"]
        by_field["pain_points"]["title"] = "购买或使用毛绒玩偶时，您实际遇到过哪些问题？没有相关经历请选择不适用。"
        by_field["pain_points"]["options"] = [
            "绒面手感或填充不合预期", "缝线、挂环或支撑不牢", "异味、清洗或干燥困难",
            "造型细节或文化原型难辨", "颜色与商品图有差异", "尺寸或重量不合适",
            "款式、配件或价格信息不清楚", "缺货或找不到购买入口", "包装或到货状态不合预期",
            "没有明显问题", "其他", "没有相关经历，不适用",
        ]
        by_field["other"]["rows"] = ["造型与配色", "绒面手感", "结构与耐用性", "清洗护理"]
        by_field["priority"]["options"] = ["造型的辨识度", "绒面手感", "结构与耐用性", "清洗护理", "尺寸与携带", "款式信息与购买便利"]
    if state.get("settings", {}).get("use_llm", True) and llm_client.check_configured():
        try:
            prompt = {"category": state["category"], "scope": state.get("category_scope", {}),
                      "wave": wave, "selected_product": selected,
                      "example_structure": baseline, "allowed_types": TYPES}
            focus = ("本问卷用于第二波已确认单品，必须围绕已选产品提出具体体验、使用场景、购买因素、痛点与改进需求，不要退化为泛品类问卷。"
                     if wave == 2 else "")
            raw = llm_client.chat_json(
                "你是本商品研究软件的消费者问卷设计助手。按已确认品类和研究范围设计10到16题中文中性问卷。"
                + focus +
                "只返回questions数组，每项含id/title/type/field，选择题options为code/label对象，矩阵题另有rows字符串数组。"
                "字段和题型参照输入示例。题目应具体结合该品类的功能、材质、使用场景与待验证需求，不虚构市场事实或答卷。"
                "年龄/职业/溢价使用单选；偏好/痛点/购买因素使用单选或多选且每个基础统计字段只出现一次。"
                "题干及选项内部不得换行，不附题号或方括号题型标签。未体验者须有不适用选项；绝对预算和相对溢价分开。",
                json.dumps(prompt, ensure_ascii=False), max_tokens=6500, temperature=0.2)
            return normalize(raw), "model_generated", None
        except (ValueError, RuntimeError):
            return normalize(baseline), "template_based", ("模型问卷生成暂不可用，已生成单品适配基础问卷，请预览后使用。" if wave == 2 else "模型问卷生成暂不可用，已生成品类适配基础问卷，请预览后使用。")
    return normalize(baseline), "template_based", ("已生成已选单品适配基础问卷，可预览后用于收集真实答卷。" if wave == 2 else "已生成品类适配基础问卷，可预览后用于收集真实答卷。")


def _book(state, structure, qid, version, wave=1):
    book = {"schema_version": SCHEMA_VERSION, "wave": wave,
            "category": state.get("selected") if wave == 2 else state["category"],
            "research_category": state["category"],
            "selected_product": state.get("selected") if wave == 2 else None, "scope_hash": scope_hash(state, wave),
            "questionnaire_id": qid, "questionnaire_version": version,
            "questions": copy.deepcopy(structure["questions"]), "columns": {}}
    for question in structure["questions"]:
        if question["field"] in {"age", "occupation", "premium"}:
            book[question["field"]] = {option["code"]: option["label"] for option in question.get("options", [])}
    return book


def status(run_id, wave=1):
    if wave not in (1, 2):
        raise ValueError("问卷波次只能是1或2")
    state = store.get(run_id)
    enabled = is_enabled(state, wave)
    if not enabled:
        return {"enabled": False, "status": "disabled",
                **({"wave": 2, "selected_product": state.get("selected")} if wave == 2 else {})}
    if wave == 2 and not state.get("selected"):
        return {"enabled": True, "status": "awaiting_selection", "wave": 2}
    current = copy.deepcopy(_wave_state(state, "questionnaire", wave) or {})
    if not current:
        status = "awaiting_scope" if wave == 1 and state.get("category_scope", {}).get("status") == "pending" else "not_generated"
        return {"enabled": True, "status": status, "wave": wave,
                **({"selected_product": state.get("selected")} if wave == 2 else {})}
    current["enabled"] = True
    current["wave"] = wave
    current["scope_current"] = current.get("scope_hash") == scope_hash(state, wave)
    if wave == 2:
        current["selected_product"] = state.get("selected")
    return current


def generate(run_id, refresh=False, wave=1):
    if wave not in (1, 2):
        raise ValueError("问卷波次只能是1或2")
    with _lock(run_id):
        state = store.get(run_id)
        if not is_enabled(state, wave):
            raise ValueError(f"请先开启第{wave}波消费者问卷")
        if state.get("status") in _TERMINAL and not allows_supplement(state, wave):
            raise ValueError("已结束研究保留原问卷版本，请在新研究中生成")
        if wave == 1 and state.get("category_scope", {}).get("status") == "pending":
            raise ValueError("请先确认本次研究品类与范围，再生成问卷")
        if wave == 2 and not state.get("selected"):
            raise ValueError("请先确认具体产品，再生成第二波问卷")
        current = _wave_state(state, "questionnaire", wave) or {}
        source_key = _wave_field("survey_source", wave)
        path_key = _wave_field("survey_path", wave)
        codebook_key = _wave_field("survey_codebook", wave)
        input_kind = "survey" if wave == 1 else "survey_wave2"
        if (refresh or not current) and (state.get(source_key) or state.get(path_key) or
                        any(item.get("kind") == input_kind for item in state.get("inputs", []))):
            raise ValueError("本次研究已采用问卷结果，请在新研究中生成新版问卷")
        identity = scope_hash(state, wave)
        if current.get("scope_hash") == identity and not refresh:
            path = Path(current.get("txt_path", ""))
            if path.is_file() and path.resolve().is_relative_to(store.run_dir(run_id).resolve()):
                return status(run_id, wave)
        version = int(current.get("version", 0)) + 1
        qid = current.get("id") or uuid.uuid4().hex
        structure, method, notice = _create_structure(state, wave)
        wave_directory = store.run_dir(run_id) / "questionnaire"
        if wave == 2:
            wave_directory = wave_directory / "wave2"
        directory = wave_directory / f"v{version:03d}_{uuid.uuid4().hex[:8]}"
        directory.mkdir(parents=True)
        txt_path = directory / "问卷导入.txt"
        txt_path.write_bytes(render_txt(structure).encode("utf-8"))
        book = _book(state, structure, qid, version, wave)
        store.write_json(directory / "问卷结构.json", {**structure, "category": state["category"],
                                                           "selected_product": state.get("selected") if wave == 2 else None,
                                                           "wave": wave, "scope_hash": identity})
        store.write_json(directory / "codebook.json", book)
        metadata = {"id": qid, "version": version, "scope_hash": identity,
                    "category": state.get("selected") if wave == 2 else state["category"],
                    "research_category": state["category"],
                    "status": "awaiting_responses", "generated_at": store.utcnow(), "generation_method": method,
                    "question_count": len(structure["questions"]), "questions": structure["questions"], "notice": notice,
                    "txt_path": str(txt_path), "txt_sha256": hashlib.sha256(txt_path.read_bytes()).hexdigest(),
                    "structure_path": str(directory / "问卷结构.json"), "codebook_path": str(directory / "codebook.json"),
                    "wave": wave, "txt_download_href": f"/api/v1/research/runs/{run_id}/questionnaire/download"
                    + ("?wave=2" if wave == 2 else "")}
        if wave == 2:
            metadata["selected_product"] = state["selected"]
        def save(value):
            if scope_hash(value, wave) != identity or not is_enabled(value, wave):
                raise ValueError("研究范围或问卷设置已改变，请重新生成")
            if value.get("status") in _TERMINAL and not allows_supplement(value, wave):
                raise ValueError("研究已结束，无法保存新问卷")
            current_value = _wave_state(value, "questionnaire", wave) or {}
            if (refresh or not current_value) and (value.get(source_key) or value.get(path_key) or
                            any(item.get("kind") == input_kind for item in value.get("inputs", []))):
                raise ValueError("本次研究已采用问卷结果，请在新研究中生成新版问卷")
            if current_value:
                value.setdefault(_wave_field("questionnaire_history", wave), []).append(copy.deepcopy(current_value))
            value[_wave_field("questionnaire", wave)] = metadata
            label = "单品" if wave == 2 and value["settings"].get("research_track") == "product" else f"第{wave}波"
            store.event(value, f"{label}消费者问卷第{version}版已生成，等待真实答卷",
                        stage="survey" if wave == 1 else "survey_wave2")
        try:
            store.mutate(run_id, save)
        except Exception:
            for name in ("问卷导入.txt", "问卷结构.json", "codebook.json"):
                (directory / name).unlink(missing_ok=True)
            directory.rmdir()
            raise
        return status(run_id, wave)


def codebook(run_id, wave=1):
    if wave not in (1, 2):
        raise ValueError("问卷波次只能是1或2")
    state = store.get(run_id)
    current = _wave_state(state, "questionnaire", wave) or {}
    if not current:
        return copy.deepcopy(state.get("settings", {}).get(_wave_field("survey_codebook", wave)) or {})
    path = Path(current.get("codebook_path", ""))
    if not path.is_file() or not path.resolve().is_relative_to(store.run_dir(run_id).resolve()):
        raise ValueError("问卷编码表不可读取，请重新生成问卷")
    return json.loads(path.read_text("utf-8"))

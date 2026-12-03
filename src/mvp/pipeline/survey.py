"""Fixed-format questionnaire statistics; no LLM inference of respondent ages.

The supplied Wenjuanxing workbook has a formatted million-row tail. We read only
actual XML cell values instead of trusting Excel's worksheet dimensions. Personal
IP/source fields are deliberately excluded from downstream model inputs.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import random
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
AGE_CODES = {"1": "18岁及以下", "2": "19–25岁", "3": "26–30岁", "4": "31–40岁", "5": "41岁及以上"}
PREMIUM_CODES = {"1": "不接受额外溢价", "2": "10%以内", "3": "11%–20%", "4": "21%–30%",
                 "5": "31%–50%", "6": "50%以上", "7": "视具体产品而定"}
CATEGORY_COLUMNS = {"BL": "服饰类", "BM": "包袋类", "BN": "挂件配饰类", "BO": "家居生活类",
                    "BP": "文具办公类", "BQ": "玩偶/IP衍生类", "BR": "数码周边类", "BS": "其他"}
PAIN_COLUMNS = {"AL": "价格偏高", "AM": "不实用", "AN": "同质化严重", "AO": "文化特色不突出",
                "AP": "日常生活用不到", "AQ": "外观不好看", "AR": "缺乏设计感", "AS": "品质差",
                "AT": "实物与宣传不一致", "AU": "不符合年轻人审美", "AV": "尚未发现明显问题", "AW": "其他"}
FACTOR_COLUMNS = {"AY": "外观颜值", "AZ": "文化特色", "BA": "实用性", "BB": "产品品质", "BC": "价格",
                  "BD": "性价比", "BE": "符合个人兴趣", "BF": "适合礼赠", "BG": "新颖有趣",
                  "BH": "情绪价值", "BI": "IP/品牌知名度", "BJ": "其他"}


def _code(value):
    if value is None:
        return None
    value = str(value).strip()
    if not value:
        return None
    try:
        number = float(value)
        return str(int(number)) if number.is_integer() else value
    except ValueError:
        return value


def _read_xlsx(path: Path, sheet_name=None) -> tuple[dict, list[dict]]:
    with ZipFile(path) as archive:
        if sum(i.file_size for i in archive.infolist()) > 512 * 1024 * 1024:
            raise ValueError("Questionnaire workbook exceeds 512 MB uncompressed limit")
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            strings = ["".join(node.itertext()) for node in root]
        sheets = sorted(name for name in archive.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name))
        if not sheets:
            raise ValueError("Workbook contains no worksheets")
        if sheet_name:
            relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
            targets = {item.get("Id"): item.get("Target", "") for item in relationships}
            workbook = ET.fromstring(archive.read("xl/workbook.xml"))
            selected = None
            for item in workbook.findall("m:sheets/m:sheet", NS):
                if item.get("name") == sheet_name:
                    target = targets.get(item.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"), "")
                    selected = target.lstrip("/") if target.startswith("/") else "xl/" + target
                    break
            if selected not in sheets:
                raise ValueError("所选问卷工作表不存在")
            sheets = [selected]
        # Select the first worksheet containing answers; ignore formatted blanks.
        for name in sheets:
            rows = []
            with archive.open(name) as stream:
                for _, node in ET.iterparse(stream, events=("end",)):
                    if node.tag != "{" + NS["m"] + "}row":
                        continue
                    values = {}
                    for cell in node:
                        column = re.sub(r"\d", "", cell.get("r", ""))
                        kind, value = cell.get("t"), cell.find("m:v", NS)
                        if kind == "inlineStr":
                            text = "".join(cell.find("m:is", NS).itertext()) if cell.find("m:is", NS) is not None else ""
                        elif value is not None and value.text is not None:
                            text = strings[int(value.text)] if kind == "s" else value.text
                        else:
                            text = ""
                        if text != "":
                            values[column] = text
                    if values:
                        rows.append(values)
                    node.clear()
                    if len(rows) > 200_001:
                        raise ValueError("Questionnaire exceeds 200,000 answers")
            if len(rows) >= 2:
                return rows[0], rows[1:]
            if sheet_name:
                return (rows[0], []) if rows else ({}, [])
    return {}, []


def _distribution(rows, key, labels=None):
    counts = Counter(str(row[key]) for row in rows if row.get("statistical_inclusion") is not False and row.get(key) is not None)
    total = sum(counts.values())
    return [{"code": code, "label": (labels or {}).get(code, code), "count": count,
             "share": round(count / total, 6) if total else None, "denominator": total,
             "mapped": code in labels if labels is not None else True}
            for code, count in sorted(counts.items(), key=lambda p: p[0])]


def _aggregate(rows: list[dict], category: str, source: dict, synthetic: bool, age_labels=None, occupation_labels=None):
    eligible = [row for row in rows if row.get("statistical_inclusion") is not False]
    count = len(eligible)
    preferences = Counter(pref for row in eligible for pref in row.get("category_preferences", []))
    pains = Counter(pain for row in eligible for pain in row.get("pain_points", []))
    factors = Counter(factor for row in eligible for factor in row.get("purchase_factors", []))
    def multi(counter):
        return [{"category": label, "label": label, "count": n, "share": round(n / count, 6),
                 "denominator": count} for label, n in counter.most_common()] if count else []
    warnings = []
    if any(row.get("occupation_code") and row.get("occupation_code") not in (occupation_labels or {}) for row in eligible):
        warnings.append("职业选项标签尚无可信编码表；只展示原始代码，禁止将代码 1 推断为学生。")
    if synthetic:
        warnings.append("合成回测数据，仅验证流程，不属于真实市场证据；不得与真实样本合并。")
    return {"status": "ready" if eligible else "missing", "category": category, "rows": rows,
            "input_row_count": len(rows), "excluded_row_count": len(rows) - count,
            "sample_size": count, "age_distribution": _distribution(rows, "age_code", age_labels),
            "occupation_distribution": _distribution(rows, "occupation_code", occupation_labels or {}),
            "category_preferences": multi(preferences), "pain_points": multi(pains), "purchase_factors": multi(factors),
            "premium_distribution": _distribution(rows, "premium_code", PREMIUM_CODES),
            "source": source, "synthetic": synthetic, "warnings": warnings,
            "premium_semantics": "相对同类普通商品的额外溢价意愿，不是商品绝对售价。",
            "method": "fixed_script_v1", "age_mapping_basis": "用户提供问卷选项截图" if age_labels == AGE_CODES else "显式编码表/样本标签",
            "sampling_limitations": "便利样本；样本年龄集中不等于整个市场年龄分布；多选题比例合计可超过100%。"}


def _review_respondent_identity(rows):
    """Only explicit response IDs can join rows; retain every source row."""
    groups = {}
    for row in rows:
        row.update(statistical_inclusion=True, statistical_status="included")
        if row.get("respondent_id") is not None:
            groups.setdefault(row["respondent_id"], []).append(row)
    duplicates, conflicts, audit = 0, 0, []
    for respondent, values in groups.items():
        if len(values) < 2:
            continue
        identical = len({value["source_answer_fingerprint"] for value in values}) == 1
        if identical:
            for row in values[1:]:
                row.update(statistical_inclusion=False, statistical_status="duplicate_response_excluded",
                           duplicate_of=values[0]["evidence_id"])
            duplicates += len(values) - 1
            status = "duplicate_response_excluded"
        else:
            for row in values:
                row.update(statistical_inclusion=False, statistical_status="conflicting_response_id_pending")
            conflicts += len(values)
            status = "conflicting_response_id_pending"
        audit.append({"respondent_id": respondent, "status": status,
                      "evidence_ids": [value["evidence_id"] for value in values],
                      "record_count": len(values)})
    return {"status": "needs_review" if conflicts else "completed",
            "policy": "explicit_response_id_exact_payload_only; mismatches_pending; no_answer_text_deduplication",
            "input_row_count": len(rows), "included_sample_size": sum(row["statistical_inclusion"] for row in rows),
            "duplicate_excluded_count": duplicates, "conflicting_id_excluded_count": conflicts,
            "identity_missing_count": sum(row.get("respondent_id") is None for row in rows), "groups": audit}


def load_survey(path, category, codebook=None, synthetic=False) -> dict:
    """Load actual workbook or canonical CSV/JSON; unrelated category needs matching survey.

    Optional codebook: {category, age:{code:label}, occupation:{code:label},
    premium:{code:label}, columns:{age:'H', occupation:'I', premium:'BK'}}.
    Known age/premium mappings apply only to the supplied 文创 schema. An
    explicit codebook can map its answers but cannot replace its known theme.
    """
    category, codebook = str(category).strip(), codebook or {}
    if not path:
        return generate_synthetic_survey(category) if synthetic else _empty(category, "missing", "未提供问卷路径")
    file = Path(path)
    if not file.is_file():
        return _empty(category, "missing", "问卷文件不存在", str(file))
    data_category = codebook.get("category")
    header, data, canonical = {}, [], False
    if file.suffix.lower() == ".xlsx":
        header, data = _read_xlsx(file, codebook.get("sheet_name"))
        known_schema = ("文创" in " ".join(map(str, header.values())) and "年龄" in header.get("H", "")
                        and ("溢价" in header.get("BK", "") or "多支付" in header.get("BK", "")))
        if known_schema:
            if data_category and data_category != "文创":
                result = _empty(category, "not_applicable",
                    f"已识别问卷主题为文创，与编码表主题{data_category}冲突；编码表不能改写原问卷适用范围", str(file))
                result.update(available_category="文创", declared_category=data_category)
                return result
            data_category = "文创"
    elif file.suffix.lower() in (".csv", ".tsv"):
        content = file.read_bytes()
        try:
            decoded = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                decoded = content.decode("gb18030")
            except UnicodeDecodeError as error:
                raise ValueError("问卷文本编码无法识别，请另存为UTF-8 CSV") from error
        data = list(csv.DictReader(io.StringIO(decoded, newline=""), delimiter="\t" if file.suffix.lower() == ".tsv" else ","))
        canonical, known_schema = True, False
    elif file.suffix.lower() == ".json":
        parsed = json.loads(file.read_text(encoding="utf-8-sig"))
        data = parsed if isinstance(parsed, list) else parsed.get("rows", [])
        data_category = data_category or (parsed.get("category") if isinstance(parsed, dict) else None)
        if isinstance(parsed, dict) and parsed.get("synthetic") and not synthetic:
            raise ValueError("合成问卷禁止作为真实问卷加载；必须使用 backtest 模式")
        canonical, known_schema = True, False
    else:
        raise ValueError("问卷仅支持 .xlsx/.csv/.tsv/.json")
    if data_category and data_category != category and not (data_category == "文创" and "文创" in category):
        result = _empty(category, "not_applicable", f"现有问卷主题为{data_category}，需要{category}匹配问卷", str(file))
        result["available_category"] = data_category
        return result
    if not data_category:
        return _empty(category, "not_applicable", "问卷主题与编码表未声明；需提供 codebook.category 确认适用性", str(file))
    if codebook.get("schema_version") == "questionnaire_v1":
        return _load_generated(file, category, codebook, header, data, bool(synthetic))
    age_labels = {str(k): v for k, v in codebook.get("age", AGE_CODES if known_schema else {}).items()}
    occupation_labels = {str(k): v for k, v in codebook.get("occupation", {}).items()}
    columns = {"age": "H", "occupation": "I", "premium": "BK", **codebook.get("columns", {})}
    id_column = columns.get("id")
    if not canonical and not id_column and re.search(r"序号|答卷编号|答卷.?id|response.?id|respondent.?id", str(header.get("A") or ""), re.I):
        id_column = "A"
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    source = {"path": str(file.resolve()), "sha256": digest, "type": "synthetic_survey" if synthetic else "user_questionnaire",
              "category": data_category, "evidence_id": "survey:" + digest[:16]}
    rows = []
    for index, item in enumerate(data, 1):
        if not isinstance(item, dict):
            raise ValueError("问卷行必须是对象")
        if item.get("synthetic") and not synthetic:
            raise ValueError("合成问卷行不得进入真实分析")
        age = _code(item.get("age_code") if canonical else item.get(columns["age"]))
        occupation = _code(item.get("occupation_code") if canonical else item.get(columns["occupation"]))
        premium = _code(item.get("premium_code") if canonical else item.get(columns["premium"]))
        def selected(mapping, key):
            value = item.get(key, []) if canonical else [label for col, label in mapping.items() if _code(item.get(col)) == "1"]
            if isinstance(value, str):
                value = [v.strip() for v in value.split("|") if v.strip()]
            return list(dict.fromkeys(str(v) for v in value)) if isinstance(value, list) else []
        explicit_id = item.get("id") if canonical else item.get(id_column) if id_column else None
        respondent_id = str(explicit_id).strip() if explicit_id is not None and not isinstance(explicit_id, (bool, list, dict)) else None
        if respondent_id is not None and respondent_id.casefold() in {"", "none", "null", "nan", "unknown", "unspecified", "未知", "未提供"}:
            respondent_id = None
        answer_fingerprint = hashlib.sha256(json.dumps(item, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        rows.append({"id": respondent_id if respondent_id is not None else str(index), "evidence_id": source["evidence_id"] + f":{index}",
                     "respondent_id": respondent_id, "identity_basis": "explicit_response_id" if respondent_id is not None else "source_row_only",
                     "source_answer_fingerprint": answer_fingerprint,
                     "age_code": age, "age_range": age_labels.get(age) or item.get("age_range"),
                     "occupation_code": occupation, "occupation": occupation_labels.get(occupation),
                     "premium_code": premium, "premium": PREMIUM_CODES.get(premium),
                     "category_preferences": selected(CATEGORY_COLUMNS, "category_preferences"),
                     "pain_points": selected(PAIN_COLUMNS, "pain_points"), "purchase_factors": selected(FACTOR_COLUMNS, "purchase_factors"),
                     "synthetic": bool(synthetic), "platform": "问卷星/用户问卷", "source_url": None,
                     "collected_at": item.get("collected_at") if canonical else item.get("B")})
    identity_audit = _review_respondent_identity(rows)
    result = _aggregate(rows, category, source, bool(synthetic), age_labels, occupation_labels)
    result["respondent_identity_audit"] = identity_audit
    if identity_audit["duplicate_excluded_count"]:
        result["warnings"].append(f"按明确答卷ID排除{identity_audit['duplicate_excluded_count']}条完全重复记录；全部原记录仍保留。")
    if identity_audit["conflicting_id_excluded_count"]:
        result["warnings"].append(f"{identity_audit['conflicting_id_excluded_count']}条答卷存在同ID不同内容，保留待核且不纳入确定性样本和比例分母。")
        if not result["sample_size"]:
            result["status"] = "needs_review"
    if codebook.get("premium"):
        labels = {str(k): v for k, v in codebook["premium"].items()}
        for row in rows:
            row["premium"] = labels.get(row["premium_code"])
        result["premium_distribution"] = _distribution(rows, "premium_code", labels)
    return result


def _heading(value):
    value = str(value or "").strip().casefold()
    value = re.sub(r"^\s*(?:q\s*)?\d+\s*[.、:：)）\]\-]\s*", "", value)
    value = re.sub(r"[\[【](?:单选题|多选题|量表题|矩阵题|排序题|填空题|简答题)[\]】]", "", value)
    return re.sub(r"\s+", "", value).rstrip("?？。")


def match_columns(header, codebook):
    """Match exact normalized question titles/IDs; ambiguous columns need selection."""
    explicit = codebook.get("columns") or {}
    normalized = {}
    for column, title in header.items():
        normalized.setdefault(_heading(title), []).append(column)
    matches, missing, ambiguous = {}, [], []
    for question in codebook.get("questions", []):
        qid = question["id"]
        chosen = explicit.get(qid, explicit.get(question.get("field")))
        if chosen:
            values = list(chosen.values()) if isinstance(chosen, dict) else chosen if isinstance(chosen, list) else [chosen]
            valid = all(isinstance(value, str) and (value in header or value in header.values()) for value in values)
            if valid:
                def resolve(value):
                    return value if value in header else next(column for column, label in header.items() if label == value)
                matches[qid] = ({key: resolve(value) for key, value in chosen.items()} if isinstance(chosen, dict)
                                else [resolve(value) for value in chosen] if isinstance(chosen, list) else resolve(chosen))
            else:
                missing.append(qid)
            continue
        if codebook.get("strict_columns"):
            missing.append(qid)
            continue
        candidates = list(dict.fromkeys(normalized.get(_heading(question["title"]), []) + normalized.get(_heading(qid), [])))
        if len(candidates) == 1:
            matches[qid] = candidates[0]
        elif len(candidates) > 1:
            ambiguous.append(qid)
        else:
            # Matrix exports often expand one question into one column per row.
            matrix = {}
            if question.get("type") == "matrix":
                for row in question.get("rows", []):
                    options = [column for column, title in header.items()
                               if _heading(question["title"]) in _heading(title) and _heading(row) in _heading(title)]
                    if len(options) == 1:
                        matrix[row] = options[0]
                if len(matrix) == len(question.get("rows", [])) and matrix:
                    matches[qid] = matrix
                    continue
            missing.append(qid)
    return {"columns": matches, "missing_question_ids": missing, "ambiguous_question_ids": ambiguous}


def _option_codes(value, question):
    options = question.get("options", [])
    by_code = {str(option["code"]): option["label"] for option in options}
    by_label = {option["label"]: str(option["code"]) for option in options}
    if value is None or value == "":
        return [], []
    raw = value if isinstance(value, list) else [value]
    if question["type"] == "multiple" and not isinstance(value, list):
        text = str(value).strip()
        raw = re.split(r"[|┋;；\n]+", text)
        if len(raw) == 1 and text not in by_label:
            raw = re.split(r"[,，、]+", text)
    codes, unknown = [], []
    for part in raw:
        text = str(part).strip()
        code = _code(text)
        if code in by_code:
            codes.append(code)
        elif text in by_label:
            codes.append(by_label[text])
        else:
            unprefixed = re.sub(r"^[A-Za-z]\s*[.、:：)）]\s*", "", text)
            if unprefixed in by_label:
                codes.append(by_label[unprefixed])
            elif text:
                unknown.append(text)
    if question["type"] != "multiple" and len(codes) > 1:
        return [], [str(value)]
    return list(dict.fromkeys(codes)), unknown


def _load_generated(file, category, codebook, header, data, synthetic):
    questions = codebook.get("questions")
    if not isinstance(questions, list) or not questions:
        raise ValueError("问卷编码表缺少题目结构")
    if not header and data:
        header = {key: key for row in data if isinstance(row, dict) for key in row}
    matching = match_columns(header, codebook)
    if matching["ambiguous_question_ids"]:
        raise ValueError("问卷存在同名题目列，请先确认列映射：" + "、".join(matching["ambiguous_question_ids"]))
    if not matching["columns"]:
        raise ValueError("未匹配到当前问卷题目，请确认所选工作表及题目列映射")
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    source = {"path": str(file.resolve()), "sha256": digest, "type": "user_questionnaire", "category": category,
              "evidence_id": "survey:" + digest[:16], "sheet_name": codebook.get("sheet_name"),
              "questionnaire_id": codebook.get("questionnaire_id"),
              "questionnaire_version": codebook.get("questionnaire_version"), "column_mapping": matching["columns"]}
    id_column = (codebook.get("columns") or {}).get("id")
    if not id_column:
        ids = [column for column, title in header.items() if re.fullmatch(r"序号|答卷编号|答卷.?id|response.?id|respondent.?id|id", str(title).strip(), re.I)]
        id_column = ids[0] if len(ids) == 1 else None
    rows = []
    for index, item in enumerate(data, 1):
        if not isinstance(item, dict):
            raise ValueError("问卷行必须是对象")
        if item.get("synthetic") and not synthetic:
            raise ValueError("合成问卷行不得进入真实分析")
        answers, answer_values, unknown = {}, {}, {}
        row = {"age_code": None, "age_range": None, "occupation_code": None, "occupation": None,
               "premium_code": None, "premium": None, "category_preferences": [], "pain_points": [], "purchase_factors": []}
        for question in questions:
            qid, kind, field = question["id"], question["type"], question.get("field", "other")
            column = matching["columns"].get(qid)
            if column is None:
                continue
            value = ({label: item.get(col) for label, col in column.items()} if isinstance(column, dict)
                     else [item.get(col) for col in column] if isinstance(column, list) else item.get(column))
            answers[qid] = value
            if kind in {"single", "multiple", "scale"}:
                codes, invalid = _option_codes(value, question)
                answer_values[qid] = codes
                if invalid: unknown[qid] = invalid
                labels = {str(option["code"]): option["label"] for option in question.get("options", [])}
                if field in {"age", "occupation", "premium"}:
                    row[field + "_code"] = codes[0] if codes else None
                    row[{"age": "age_range", "occupation": "occupation", "premium": "premium"}[field]] = labels.get(codes[0]) if codes else None
                elif field in {"category_preferences", "pain_points", "purchase_factors"}:
                    excluded = {str(option["code"]) for option in question.get("options", []) if option.get("exclude_from_insights")}
                    row[field] = [labels[code] for code in codes if code not in excluded]
            else:
                # Text, budget, matrix and ranked answers keep their own shape.
                answer_values[qid] = value
        if not any(value not in (None, "", [], {}) for value in answers.values()):
            continue
        explicit_id = item.get(id_column) if id_column else None
        respondent = str(explicit_id).strip() if explicit_id is not None and not isinstance(explicit_id, (bool, list, dict)) else None
        if respondent and respondent.casefold() in {"none", "null", "nan", "unknown", "未提供", "未知"}:
            respondent = None
        row.update(id=respondent or str(index), evidence_id=source["evidence_id"] + f":{index}", respondent_id=respondent or None,
                   identity_basis="explicit_response_id" if respondent else "source_row_only",
                   source_answer_fingerprint=hashlib.sha256(json.dumps(answers, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest(),
                   answers=answers, answer_values=answer_values, unmapped_answers=unknown,
                   synthetic=synthetic, platform="问卷星/用户问卷", source_url=None, collected_at=None)
        rows.append(row)
    audit = _review_respondent_identity(rows)
    age_labels, occupation_labels, premium_labels = {}, {}, {}
    for question in questions:
        labels = {str(option["code"]): option["label"] for option in question.get("options", [])}
        if question.get("field") == "age": age_labels = labels
        if question.get("field") == "occupation": occupation_labels = labels
        if question.get("field") == "premium": premium_labels = labels
    result = _aggregate(rows, category, source, synthetic, age_labels, occupation_labels)
    result.update(method="questionnaire_codebook_v1", questionnaire_id=codebook.get("questionnaire_id"),
                  questionnaire_version=codebook.get("questionnaire_version"), column_matching=matching,
                  respondent_identity_audit=audit, premium_distribution=_distribution(rows, "premium_code", premium_labels))
    statistics = []
    eligible = [row for row in rows if row.get("statistical_inclusion") is not False]
    for question in questions:
        qid, kind = question["id"], question["type"]
        values = [row["answer_values"][qid] for row in eligible if qid in row["answer_values"]
                  and row["answer_values"][qid] not in (None, "", [], {})]
        statistic = {"question_id": qid, "title": question["title"], "type": kind, "field": question.get("field"),
                     "answered_count": len(values), "missing_count": len(eligible) - len(values)}
        if kind in {"single", "multiple", "scale"}:
            counts = Counter(code for value in values for code in value)
            statistic["distribution"] = [{**option, "count": counts[str(option["code"])], "denominator": len(values),
                                           "share": counts[str(option["code"])] / len(values) if values else None}
                                          for option in question.get("options", [])]
            if question.get("field") in {"category_preferences", "pain_points", "purchase_factors"}:
                result[question["field"]] = [{"category": option["label"], "label": option["label"],
                    "count": option["count"], "share": option["share"], "denominator": option["denominator"]}
                    for option in statistic["distribution"] if option["count"] and not option.get("exclude_from_insights")]
        else:
            statistic["responses"] = [{"evidence_id": row["evidence_id"], "value": row["answer_values"][qid]}
                                      for row in eligible if qid in row["answer_values"]]
        statistics.append(statistic)
    result["question_statistics"] = statistics
    if matching["missing_question_ids"]:
        result["warnings"].append("部分题目没有匹配结果列，未参与统计：" + "、".join(matching["missing_question_ids"]))
    if any(row["unmapped_answers"] for row in rows):
        result["warnings"].append("存在无法按本版选项映射的回答；已保留原回答，并从对应题目的有效编码分母中排除。")
    if audit["duplicate_excluded_count"]:
        result["warnings"].append(f"按明确答卷ID排除{audit['duplicate_excluded_count']}条完全重复记录，原记录仍保留。")
    if audit["conflicting_id_excluded_count"]:
        result["warnings"].append("同一答卷ID存在不同内容，已保留待核并排除相应统计。")
        if not result["sample_size"]: result["status"] = "needs_review"
    return result


def _empty(category, status, message, path=None):
    result = _aggregate([], category, {"path": path}, False, {}, {})
    result.update(status=status, message=message)
    return result


def generate_synthetic_survey(category, count=120) -> dict:
    """Reproducible fixtures for backtesting, never inferred real questionnaire data."""
    count = max(1, min(int(count), 10_000))
    rng = random.Random(int(hashlib.sha256(str(category).encode()).hexdigest()[:12], 16))
    preferences = ["笔记本", "中性笔", "笔袋", "便利贴", "文件夹"] if "文具" in category else ["帆布包", "徽章", "冰箱贴", "笔记本", "钥匙扣"]
    rows = []
    for index in range(count):
        age = rng.choices(list(AGE_CODES), weights=[12, 45, 23, 15, 5])[0]
        occupation = str(rng.randint(1, 5))
        premium = rng.choices(list(PREMIUM_CODES), weights=[20, 30, 15, 10, 5, 2, 18])[0]
        rows.append({"id": f"synthetic-{index + 1}", "evidence_id": f"synthetic:survey:{category}:{index + 1}",
                     "age_code": age, "age_range": AGE_CODES[age], "occupation_code": occupation,
                     "occupation": "合成职业" + occupation, "premium_code": premium, "premium": PREMIUM_CODES[premium],
                     "category_preferences": rng.sample(preferences, rng.randint(1, 3)),
                     "pain_points": rng.sample(["同质化严重", "品质差", "不实用", "价格偏高"], rng.randint(0, 2)),
                     "purchase_factors": rng.sample(["实用性", "外观颜值", "产品品质", "价格"], 2),
                     "synthetic": True, "platform": "synthetic_backtest", "source_url": None,
                     "collected_at": "2026-11-09T00:00:00+00:00"})
    return _aggregate(rows, category, {"type": "synthetic_backtest", "generator": "seeded_fixture_v1",
                      "evidence_id": f"synthetic:survey:{category}"}, True, AGE_CODES,
                      {str(i): "合成职业" + str(i) for i in range(1, 6)})

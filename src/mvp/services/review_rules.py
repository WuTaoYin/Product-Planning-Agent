"""Conservative, auditable rules for uploaded-review analysis.

These are observed expression matches, not a semantic model or market rates.
The same matcher supplies pain topics and sentiment fallback in both old VOC
entry points.  A review can contain positive and negative clauses together.
"""
from __future__ import annotations

from collections import defaultdict
import math
import re

from mvp.services.feedback_semantics import POLICY_VERSION, local_evidence_gate


VERSION = "enterprise_voc_evidence_v2.2"
MATCH_VERSION = "explicit_problem_expression_v3_context_guard"

# Deliberately avoid bare characters such as 差/坏/漏/慢.  Chinese substring
# matching otherwise confuses business travel, temperature differences, etc.
_PROBLEMS = [
    ("体验不佳", r"(?:质量|品质|做工|服务|客服|物流|配送|体验|态度|包装)(?:体验|态度|质量|实在|真的|很|太|比较|非常|有点|较)?差(?!不多|别|距)|(?:很|太|非常)差劲|差评"),
    ("不好用", r"不好用|不实用|不方便|难用|难操作"),
    ("失望", r"失望"), ("退货", r"退货|退回"),
    ("破损", r"破损|破裂|破了|裂开|开裂|损坏|损毁"),
    ("发霉", r"发霉|霉变"), ("过期", r"过期"),
    ("渗漏/漏发", r"漏粉|漏水|漏液|漏油|漏气|漏发|漏寄|渗漏|泄漏|包装漏|漏了|漏得"),
    ("损坏", r"坏了|坏掉|坏得|已坏|是坏的"),
    ("难吃", r"难吃|难喝"),
    ("物流/服务慢", r"(?:物流|快递|配送|送货|发货|速度|响应|服务)(?:速度|实在|真的|很|太|比较|非常|有点|较)?慢|太慢|很慢|慢得"),
    ("价格偏高", r"(?:价格|售价|价位)(?:有点|有些|太|偏|略|比较|非常|实在|真的|略微)?(?:贵|高)|太贵|偏贵|略贵|好贵|有点贵|有些贵|贵了|贵得|(?<![\u4e00-\u9fff])贵(?![\u4e00-\u9fff])"),
    ("油腻", r"油腻"), ("太甜", r"太甜|过甜|甜得"),
    ("发酸", r"发酸|酸败"), ("结块", r"结块"), ("不新鲜", r"不新鲜"),
    ("偏小", r"偏小|太小|有点小"), ("偏大", r"偏大|太大|有点大"),
    ("色差", r"色差"), ("掉色", r"掉色|褪色"), ("起球", r"起球"),
    ("太满", r"太满"), ("太紧", r"太紧|偏紧|有点紧"), ("缩水", r"缩水"),
    ("异味", r"异味|刺鼻|味道大"), ("瑕疵", r"瑕疵"), ("线头", r"线头"),
    ("勒", r"勒人|勒手|勒脖|勒得|太勒|有点勒"), ("廉价感", r"廉价感|显得廉价|很廉价"),
    ("刺眼", r"刺眼"), ("闷热", r"闷热|太闷|很闷|有点闷|穿着闷"),
    ("变形", r"变形"), ("分量不足", r"(?:分量|份量|容量|条装量|包装量|净含量|量)(?:有点|有些|太|偏|比较|明显|略)?(?:少|小|不足)|不够用|不够吃|不够喝"),
]
_COMPILED = [(label, re.compile(pattern)) for label, pattern in _PROBLEMS]
_CLAUSE = re.compile(r"[，,。.!！?？;；：:\n]|但是|不过|然而|但|只是")
_NEGATION_WORD = r"(?:未发现|不存在|没有|并不|并非|不是|未见|毫无|没|不|无|未)"
_NEGATION_FILL = r"(?:出现|发现|存在|觉得|感觉|明显|什么|任何|再|很|太|那么|这么|特别|十分|发生|一点儿?|严重|所谓|包装|产品|商品|的)"
_NEGATION_END = re.compile(r"(?:" + _NEGATION_WORD + r"(?:" + _NEGATION_FILL + r"){0,3})+$")
_ENUMERATION_END = re.compile(r"(?:以及|或者|、|和|与|及|或|也|都|均)\s*$")


def _negated(text: str, start: int, end: int, label: str = "") -> bool:
    prefix = _CLAUSE.split(text[:start])[-1][-80:]
    # Carry a negation across an explicit list of recognised issue expressions,
    # not arbitrary intervening prose ("没有瑕疵和线头").
    while (separator := _ENUMERATION_END.search(prefix)):
        prior = prefix[:separator.start()].rstrip()
        preceding = [match for _, pattern in _COMPILED for match in pattern.finditer(prior)
                     if match.end() == len(prior)]
        if not preceding:
            break
        prefix = prior[:min(match.start() for match in preceding)]
    negative = _NEGATION_END.search(prefix)
    if negative and len(re.findall(_NEGATION_WORD, negative.group())) % 2:
        return True
    # Explicit absence after the issue is a narrow observed cue.  "破损不严重"
    # or "破损没有解决" still asserts an issue and must not be suppressed.
    if re.match(r"(?:并不存在|不存在|是不存在的|并未发生|未发生)", text[end:]):
        return True
    # “色差不大” does not assert a product problem.  Do not generalize this
    # suffix to “破损不严重”, which still asserts actual damage.
    return label == "色差" and bool(re.match(r"(?:不大|不明显|很小|可以忽略|可接受)", text[end:]))


def problem_assessments(text: str) -> list[dict]:
    """Retain non-asserted/uncertain cues separately from observed rule matches."""
    text = str(text or "")
    out = []
    for label, pattern in _COMPILED:
        for match in pattern.finditer(text):
            if not _negated(text, match.start(), match.end(), label):
                start, end = 0, len(text)
                for separator in _CLAUSE.finditer(text):
                    if separator.end() <= match.start():
                        start = separator.end()
                    elif separator.start() >= match.end():
                        end = separator.start()
                        break
                quote = text[start:end].strip()
                claim = {"id": f"rule:{label}:{match.start()}", "evidence_id": "rule:source",
                         "text": text, "pain": label, "support_quote": quote or text}
                gate = local_evidence_gate(claim)
                if (gate["status"] == "not_supported"
                        and gate["reasons"] == ["claimed_problem_expression_not_supported"]):
                    # The explicit rule did find wording, but the independent
                    # context taxonomy cannot map it. This is uncertainty,
                    # not evidence that the comment is positive or irrelevant.
                    gate = {**gate, "status": "needs_review",
                            "reasons": ["rule_expression_requires_semantic_review"]}
                out.append({"pain": label, "expression": match.group(), "start": match.start(),
                            "end": match.end(), "method": MATCH_VERSION, "local_gate": gate})
    return out


def problem_mentions(text: str) -> list[dict]:
    """Only context-supported rule expressions affect problem counts/sentiment."""
    return [mention for mention in problem_assessments(text)
            if mention["local_gate"]["status"] == "pass"]


def fallback_sentiment(text: str, positive_words) -> str:
    problems = problem_mentions(text)
    negatives = len({row["pain"] for row in problems})
    positives = set()
    for word in set(positive_words):
        for match in re.finditer(re.escape(word), text):
            if (_negated(text, match.start(), match.end())
                    or any(match.start() < p["end"] and p["start"] < match.end() for p in problems)):
                continue
            positives.add(word)
    return "positive" if len(positives) > negatives else "negative" if negatives > len(positives) else "neutral"


def finite_number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def clean_value(value) -> str:
    if value is None:
        return ""
    result = str(value).strip()
    return "" if result.casefold() in {"nan", "nat", "none", "null", "<na>"} else result


def review_text_column(columns):
    """Prefer an exact body column; never let an ID/date/link win by substring."""
    names = {str(name).strip().casefold(): name for name in columns}
    for alias in ("评价内容", "评论内容", "评价文本", "评语", "review_text", "content", "text", "comment", "review", "评价", "评论"):
        if alias in names:
            return names[alias]
    return None


def row_identity(row, index=0) -> str:
    if clean_value(row.get("evidence_id")):
        return clean_value(row["evidence_id"])
    if row.get("dataset_id") is not None:
        return f"dataset:{row['dataset_id']}:row:{row.get('source_row', index + 2)}"
    if clean_value(row.get("review_id") or row.get("id")):
        return "review:" + clean_value(row.get("review_id") or row.get("id"))
    return f"input-row:{index + 1}"


def unique_rows(rows):
    """Count row identities, never silently deduplicate equal review wording."""
    grouped = defaultdict(list)
    for index, row in enumerate(rows):
        item = dict(row)
        item["evidence_id"] = row_identity(row, index)
        grouped[item["evidence_id"]].append(item)
    result, conflicts = [], []
    for identity, members in grouped.items():
        if len({str(row.get("text") or "") for row in members}) > 1:
            conflicts.append(identity)
        else:
            result.append(members[0])
    return result, {"input_record_count": len(rows), "unique_row_count": len(result),
                    "repeated_identity_count": sum(len(v) - 1 for v in grouped.values()),
                    "conflicting_identity_ids": conflicts}


def evidence_record(row, basis=None):
    fields = ("review_id", "dataset_id", "file_name", "source_row", "source_row_basis", "review_date", "product_name",
              "platform", "source_url", "source_url_basis", "file_source", "source_kind")
    result = {key: row.get(key) for key in fields if row.get(key) is not None}
    result.update(id=row["evidence_id"], evidence_id=row["evidence_id"], text=row.get("original_text") or row["text"],
                  score=finite_number(row.get("score")), sentiment=row.get("sentiment_label") or row.get("sentiment"))
    # source is a real platform only.  A file upload is retained separately;
    # it must never acquire a guessed marketplace/social-platform identity.
    result["source"] = row.get("platform") or None
    if basis:
        result["match_basis"] = basis
        result["reason"] = "；".join(str(item.get("expression") or item.get("value") or item.get("method")) for item in basis)
        result["matched_text"] = "；".join(dict.fromkeys(str(item["expression"]) for item in basis if item.get("expression"))) or None
        result["membership_basis"] = ("verified_llm_quote" if any(item.get("method") == "verified_llm_quote" for item in basis)
                                      else "enterprise_annotation" if all(item.get("method", "").startswith("uploaded_") for item in basis)
                                      else "rule_phrase_match")
    return result


def rule_semantics(rows, keyword_dict, scenario_words, split_tags):
    rows, audit = unique_rows(rows)
    n = len(rows)
    groups = {name: defaultdict(dict) for name in ("requirements", "pain_points", "scenarios", "pending_pain_points")}
    signals = []
    proposed_count = published_count = pending_count = rejected_count = 0

    def add(group, label, row, basis):
        member = groups[group][label].setdefault(row["evidence_id"], {"row": row, "basis": []})
        member["basis"].append(basis)

    for row in rows:
        text = row["text"]
        for tag in dict.fromkeys(split_tags(row.get("need_tag", ""))):
            add("requirements", tag, row, {"method": "uploaded_need_tag", "value": tag})
        for label, words in keyword_dict.items():
            matched = list(dict.fromkeys(word for word in words if word.lower() in text.lower()))
            if matched:
                add("requirements", label, row, {"method": "observed_keyword_topic", "expression": "、".join(matched)})
        assessments = problem_assessments(text)
        # Each row/label is one possible membership, even if its word repeats.
        for label in dict.fromkeys(mention["pain"] for mention in assessments):
            mentions = [mention for mention in assessments if mention["pain"] == label]
            proposed_count += 1
            supported = [mention for mention in mentions if mention["local_gate"]["status"] == "pass"]
            if supported:
                for mention in supported:
                    add("pain_points", label, row, mention)
                published_count += 1
                continue
            unresolved = [mention for mention in mentions if mention["local_gate"]["status"] == "needs_review"]
            if unresolved:
                for mention in unresolved:
                    add("pending_pain_points", label, row, mention)
                pending_count += 1
            else:
                rejected_count += 1
            gate = (unresolved or mentions)[0]["local_gate"]
            signals.append({"evidence_id": row["evidence_id"], "review_id": row.get("review_id"),
                "text": row.get("original_text") or text, "statement_type": gate.get("statement_type_hint") or "uncertain",
                "target": gate.get("target_hint") or "uncertain", "proposed_pain": label,
                "reason": "；".join(gate["reasons"]), "decision": "needs_review" if unresolved else "not_supported",
                "review_status": "pending_review" if unresolved else "not_current_asserted_problem"})
        score = finite_number(row.get("score"))
        if score is not None and 1 <= score <= 2:
            add("pain_points", "低分评价（1-2分）整体反馈", row,
                {"method": "observed_rating_not_inferred_specific_problem", "value": score})
        for tag in dict.fromkeys(split_tags(row.get("scene", ""))):
            add("scenarios", tag, row, {"method": "uploaded_scene_tag", "value": tag})
        for word in scenario_words:
            if word in text:
                add("scenarios", word, row, {"method": "observed_scenario_expression", "expression": word})

    out = {"method": "规则基线（明确问题表达、完整语境守卫与企业标签；非模型语义判断）",
           "identity_audit": audit, "feedback_signals": signals,
           "semantic_review": {"status": "rule_pending_review" if pending_count else "rule_observation_not_model_reviewed",
               "policy_version": POLICY_VERSION, "proposed_claim_count": proposed_count,
               "published_claim_count": published_count, "pending_claim_count": pending_count,
               "rejected_claim_count": rejected_count,
               "limitation": "仅为确定性表达与语境检查，不是模型语义复核、人工真值或真实市场发生率。"}}
    labels = {"requirements": "category", "pain_points": "pain", "scenarios": "scenario", "pending_pain_points": "pain"}
    for group, topics in groups.items():
        items = []
        for label, members in topics.items():
            reviews = [evidence_record(item["row"], item["basis"]) for item in members.values()]
            items.append({labels[group]: label, "count": len(reviews), "ratio": round(len(reviews) / n, 6) if n else None,
                          "denominator": n, "statistical_unit": "comment", "count_basis": "full_dataset_row_membership",
                          "evidence": [item["text"] for item in reviews[:3]], "reviews": reviews,
                          "evidence_ids": list(members), "classification": "RULE_OBSERVATION"})
            if group == "pending_pain_points":
                items[-1].update(ratio=None, denominator=None, review_status="pending_review",
                    reason="规则表达已命中，但完整语境不足以确认当前问题；未纳入核心痛点。")
        out[group] = sorted(items, key=lambda item: (-item["count"], item[labels[group]]))
    return out


def verified_representative_topic(item, label_field, rows):
    """Verify source identity only; representative quotes are not prevalence.

    A citation must resolve to exactly one original row by ID plus a contiguous
    quote, or by an unambiguous contiguous quote without an ID.  No fuzzy or
    prefix-only matching, fabricated evidence, or model-supplied counts survive.
    """
    if not isinstance(item, dict):
        raise ValueError("invalid_topic_object")
    label = clean_value(item.get(label_field) or (item.get("keyword") if label_field == "pain" else None))
    citations = item.get("source_citations") if isinstance(item.get("source_citations"), list) else item.get("evidence")
    if not label or not isinstance(citations, list) or not citations:
        raise ValueError("topic_requires_label_and_source_quotes")
    rows, _ = unique_rows(rows)
    members = {}
    prefix = re.compile(r"^\s*\[(?:(?:ID|编号|评价编号)\s*[:：]\s*)?([^\]]+)\]\s*(.*)$", re.I | re.S)
    for citation in citations:
        native_id = ""
        if isinstance(citation, dict):
            native_id = clean_value(citation.get("evidence_id") or citation.get("review_id") or citation.get("id"))
            quote = clean_value(citation.get("text") or citation.get("quote") or citation.get("content"))
        elif isinstance(citation, str):
            quote = citation.strip()
        else:
            raise ValueError("invalid_quote_type")
        matched = prefix.match(quote)
        if matched:
            if native_id and native_id != matched[1].strip():
                raise ValueError("quote_identifier_conflict")
            native_id, quote = matched[1].strip(), matched[2].strip()
        quote = re.sub(r"\s+", " ", quote).strip()
        if not quote:
            raise ValueError("empty_source_quote")
        candidates = [row for row in rows if (not native_id or native_id in {
            str(row.get("review_id") or ""), str(row.get("id") or ""), row["evidence_id"]})
            and quote in re.sub(r"\s+", " ", row["text"])]
        if len(candidates) != 1:
            raise ValueError("source_quote_missing_or_ambiguous")
        row = candidates[0]
        member = members.setdefault(row["evidence_id"], {"row": row, "basis": []})
        member["basis"].append({"method": "verified_llm_quote", "expression": quote,
                                "source_quote_identity_verified": True,
                                "theme_semantic_validity": "not_independently_verified"})
    reviews = [evidence_record(value["row"], value["basis"]) for value in members.values()]
    result = {label_field: label, "count": len(reviews), "ratio": None, "denominator": None,
              "statistical_unit": "verified_evidence", "count_basis": "verified_representative_evidence_only",
              "reviews": reviews, "evidence": [row["text"] for row in reviews[:3]], "evidence_ids": list(members),
              "source_citations": citations,
              "classification": "MODEL_THEME_SOURCE_QUOTES_VERIFIED",
              "limitation": "只核实代表摘录对应原行；不证明全量归类、主题语义正确、市场发生率或独立消费者人数。"}
    if isinstance(item.get("importance"), str):
        result["importance"] = item["importance"]
    if item.get("sentiment") in {"positive", "neutral", "negative"}:
        result["sentiment"] = item["sentiment"]
        result["sentiment_basis"] = "model_inferred_not_independently_validated"
    if isinstance(item.get("analysis_coverage"), dict):
        result["analysis_coverage"] = item["analysis_coverage"]
    return result

"""Broad, source-preserving topics for browsing real comment samples.

These are reference observations, not semantically confirmed requirements or
product failures. A single traceable comment can create a topic. Questions,
wishes, concerns and positive expressions are retained with their own labels;
they never become an asserted negative experience merely to fill a chart.

This module is a pure projection: no model calls, files, database or run writes.
Only comment text supplies membership. Parent titles remain provenance only.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any, Iterable

from mvp.services.review_rules import problem_assessments


VERSION = "sample_reference_literal_topics_v1"
_REVIEW_STATUS = "not_reviewed"
_DISPLAY_STATUS = "sample_observation_pending_review"

# Topics describe what the original wording talks about. In particular, a
# price question and a statement that the price is fair both belong to price
# discussion; neither is thereby declared an unmet need or a pain point.
_TOPIC_SPECS = (
    ("价格与预算", r"价格|售价|价位|预算|多少钱|多少米|几块|几元|几米|特价|打折|折扣|优惠|便宜|(?<!珍)(?<!尊)(?<!富)贵(?!州|阳|妃|宾|族|姓|重|校|馆|地|人|公司|方|国|府|院)|性价比|划算|不值|值得|\d+(?:\.\d+)?\s*(?:元|块钱|块|[rR](?![a-zA-Z]))"),
    ("外观与造型", r"外观|造型|设计|图案|纹样|配色|颜色|色彩|色差|颜值|好看|漂亮|可爱|精致|丑|难看|呆萌|惊艳|华丽|简约"),
    ("文物与文化关联", r"文物|文化|历史|朝代|典故|原型|纹样|寓意|出处|复刻|复原|国风|传统|文献|考古|辨识度|文化内涵"),
    ("材质与做工", r"材质|材料|做工|质感|手感|木制|木质|陶瓷|金属|玻璃|树脂|塑料|棉|毛绒|缝线|线头|粗糙|精细|掉漆|镀金|珐琅"),
    ("功能与实用性", r"功能|实用|好用(?!心)|不好用|难用|没什么用|用途|用来|使用|能用|不能用|用不了|开瓶|开盖|照明|收纳|装东西|喝水|清洗|保温|便携"),
    ("尺寸与容量", r"尺寸|大小|容量|规格|重量|多重|多大|多高|多长|厘米|毫米|cm\b|mm\b|太大|太小|偏大|偏小|放不下|装不下|塞不下"),
    ("磁吸与安装适配", r"磁吸|磁力|磁性|磁铁|吸附|吸不|吸住|吸得|粘贴|粘住|挂扣|挂钩|冰箱门|玻璃门|金属门|安装|适配|掉落|掉下来"),
    ("购买渠道与获取", r"哪里买|在哪买|哪里能买|在哪里买|哪里有卖|哪里可以买|哪里有售|上哪买|哪儿买|在哪儿买|购买地址|怎么买|怎么购买|求购|求链接|链接|小程序|官网|网店|店铺|线上|线下|淘宝|天猫|京东|购买渠道|怎么买到|邮寄|代购"),
    ("库存与预售", r"库存|缺货|断货|没货|无货|补货|预售|现货|限量|限购|抢购|抢不到|抢不上|难抢|买不到|没买到|售罄|卖完|排队|预约"),
    ("品质与耐用性", r"质量|品质|耐用|寿命|结实|发霉|霉变|生锈|开裂|裂开|开线|断裂|断了|掉色|褪色|掉漆|起皮|变形|破损|坏了|易碎|瑕疵|松动|脱落|异味|刺鼻"),
    ("服务与售后", r"服务|客服|售后|退货|退换|退回|退款|换货|保修|态度|发货|快递|物流|配送|包邮|邮费"),
    ("送礼与收藏", r"送礼|送人|礼物|伴手礼|纪念品|纪念|收藏|集齐|摆放|摆在|陈列|上班|通勤|办公室|学校|宿舍|日常|旅行|旅游|出游|打卡|生日"),
    ("款式与定制", r"款式|系列|定制|联名|限定|能不能出|希望出|建议出|要是有|出一款|出个|同款|配套|套装|不同款|更多款|同质化|没特色|没有特色|千篇一律"),
    ("购买意愿与购买经历", r"想买|想要|想入|好想|买了|买过|买到|入手|回购|复购|不买|劝退|种草|下单|购买|剁手|买不起|买少了|买多了|忍不住"),
    ("喜好与推荐表达", r"喜欢|好看|漂亮|可爱|太爱|爱了|满意|推荐|值得|惊喜|精致|好用(?!心)|不错|绝了|心动"),
    ("信息询问", r"请问|想问|求问|有人知道|有没有|哪里|在哪|怎么|多少|什么|哪款|哪家|吗[呀啊呢]?[？?]?|[？?]"),
)
_TOPICS = tuple((label, re.compile(pattern, re.I)) for label, pattern in _TOPIC_SPECS)

# These broader expressions supplement the existing narrow problem vocabulary.
# The labels remain expression observations; no independent claim of actual
# failure, personal use, product target or market prevalence is made.
_EXTRA_ISSUES = (
    ("价格与预算", r"太贵|好贵|偏贵|略贵|有点贵|有些贵|贵了|贵得|不划算|不值(?:得)?|(?:价格|售价)(?:有点|有些|太|偏|略|比较|非常|实在|真的|略微|很|特别|还是|也|就|确实|有|是){0,4}(?:高|贵)|买不起"),
    ("外观与设计", r"不好看|难看|太丑|好丑|很丑|设计[^，,。!！?？;；\n]{0,6}(?:敷衍|雷同|单一)|没特色|没有特色|缺乏特色|千篇一律|同质化|辨识度[^，,。!！?？;；\n]{0,4}(?:低|不高)"),
    ("购买获取", r"买不到|抢不到|抢不上|没买到|难买|断货|缺货|没货|无货|没有货|售罄|排队[^，,。!！?？;；\n]{0,8}(?:很长|太长|太久|好久|小时)|找不到[^，,。!！?？;；\n]{0,8}(?:链接|小程序|店铺|购买)"),
    ("功能与适配", r"吸不住|吸不上|吸不牢|无法吸附|掉下来|容易掉|不实用|不好用|难用|没什么用|不方便|不能用|用不了|不适配|清洗困难|难清洗"),
    ("品质与耐用性", r"做工粗糙|质量差|质量不好|质感差|开线|断了|易碎|裂了|发霉|霉变|掉色|褪色|掉漆|起皮|脱落|掉落|开裂|生锈|松动|不耐用|不结实"),
    ("服务与售后", r"服务差|态度差|售后差|无售后|没有售后|不给退|不退换|不理人|发货慢|快递慢"),
)
_ISSUES = tuple((label, re.compile(pattern, re.I)) for label, pattern in _EXTRA_ISSUES)

_QUESTION = re.compile(r"会不会|是不是|有没有|能不能|是否|请问|想问|求问|有人知道|为什么|哪里|在哪|怎么买|多少钱|多少米|几块|[？?]|(?:吗|么|嘛)[呀啊吧]*\s*$")
_WISH = re.compile(r"希望|期待|建议|想要|要是|盼|如果能|能否|可不可以|能不能出|不要|千万别|可别|别再")
_CONCERN = re.compile(r"担心|担忧|怕(?:会|掉|摔|坏|碎|丢)|恐怕|万一|如果|假如|假设|可能|会不会")
_REPORTED = re.compile(r"听说|据说|听别人|别人说|网友说|朋友说|评论区说|客服说|商家说|主播说|博主说|(?:都|有人|大家|评论里|评论区)(?:在)?说")
_RESOLVED = re.compile(r"解决了|修好了|已经不|现在不|不再|换新后正常")
_POSITIVE = re.compile(r"喜欢|好看|漂亮|可爱|满意|值得|划算|精致|不错|好用(?!心)|不贵|价格不高|挺实用|很实用")
_CLAUSE_BOUNDARY = re.compile(r"[，,。!！?？;；\n]|但是|不过|然而|只是")
_NEGATION_END = re.compile(r"(?:(?:并没有|并不|并非|不是|没有|未发现|未见|不存在|不|没|无|未)(?:出现|发生|发现|觉得|感觉|那么|这么|很|太|明显|任何|什么|容易|会|算|至于|怎么|认为|显得|的){0,3})+$")
_NEGATION_WORD = re.compile(r"并没有|并不|并非|不是|没有|未发现|未见|不存在|不|没|无|未")
_MENTION = re.compile(r"@[^\s@，,。！？!?;；：:()\[\]【】]{1,40}")
_TYPE_LABELS = {
    "topic_mention": "话题提及",
    "positive_expression": "正面表达",
    "negative_expression": "负面表达",
    "question": "问题询问",
    "explicit_expectation": "改进期待",
    "risk_concern": "风险担忧",
    "reported_claim": "转述线索",
    "resolved_history": "已解决情况",
    "mixed_expression": "混合表达",
}


def _string(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _original(row: dict[str, Any]) -> str:
    original = _string(row.get("original_text"))
    return original if original.strip() else _string(row.get("text"))


def _clause(text: str, start: int, end: int) -> str:
    left, right = 0, len(text)
    for separator in _CLAUSE_BOUNDARY.finditer(text):
        if separator.end() <= start:
            left = separator.end()
        elif separator.start() >= end:
            # Retain question punctuation as a context signal.
            right = separator.end() if separator.group() in {"?", "？"} else separator.start()
            break
    return text[left:right]


def _expression_type(clause: str, *, negative: bool = False) -> str:
    if _REPORTED.search(clause):
        return "reported_claim"
    if _CONCERN.search(clause):
        return "risk_concern"
    if _WISH.search(clause):
        return "explicit_expectation"
    if _QUESTION.search(clause):
        return "question"
    if _RESOLVED.search(clause):
        return "resolved_history"
    if negative:
        return "negative_expression"
    for match in _POSITIVE.finditer(clause):
        if not _negated(clause, match.start(), match.end()):
            return "positive_expression"
    return "topic_mention"


def _negated(text: str, start: int, end: int) -> bool:
    clause = _clause(text, start, end)
    if _QUESTION.search(clause) or _CONCERN.search(clause):
        # “会不会掉色” is a visible question/concern, not a negated assertion.
        return False
    preceding = re.split(r"[，,。!！?？;；\n]|但是|不过|然而|只是", text[:start])[-1]
    negation = _NEGATION_END.search(preceding[-60:])
    if negation and len(_NEGATION_WORD.findall(negation.group())) % 2:
        return True
    return bool(re.match(r"(?:并不存在|不存在|并未发生|未发生|没有了|是不存在的)", text[end:]))


def _unique_comments(comments: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in comments:
        if not isinstance(row, dict) or not _original(row).strip():
            continue
        identity = _string(row.get("evidence_id")).strip() or _string(row.get("id")).strip()
        if identity:
            grouped[identity].append(row)
    unique = []
    for identity, rows in grouped.items():
        signatures = {(_original(row), _string(row.get("platform")), _string(row.get("source_url"))) for row in rows}
        if len(signatures) != 1:
            # Identity conflicts are not silently resolved into source evidence.
            continue
        unique.append({**rows[0], "evidence_id": identity})
    return unique


def _base_evidence(row: dict[str, Any]) -> dict[str, Any]:
    fields = ("id", "platform", "source_url", "museum", "parent_id", "parent_evidence_id",
              "parent_title", "parent_heritage_quote", "published_at", "collected_at",
              "source_id", "source_row", "source_kind", "synthetic", "historical",
              "cleaning_keep", "cleaning_status", "keep")
    result = {key: row[key] for key in fields if key in row}
    if row.get("synthetic") is True and row.get("platform") == "synthetic_fixture" and row.get("platform_label"):
        result["platform_label"] = row["platform_label"]
    result.update(evidence_id=row["evidence_id"], text=_original(row), original_text=_original(row),
                  review_status=_REVIEW_STATUS, display_status=_DISPLAY_STATUS,
                  membership_basis="rule_phrase_match", usable_as_research_finding=False,
                  classification_status="literal_observation_not_semantically_reviewed",
                  is_confirmed_requirement=False, is_confirmed_product_problem=False)
    return result


def _issue_family(label: str) -> str:
    if re.search(r"价格|贵|划算", label):
        return "价格与预算"
    if re.search(r"服务|物流|退货|退回", label):
        return "服务与售后"
    if re.search(r"尺寸|偏小|偏大|太紧|太满|分量|容量|缩水|勒", label):
        return "尺寸与容量"
    if re.search(r"色差|廉价感|刺眼", label):
        return "外观与设计"
    if re.search(r"不好用|渗漏|漏发|闷热", label):
        return "功能与适配"
    if re.search(r"难吃|油腻|太甜|发酸|不新鲜", label):
        return "口味与新鲜度"
    if label in {"失望", "体验不佳"}:
        return "体验反馈"
    return "品质与耐用性"


def build_reference_topics(
    comments: Iterable[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return broad concern topics and explicitly labelled problem clues.

    ``count`` is the number of unique source comment identities in a displayed
    group, including one-comment groups. It is not a consumer count, market
    rate, confirmed unmet requirement or confirmed product-problem count.
    """
    rows = _unique_comments(comments)
    groups: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)

    def add(kind: str, label: str, row: dict[str, Any], start: int, end: int, *, negative: bool = False) -> None:
        text = _original(row)
        clause = _clause(text, start, end)
        statement_type = _expression_type(clause, negative=negative)
        if kind == "pain":
            label = f"{label} · {_TYPE_LABELS[statement_type]}"
        members = groups[(kind, label)]
        evidence = members.setdefault(row["evidence_id"], {**_base_evidence(row), "matches": []})
        match = {"expression": text[start:end], "start": start, "end": end,
                 "statement_type": statement_type, "context_quote": clause,
                 "method": VERSION}
        if match not in evidence["matches"]:
            evidence["matches"].append(match)

    for row in rows:
        text = _original(row)
        mentions = [(match.start(), match.end()) for match in _MENTION.finditer(text)]

        def in_username(start: int, end: int) -> bool:
            return any(start < right and end > left for left, right in mentions)

        for label, pattern in _TOPICS:
            for match in pattern.finditer(text):
                if not in_username(match.start(), match.end()):
                    add("requirement", label, row, match.start(), match.end())
        for label, pattern in _ISSUES:
            for match in pattern.finditer(text):
                if not in_username(match.start(), match.end()) and not _negated(text, match.start(), match.end()):
                    add("pain", label, row, match.start(), match.end(), negative=True)
        for assessment in problem_assessments(text):
            if not in_username(assessment["start"], assessment["end"]) and not _negated(text, assessment["start"], assessment["end"]):
                add("pain", _issue_family(assessment["pain"]), row,
                    assessment["start"], assessment["end"], negative=True)

    result: dict[str, list[dict[str, Any]]] = {"requirement": [], "pain": []}
    for (kind, label), members in groups.items():
        reviews = []
        for evidence in members.values():
            types = sorted({match["statement_type"] for match in evidence["matches"]})
            primary = types[0] if len(types) == 1 else "mixed_expression"
            expressions = list(dict.fromkeys(match["expression"] for match in evidence["matches"]))
            reviews.append({**evidence, "statement_type": primary, "statement_types": types,
                "matched_text": "、".join(expressions),
                "reason": f"评论原文出现“{'、'.join(expressions)}”；归入{label}参考，表达类型为{_TYPE_LABELS[primary]}，未认定为已确认需求或产品问题。"})
        n = len(reviews)
        title = label if kind == "pain" else f"{label} · 关注线索"
        result[kind].append({
            "label": title, "pain" if kind == "pain" else "category": title,
            "count": n, "n": n, "ratio": round(n / len(rows), 6) if rows else None,
            "denominator": len(rows), "statistical_unit": "comment",
            "count_basis": "unique_comment_literal_reference_membership",
            "classification": "RULE_OBSERVATION", "review_status": _REVIEW_STATUS,
            "display_status": _DISPLAY_STATUS, "observation_method": VERSION,
            "usable_as_research_finding": False, "is_confirmed_requirement": False,
            "is_confirmed_product_problem": False,
            "statement_type_counts": dict(Counter(review["statement_type"] for review in reviews)),
            "evidence_ids": list(members), "evidence": [review["text"] for review in reviews[:3]],
            "reviews": reviews, "evidence_count": n,
            "limitation": "仅按评论原文归类的样本参考，单条也展示；正面、询问、愿望、担忧和负面表达按标签区分，未认定为消费者真实经历、已确认需求/痛点或总体市场发生率。",
        })
    for values in result.values():
        values.sort(key=lambda item: (-item["count"], item["label"]))
    return result["requirement"], result["pain"]

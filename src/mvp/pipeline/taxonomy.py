"""Separate product forms from cultural/brand attributes without rewriting sources."""
from __future__ import annotations

from copy import deepcopy
import re

VERSION = "product_form_v3"
FORMS = {
    "冰箱贴": ["冰箱贴", "磁贴"], "书签": ["书签", "书夹"],
    "帆布包": ["帆布包", "帆布袋", "托特包"], "手办": ["手办", "公仔"],
    "胶带": ["胶带"], "丝巾": ["丝巾"], "摆件": ["摆件"], "徽章": ["徽章", "胸针"],
    "明信片": ["明信片"], "字帖": ["字帖"], "钥匙扣": ["钥匙扣", "钥匙链"],
    "拼图": ["拼图"], "笔记本": ["笔记本", "手账本"], "马克杯": ["马克杯", "咖啡杯"],
    "毛绒玩偶": ["毛绒玩偶", "毛绒公仔", "毛绒"], "笔袋": ["笔袋", "笔盒"],
    "中性笔": ["中性笔", "签字笔"], "便利贴": ["便利贴", "便签"],
    "文件夹": ["文件夹"], "橡皮": ["橡皮"], "尺子": ["尺子", "直尺"]}


_CANVAS_BAG = re.compile(
    r"帆布\s{0,3}(?:(?:单肩|斜挎|手提|手拎|手拿|收纳|流苏|环保|购物|通勤|便携|大容量|便当|拉链|束口|抽绳|折叠)\s{0,3}){0,3}(?:包|袋)(?:包)?")
_CANVAS_NEGATION = re.compile(r"(?:并非|并不是|不是|非|不含|无|仿|不要|不做|不选|拒绝)(?:纯|全)?\s{0,3}帆布")
_CANVAS_CONFLICT = re.compile(r"杜邦(?:纸)?|针织|编织|绒布|丝绒|真皮|皮革|皮质|PU皮|尼龙|聚酯|涤纶", re.IGNORECASE)


def canvas_bag_evidence(text):
    """Return bounded source spans, never infer canvas from generic bag words.

    Canvas plus up to three known bag modifiers is source evidence. Negation
    and competing explicit materials stay unresolved. This is title wording,
    not independent verification of a material specification.
    """
    text = str(text)
    if _CANVAS_NEGATION.search(text) or _CANVAS_CONFLICT.search(text):
        return []
    spans = [match.group(0) for match in _CANVAS_BAG.finditer(text)]
    # Preserve the established candidate alias, subject to material safeguards.
    spans.extend(alias for alias in FORMS["帆布包"] if alias in text)
    return list(dict.fromkeys(spans))


def _matches(text, allowed=None):
    matches = []
    for form, aliases in FORMS.items():
        if allowed is not None and form not in allowed:
            continue
        if form == "帆布包":
            matches.extend((form, span) for span in canvas_bag_evidence(text))
            continue
        for alias in aliases:
            if alias in text:
                matches.append((form, alias))
    # A more specific phrase owns contained aliases (毛绒公仔 is not two forms).
    matches = [(form, alias) for form, alias in matches
               if not any(alias != other and alias in other for _, other in matches)]
    return list(dict.fromkeys(form for form, _ in matches))


def canonical_candidate(name):
    matches = _matches(str(name))
    return matches[0] if len(matches) == 1 else name


def normalize_brief(brief):
    result = deepcopy(brief)
    original = brief.get("candidate_labels_original", brief.get("categories", []))
    result["candidate_labels_original"] = original
    result["categories"] = list(dict.fromkeys(canonical_candidate(name) for name in original))
    result["taxonomy_version"] = VERSION
    return result


def classify_bundle(bundle, brief):
    result = deepcopy(bundle)
    allowed = set(brief.get("categories", []))
    broad = {brief.get("category"), (brief.get("scope") or {}).get("original_request")}
    parents, changes = {}, []
    for kind in ("products", "videos"):
        for row in result.get(kind, []):
            text = str(row.get("name") or row.get("title") or "")
            matches = _matches(text, allowed)
            matches += [name for name in allowed if name not in FORMS and name in text]
            matches = list(dict.fromkeys(matches))
            old = row.get("category")
            reusable_old = old in allowed and old not in broad and (old != "帆布包" or bool(canvas_bag_evidence(text)))
            category = matches[0] if len(matches) == 1 else old if not matches and reusable_old else None
            row["source_category"] = row.get("source_category", old)
            row["category"] = category
            row["category_assignment"] = {"method": VERSION, "matched_forms": matches,
                                          "status": "assigned" if category else "ambiguous_or_unclassified"}
            changes.append({"evidence_id": row.get("evidence_id"), "name": text, "source_category": old,
                            "analysis_category": category, **row["category_assignment"]})
            parents[(row.get("platform"), str(row.get("id")))] = category
    for row in result.get("comments", []):
        parent = str(row.get("product_id") or row.get("video_id") or "")
        old = row.get("category")
        key = (row.get("platform"), parent)
        text_matches = _matches(str(row.get("text") or row.get("original_text") or row.get("content") or ""), allowed)
        text_matches += [name for name in allowed if name not in FORMS and name in str(
            row.get("text") or row.get("original_text") or row.get("content") or "")]
        text_matches = list(dict.fromkeys(text_matches))
        row["source_category"] = row.get("source_category", old)
        if len(text_matches) == 1:
            row["category"] = text_matches[0]
            assignment = {"method": VERSION, "status": "direct_comment_text", "matched_forms": text_matches}
        elif len(text_matches) > 1:
            row["category"] = None
            assignment = {"method": VERSION, "status": "ambiguous_comment_text", "matched_forms": text_matches}
        else:
            row["category"] = parents[key] if key in parents else old if old in allowed and old not in broad else None
            assignment = {"method": VERSION, "status": "inherited_reviewed_parent" if key in parents and parents[key] else "unclassified",
                          "matched_forms": []}
        row["category_assignment"] = assignment
    result["taxonomy"] = {"version": VERSION, "assignments": changes,
                          "unclassified_objects": sum(row["analysis_category"] is None for row in changes),
                          "note": "产品形态与文化属性分开。不能判定的对象保留原文但不强塞进具体品类排名；评论继承已审核父对象的分类。"}
    return result

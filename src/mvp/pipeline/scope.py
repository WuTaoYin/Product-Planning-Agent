"""Human-confirmed research boundaries, shared by search and evidence review."""
from __future__ import annotations

import json

MUSEUM_PROFILE = "museum_heritage"


def generate_options(original_request: str, *, research_track: str | None = None) -> dict:
    """Generate editable scope choices; never confirm or persist model output."""
    from mvp.services import llm_client

    if not llm_client.check_configured():
        raise RuntimeError("AI 范围建议不可用：请先配置模型接口；也可以直接手动填写。")
    if not isinstance(original_request, str) or not original_request.strip() or len(original_request) > 100:
        raise ValueError("原始研究需求无效，无法生成范围建议")

    direction = (
        "给出3个可比较多个具体商品的研究范围，不要提前替用户选定单个商品。"
    )
    if research_track == "product":
        direction = (
            "每个方向只能研究一个具体商品或产品形态。给出3个用户可选的单品范围。"
            "用户已指明具体商品时，各选项保留该商品名，并通过纳入边界区分场景或规格。"
            "value使用便于检索的具体商品名称，避免无关商品。"
        )
    system = (
        "你负责把用户给出的模糊商品研究需求拆成可供用户选择的研究范围选项。"
        "只输出JSON，不得替用户确认。不要把未提到的主题、品牌、地区或人群当成事实。"
        f"{direction}"
        "category中的选项都须属于原始需求，每个选项必须附recommended_scope，"
        "其中description为该品类可直接采用的完整纳入边界，geography为建议地域，exclusions为可选排除项数组。"
        "用户点选一个品类即可获得完整的范围草案，不需要用户自己补写专业边界。"
        "description另给出3种清晰的纳入边界；"
        "geography给出3种地域范围，第一项通常最宽；exclusions给出3条合理但可选的排除项。"
        "所有文本使用简体中文、具体且简短。每组选项应能独立阅读，禁止夸大、虚构市场信息。"
        "JSON结构必须为：{\"category\":[{\"value\":\"\",\"reason\":\"\",\"recommended_scope\":{"
        "\"description\":\"\",\"geography\":\"全国\",\"exclusions\":[]}}],"
        "\"description\":[{\"value\":\"\",\"reason\":\"\"}],"
        "\"geography\":[{\"value\":\"\",\"reason\":\"\"}],"
        "\"exclusions\":[{\"value\":\"\",\"reason\":\"\"}],\"note\":\"\"}。"
    )
    prompt = json.dumps({"original_request": original_request.strip()}, ensure_ascii=False)
    raw = llm_client.chat_json(system, prompt, max_tokens=3200, temperature=0.2)
    return normalize_options(raw, research_track=research_track)


def normalize_options(raw: dict, *, research_track: str | None = None) -> dict:
    """Validate cached/model choices identically, preserving the legacy option shape."""
    if not isinstance(raw, dict):
        raise ValueError("AI 返回的研究范围选项格式无效")

    limits = {"category": (3, 5, 100), "description": (3, 5, 1500),
              "geography": (3, 5, 100), "exclusions": (1, 8, 200)}
    result = {}
    for key, (minimum, maximum, max_length) in limits.items():
        items = raw.get(key)
        if not isinstance(items, list) or not minimum <= len(items) <= maximum:
            raise ValueError(f"AI 返回的{key}选项数量无效")
        cleaned, seen = [], set()
        for item in items:
            if not isinstance(item, dict):
                raise ValueError(f"AI 返回的{key}选项格式无效")
            value = item.get("value")
            reason = item.get("reason", "")
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > max_length:
                raise ValueError(f"AI 返回的{key}选项内容无效")
            if not isinstance(reason, str) or len(reason.strip()) > 300:
                raise ValueError(f"AI 返回的{key}选项说明无效")
            value = value.strip()
            product_choice = research_track == "product" and key == "category"
            if not product_choice and value in seen:
                continue
            option = {"value": value, "reason": reason.strip()}
            if key == "category" and "recommended_scope" in item:
                preset = item["recommended_scope"]
                if not isinstance(preset, dict):
                    raise ValueError("AI 返回的品类范围草案格式无效")
                if (not isinstance(preset.get("description"), str)
                        or not isinstance(preset.get("geography"), str)
                        or not isinstance(preset.get("exclusions", []), list)):
                    raise ValueError("AI 返回的品类范围草案内容无效")
                # This is still a draft: use the same validation as final confirmation,
                # but never attach confirmed/user attribution to model suggestions.
                validated = confirmed(value, preset.get("description", ""),
                                      preset.get("geography", ""), preset.get("exclusions", []))
                option["recommended_scope"] = {name: validated[name] for name in
                                               ("description", "geography", "exclusions")}
            identity = value
            if product_choice:
                boundary = option.get("recommended_scope")
                if not boundary:
                    raise ValueError("AI 返回的单品选项缺少纳入范围")
                identity = (value, boundary["description"], boundary["geography"],
                            tuple(boundary["exclusions"]))
            if identity in seen:
                continue
            seen.add(identity)
            cleaned.append(option)
        if len(cleaned) < minimum:
            raise ValueError(f"AI 返回的{key}选项重复过多")
        result[key] = cleaned
    note = raw.get("note", "")
    if not isinstance(note, str) or len(note.strip()) > 500:
        raise ValueError("AI 返回的范围建议说明无效")
    result["note"] = note.strip()
    return result


def draft(category: str) -> dict:
    if any(term in category for term in ("文创", "文化创意", "文物", "博物馆")):
        options = ["文物文创", "国潮原创文创", "城市文旅纪念品"]
    elif "文具" in category:
        options = ["学生学习文具", "办公文具", "手账与创意文具"]
    else:
        options = []
    return {"version": 1, "status": "pending", "original_request": category,
            "suggested_categories": options,
            "questions": [
                {"id": "category", "question": "你具体想研究哪一类？可选建议，也可自行填写。"},
                {"id": "description", "question": "什么样的产品算在范围内？请说明必须具有的用途、文化来源或产品特征。"},
                {"id": "geography", "question": "覆盖全国，还是限定某个地区／机构？"},
                {"id": "exclusions", "question": "有哪些不想纳入的产品或内容？（可选）"}],
            "selection_note": "此处确认研究品类和边界；第一波结束后，仍需由用户另行确认具体选品。"}


def confirmed(category: str, description: str, geography: str, exclusions: list[str]) -> dict:
    category, description, geography = category.strip(), description.strip(), geography.strip()
    if not category or len(category) > 100:
        raise ValueError("具体研究品类须为1到100字符")
    if not description or len(description) > 1500:
        raise ValueError("请填写纳入范围，最多1500字符")
    if not geography or len(geography) > 100:
        raise ValueError("请填写覆盖地域，最多100字符")
    if len(exclusions) > 30 or any(not isinstance(v, str) or not v.strip() or len(v) > 200 for v in exclusions):
        raise ValueError("排除项须为最多30条、每条1到200字符")
    profile = MUSEUM_PROFILE if any(t in category for t in ("文物", "博物馆", "馆藏")) else "custom"
    return {"version": 1, "status": "confirmed", "category": category,
            "description": description, "geography": geography,
            "exclusions": list(dict.fromkeys(v.strip() for v in exclusions)), "profile": profile}


def search_terms(category: str, scope: dict | None, candidates=(), words=(), selected: str | None = None) -> list[str]:
    """Preserve the confirmed domain in every query, including wave 2."""
    scope = scope or {}
    museum = scope.get("profile") == MUSEUM_PROFILE or any(t in category for t in ("文物", "博物馆", "馆藏"))
    if museum:
        roots = ["博物馆文创", "文物文创", "文物衍生品"]
        if selected:
            return list(dict.fromkeys(f"{root} {selected}" for root in roots))
        scoped = [term if any(t in str(term) for t in ("博物馆", "文物", "馆藏")) else f"博物馆文创 {term}"
                  for term in [*candidates, *words] if isinstance(term, str) and term.strip()]
        return list(dict.fromkeys([*roots, *scoped]))[:40]
    root = scope.get("category") or category
    if selected:
        return [f"{root} {selected}".strip()]
    return list(dict.fromkeys([root, *[f"{root} {term}" for term in [*candidates, *words]
                                     if isinstance(term, str) and term.strip() and term != root]]))[:40]


def review_boundary(category: str, scope: dict | None = None) -> dict:
    scope = scope or {}
    museum = scope.get("profile") == MUSEUM_PROFILE or any(t in category for t in ("文物", "博物馆", "馆藏"))
    return {"category": scope.get("category") or category, "description": scope.get("description", category),
            "geography": scope.get("geography"), "exclusions": scope.get("exclusions", []),
            "requires_heritage_evidence": museum,
            "evidence_rule": ("原文必须明确关联博物馆／馆藏／文物或可识别的文物元素。普通手账、国风、插画、"
                              "城市纪念品不因检索词带文创就自动纳入。缺少关联证据时待复核，不放行评论。"
                              if museum else "只按用户确认的品类、纳入范围及排除项审核；不因检索词命中就自动放行。")}


def valid_heritage_quote(quote, original: str) -> bool:
    """A model decision needs an exact, nontrivial source excerpt, not a reason it invented."""
    return bool(isinstance(quote, str) and 2 <= len(quote.strip()) <= 500 and quote.strip() in original)

"""Present the saved collection for one run and wave in the research workbench."""
from __future__ import annotations

import io
import json
import threading
from bisect import bisect_right
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
from urllib.parse import urlencode, urlsplit

from . import archive, store
from .feedback_policy import split_comments
from .measurement_semantics import (
    _count_number, _point_price, _price_currency_audit,
    _sales_display_constraints, _sales_display_units,
)
from .raw_evidence_word import _sanitize_auth


XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PLATFORM_LABELS = {
    "bilibili": "B站", "douyin": "抖音", "xiaohongshu": "小红书", "weibo": "微博", "zhihu": "知乎",
    "kuaishou": "快手", "taobao": "淘宝", "tmall": "天猫", "jd": "京东", "import": "导入数据",
    "synthetic_fixture": "模拟回测",
}
PRODUCT_COLUMNS = (
    ("商品名称", "name", 42), ("价格", "price_display", 14), ("销量", "sales_display", 19),
    ("类别", "category", 18), ("链接", "url", 55), ("平台", "platform_label", 14),
    ("采集时间", "collected_at", 25), ("币种", "currency", 12), ("销量口径", "sales_basis", 18),
    ("销量周期", "sales_window", 16), ("证据编号", "evidence_id", 25),
)
COMMENT_COLUMNS = (
    ("平台", "platform_label", 14), ("视频/帖子", "parent_title", 36), ("来源链接", "source_url", 55),
    ("评论时间", "published_at", 25), ("评论原文", "text", 64), ("评论层级", "comment_level", 12),
    ("回复对象编号", "parent_comment_id", 24), ("评论编号", "native_comment_id", 24),
    ("父内容编号", "parent_id", 24), ("采集时间", "collected_at", 25), ("清洗状态", "cleaning_status", 14),
    ("证据编号", "evidence_id", 25),
)
PRICE_BANDS = ("低于 ¥20", "¥20–49.99", "¥50–99.99", "¥100–199.99", "¥200 以上")
CHART_PRICE_THRESHOLDS = (5, 10, 20, 30, 50, 100)
CHART_PRICE_BANDS = ("0–5 元", "5–10 元", "10–20 元", "20–30 元", "30–50 元", "50–100 元", "100 元以上")
CNY = {"CNY", "RMB", "人民币", "元"}
SALES_UNITS = {
    "units": "units", "units_sold": "units", "units_sold_display": "units", "件": "units", "pieces": "units",
    "purchasers": "purchasers", "purchasers_display": "purchasers", "people": "purchasers", "buyers": "purchasers",
    "orders": "orders", "orders_display": "orders", "订单": "orders",
}
SALES_LABELS = {"units": "销售件数", "purchasers": "付款人数", "orders": "订单数", "unspecified": "平台展示数量"}
UNKNOWN = {"", "unknown", "unspecified", "none", "unavailable"}
_JSON_CACHE = {}
_JSON_CACHE_LOCK = threading.RLock()
_JSON_CACHE_LIMIT = 48


class CollectionReadError(Exception):
    """The requested saved collection is unreadable."""


def _read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        return data
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise CollectionReadError("当前批次的采集文件无法读取") from exc


def _read_cached(path):
    try:
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
    except FileNotFoundError:
        return None
    with _JSON_CACHE_LOCK:
        if key in _JSON_CACHE:
            return _JSON_CACHE[key]
    value = _read(path)
    with _JSON_CACHE_LOCK:
        if len(_JSON_CACHE) >= _JSON_CACHE_LIMIT:
            _JSON_CACHE.pop(next(iter(_JSON_CACHE)))
        _JSON_CACHE[key] = value
    return value


def _public_url(value):
    if not isinstance(value, str):
        return None
    url = _sanitize_auth(value.strip())
    try:
        parsed = urlsplit(url)
        if parsed.scheme in {"http", "https"} and parsed.hostname:
            return url
    except ValueError:
        pass
    return None


def _label(row):
    platform = str(row.get("platform") or "")
    return row.get("platform_label") or PLATFORM_LABELS.get(platform, platform or "未标注平台")


def _parents(videos):
    result = {}
    for row in videos:
        raw = row.get("raw") or {}
        for identity in (row.get("id"), raw.get("bvid"), raw.get("aweme_id"), raw.get("note_id"), row.get("source_url")):
            if identity:
                result[(_label(row), str(identity))] = row
    return result


def _comment(row, parents, cleaning):
    parent_id = row.get("video_id") or row.get("product_id") or row.get("parent_id")
    parent = (parents.get((_label(row), str(parent_id)))
              or parents.get((_label(row), str(row.get("source_url")))) or {})
    checked = cleaning.get(row.get("evidence_id"), {})
    keep = checked.get("keep") if checked.get("analysis_method") != "pending" else None
    original = row.get("original_text_raw") if not row.get("privacy_redactions") else None
    return {
        "platform": row.get("platform"), "platform_label": _label(row),
        "parent_title": row.get("parent_title") or parent.get("title") or row.get("product_name"),
        "parent_id": parent_id, "parent_comment_id": row.get("parent_comment_id"),
        "comment_level": row.get("comment_level", 1), "native_comment_id": row.get("native_comment_id") or row.get("id"),
        "text": _sanitize_auth(original or row.get("original_text") or row.get("text") or ""),
        "source_url": _public_url(row.get("source_url") or parent.get("source_url") or parent.get("url")),
        "published_at": row.get("published_at"), "collected_at": row.get("collected_at"),
        "cleaning_status": "保留" if keep is True else "排除" if keep is False else "待清洗",
        "evidence_id": row.get("evidence_id"),
    }


def _product_category(row):
    return row.get("category") or "未分类"


def _product(row):
    sales_metric = row.get("sales_metric")
    is_sales = sales_metric not in {"views", "views_display_not_sales"}
    sales = row.get("sales") if is_sales else None
    sales_text = row.get("sales_raw") if is_sales else None
    price, price_text = row.get("price"), row.get("price_raw")
    sales_basis = {"purchasers_display": "平台付款人数", "units_sold_display": "平台已售量"}.get(sales_metric)
    if not sales_basis and (sales is not None or sales_text not in (None, "")):
        sales_basis = "原始口径未标注"
    return {
        "name": _sanitize_auth(row.get("name") or row.get("title") or ""),
        "price": price, "price_text": price_text, "price_display": price if price is not None else price_text,
        "currency": row.get("currency") or row.get("price_currency"),
        "sales": sales, "sales_text": sales_text,
        "sales_display": sales_text if sales_text not in (None, "") else sales,
        "sales_metric": sales_metric, "sales_basis": sales_basis, "sales_window": row.get("sales_window"),
        "sales_is_lower_bound": row.get("sales_is_lower_bound") is True,
        "category": _product_category(row), "url": _public_url(row.get("source_url") or row.get("url")),
        "platform": row.get("platform"), "platform_label": _label(row),
        "collected_at": row.get("collected_at"), "evidence_id": row.get("evidence_id"),
    }


def _group(values):
    return [{"label": label, "count": count} for label, count in Counter(values).most_common()]


def _price_bands(rows):
    counts = Counter(bisect_right((20, 50, 100, 200), row["price"]) for row in rows
                     if isinstance(row["price"], (int, float)) and not isinstance(row["price"], bool)
                     and row["price"] >= 0 and str(row["currency"] or "CNY").upper() in {"CNY", "RMB", "人民币", "元"})
    return [{"label": label, "count": counts[index]} for index, label in enumerate(PRICE_BANDS)]


def _chart_price(row):
    price = _point_price(row.get("price"))
    raw = row.get("price_raw")
    currency = row.get("currency") or row.get("price_currency")
    if price is None or str(currency or "CNY").strip().upper() not in CNY:
        return None
    if raw not in (None, "") and _point_price(raw) != price:
        return None
    if _price_currency_audit(raw, currency or "CNY", row.get("price_currency"))["reasons"]:
        return None
    if {"price", "price_raw", "currency", "price_currency"}.intersection(row.get("measurement_conflicts") or {}):
        return None
    return price


def _chart_price_band(price):
    return bisect_right(CHART_PRICE_THRESHOLDS, price) if price is not None else None


def _chart_sales(row):
    platform = str(row.get("platform") or "").strip()
    metric = str(row.get("sales_metric") or "unspecified").strip().casefold()
    unit = str(row.get("sales_unit") or "").strip().casefold()
    window = str(row.get("sales_window") or "unspecified").strip().casefold()
    raw = row.get("sales_raw")
    value = _count_number(row.get("sales"))
    if (platform.casefold() in UNKNOWN or value is None or not value.is_integer()
            or raw not in (None, "") and _count_number(raw) != value):
        return None
    if metric in {"views", "views_display_not_sales", "gmv", "revenue", "ambiguous_multiple_purchaser_labels"}:
        return None
    declarations = {SALES_UNITS[item] for item in (metric, unit) if item in SALES_UNITS}
    declarations.update(_sales_display_units(raw))
    if len(declarations) > 1:
        return None
    family = next(iter(declarations), "unspecified")
    source = str(row.get("source_id") or "").strip()
    field = str(row.get("sales_source_field") or "").strip()
    if family == "unspecified" and not (source and field):
        return None
    constraints = _sales_display_constraints(raw)
    if (row.get("sales_is_upper_bound") or row.get("sales_is_approximate")
            or constraints["upper_bound"] or constraints["approximate"]):
        return None
    sales_fields = {"sales", "sales_raw", "sales_metric", "sales_unit", "sales_window",
                    "sales_period_start", "sales_period_end", "sales_is_lower_bound", "sales_is_upper_bound", "sales_is_approximate"}
    if sales_fields.intersection(row.get("measurement_conflicts") or {}):
        return None
    if window in UNKNOWN:
        window = "unspecified"
    start, end = row.get("sales_period_start"), row.get("sales_period_end")
    mode = ("lower_bound" if row.get("sales_is_lower_bound") or constraints["lower_bound"]
            else "displayed" if family == "unspecified" else "exact")
    # Unknown periods or units are only pooled inside the same saved source field.
    source_scope = (source, field) if window == "unspecified" or family == "unspecified" else ()
    key = (platform, _label(row), metric, family, window, start or "", end or "", mode, source_scope)
    return key, int(value)


def _commerce_charts(rows):
    price_counts = Counter()
    category_totals = Counter()
    category_prices = defaultdict(Counter)
    groups = defaultdict(list)
    mode_counts = Counter()
    for row in rows:
        category = _product_category(row)
        category_totals[category] += 1
        price = _chart_price(row)
        band = _chart_price_band(price)
        if band is None:
            continue
        price_counts[band] += 1
        category_prices[category][band] += 1
        sales = _chart_sales(row)
        if sales is None:
            continue
        key, value = sales
        _, _, _, family, _, _, _, mode, _ = key
        revenue = None
        if (family == "units" and mode == "exact" and not row.get("price_is_conditional")
                and not row.get("price_conditions")):
            revenue = Decimal(str(price)) * value
        groups[key].append((band, value, revenue))
        mode_counts[mode] += 1

    priced_count = sum(price_counts.values())
    sales_groups = []
    for key, values in groups.items():
        platform, label, metric, family, window, start, end, mode, source_scope = key
        sales = Counter()
        revenue = Counter()
        product_counts = Counter()
        revenue_product_counts = Counter()
        for band, amount, estimate in values:
            product_counts[band] += 1
            sales[band] += amount
            if estimate is not None:
                revenue[band] += estimate
                revenue_product_counts[band] += 1
        revenue_sample_count = sum(revenue_product_counts.values())
        sales_total, revenue_total = sum(sales.values()), sum(revenue.values())
        sales_groups.append({
            "id": sha256(json.dumps(key, ensure_ascii=False).encode("utf-8")).hexdigest()[:16],
            "platform": platform, "platform_label": label, "sales_metric": metric,
            "metric_label": SALES_LABELS[family], "sales_window": window, "mode": mode,
            "sales_period_start": start or None, "sales_period_end": end or None,
            "sales_source_field": source_scope[1] if source_scope and source_scope[1] else None,
            "product_count": len(values), "revenue_product_count": revenue_sample_count,
            "sales_total": sales_total, "estimated_revenue_total": float(revenue_total) if revenue_sample_count else None,
            "bands": [{"label": label, "product_count": product_counts[index], "sales": sales[index],
                       "revenue_product_count": revenue_product_counts[index],
                       "sales_share": sales[index] / sales_total if sales_total else None,
                       "estimated_revenue": float(revenue[index]) if revenue_sample_count else None,
                       "revenue_share": float(revenue[index] / revenue_total) if revenue_total else None}
                      for index, label in enumerate(CHART_PRICE_BANDS)],
        })
    sales_groups.sort(key=lambda row: (-row["product_count"], row["platform"], row["sales_metric"], row["sales_window"], row["mode"]))
    return {
        "priced_product_count": priced_count,
        "price_bands": [{"label": label, "product_count": price_counts[index],
                         "product_share": price_counts[index] / priced_count if priced_count else None}
                        for index, label in enumerate(CHART_PRICE_BANDS)],
        "category_price_bands": [
            {"category": category, "total": total, "priced_count": sum(category_prices[category].values()),
             "bands": [{"id": index, "label": label, "count": category_prices[category][index]}
                       for index, label in enumerate(CHART_PRICE_BANDS)]}
            for category, total in category_totals.most_common(12)
        ],
        "sales_groups": sales_groups,
        "sales_coverage": {"priced_product_count": priced_count, "exact_product_count": mode_counts["exact"],
                           "displayed_product_count": mode_counts["displayed"],
                           "lower_bound_product_count": mode_counts["lower_bound"],
                           "excluded_product_count": priced_count - sum(mode_counts.values())},
    }


def _source(row):
    keys = ("platform", "channel", "kind", "status", "phase", "record_count", "actual_comments", "collected_at", "message")
    return {**{key: _sanitize_auth(row[key]) for key in keys if key in row}, "platform_label": _label(row)}


def read_collection(run_id, wave, category=None, offset=0, limit=24, export_kind=None, *, price_band=None):
    state = store.get(run_id)
    root = archive.resolve_run_path(state)
    bundle_path = root / f"bundle_w{wave}.json"
    bundle = _read_cached(bundle_path)
    stage = next((item for item in state.get("stages", []) if item.get("key") == f"collection_wave{wave}"), {})
    status = stage.get("status") or ("completed" if bundle is not None else "pending")
    progress = (state.get("collection_progress") or {}).get(f"wave{wave}", {})
    sources = [_source(row) for row in (bundle or {}).get("sources", [])]
    comments, _ = split_comments(bundle or {})
    all_product_rows = (bundle or {}).get("products", [])
    product_rows = [row for row in all_product_rows if _product_category(row) == category] if category else all_product_rows
    if price_band is not None and export_kind != "comments":
        product_rows = [row for row in product_rows if _chart_price_band(_chart_price(row)) == price_band]
    synthetic = bool(state.get("synthetic") or (bundle or {}).get("synthetic"))
    research_track = (state.get("settings") or {}).get("research_track")
    if export_kind == "products":
        return [_product(row) for row in product_rows], synthetic, research_track
    comment_rows = []
    if comments:
        parents = _parents(bundle.get("videos", []))
        try:
            cleaning = _read_cached(root / f"cleaning_w{wave}.json") or {}
        except CollectionReadError:
            cleaning = {}  # A damaged derived view must not hide the source comments.
        checked = {row["evidence_id"]: row for row in cleaning.get("rows", []) if row.get("evidence_id")}
        records = comments if export_kind == "comments" else comments[offset:offset + limit]
        comment_rows = [_comment(row, parents, checked) for row in records]
    if export_kind == "comments":
        return comment_rows, synthetic, research_track
    base = f"/api/v1/research/runs/{run_id}/collection"
    product_query = {"wave": wave}
    if category:
        product_query["category"] = category
    if price_band is not None:
        product_query["price_band"] = price_band
    query = urlencode(product_query)
    products = [_product(row) for row in product_rows]
    return store.json_safe({
        "run_id": run_id, "project_id": state.get("project_id"), "wave": wave, "synthetic": synthetic,
        "status": status, "message": _sanitize_auth(stage.get("message") or ""), "available": bundle is not None,
        "sources": sources, "progress": [_source(row) for row in progress.values()],
        "social": {"total": len(comments), "platforms": _group(_label(row) for row in comments), "rows": comment_rows},
        "ecommerce": {"total": len(products), "all_total": len(all_product_rows), "category": category,
                      "price_band": price_band,
                      "categories": _group(_product_category(row) for row in all_product_rows),
                      "platforms": _group(row["platform_label"] for row in products), "price_bands": _price_bands(products),
                      "charts": _commerce_charts(product_rows),
                      "rows": products[offset:offset + limit]},
        "downloads": {"comments": f"{base}/comments.xlsx?wave={wave}" if comments else None,
                      "products": f"{base}/products.xlsx?{query}" if products else None},
    })


def collection_workbook(kind, rows, *, wave, synthetic, research_track=None):
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    from .reports import _xlsx_cell

    book = Workbook()
    sheet = book.active
    sheet.title, columns = ("评论明细", COMMENT_COLUMNS) if kind == "comments" else ("商品明细", PRODUCT_COLUMNS)
    link_key = "source_url" if kind == "comments" else "url"
    link_column = next(index for index, (_, key, _) in enumerate(columns, 1) if key == link_key)
    sheet.append([label for label, _, _ in columns])
    for row_index, row in enumerate(rows, 2):
        values = [row.get(key) for _, key, _ in columns]
        cleaned = [ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value for value in values]
        sheet.append([_xlsx_cell(value) if value is not None else None for value in cleaned])
        if row.get(link_key):
            link_cell = sheet.cell(row_index, link_column)
            link_cell.hyperlink = row[link_key]
            link_cell.style = "Hyperlink"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for index, (_, _, width) in enumerate(columns, 1):
        cell = sheet.cell(1, index)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="173C4B")
        sheet.column_dimensions[get_column_letter(index)].width = width
    alignment = Alignment(vertical="top", wrap_text=True)
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = alignment
    info = book.create_sheet("采集信息")
    if research_track == "product":
        info.append(["研究类型", "单品深研"])
    else:
        info.append(["波次", wave])
    info.append(["数据性质", "模拟回测" if synthetic else "真实来源"])
    info.append(["记录数", len(rows)])
    if kind == "products":
        info.append(["说明", "销量按平台原样展示。付款人数、售出量和未标注口径分别保留，空白表示未采集。"])
    info.column_dimensions["A"].width = 18
    info.column_dimensions["B"].width = 78
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()

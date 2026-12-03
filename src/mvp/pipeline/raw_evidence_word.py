"""Complete human-readable source evidence, separate from analysis reports.

This module never opens a research database or discovers a snapshot. Callers
provide already verified source records and optional parent content. Word files
are split into bounded volumes, but no row or source text is sampled/truncated.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import tempfile
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus


FORMAT_VERSION = "raw_evidence_word_v3_source_only"
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PHASE_NAMES = {
    "uncleaned": "清洗前原始数据", "raw": "清洗前原始数据",
    "retained": "清洗后保留原始数据", "removed": "清洗剔除原始数据",
    "undecided": "清洗状态待确认原始数据",
    "excluded_archive": "已停用来源归档原始数据",
}
TYPE_NAMES = {"comments": "评论", "products": "商品", "videos": "发布内容", "survey": "问卷答卷", "records": "记录"}
_PROCESS_KEYS = {
    "keep", "reason", "duplicate_of", "themes", "pain_points", "sentiment", "severity", "confidence",
    "analysis_method", "analysis_text_truncated", "research_context_policy", "context_relevance", "context_reason",
    "context_quote", "parent_quote", "parent_product_relevance", "consumer_expectations", "same_text_as",
    "text_repetition_flag", "pain_points_raw", "consumer_expectation_candidates", "consumer_expectation_audit",
    "consumer_expectation_audit_status", "cleaned_text", "relevant", "category_corrected", "category_correction_applied",
    "suggested_category", "attribute_consistency", "attribute_notes", "category_application_audit",
    "category_assignment", "content_relevance", "content_relevance_model", "content_relevance_reason",
    "relevance", "relevance_reason", "relevance_model", "relevance_basis", "scope_evidence", "scope_evidence_valid",
    "relevance_reason_basis_conflict", "requires_heritage_evidence", "analysis_category", "category_application",
}
_INTERNAL_PARENT_KEYS = {"_raw_evidence_parent", "_parent_content", "research_parent_context"}
_IMPORT_PROCESS_KEYS = (_PROCESS_KEYS - {"reason", "themes", "sentiment", "severity", "confidence"}) | {
    "parent_heritage_quote", "parent_relevance_model", "comment_semantic_status", "usable_as_research_finding",
    "original_failed_scope_evidence", "quote_correction_audit", "quote_correction_attempt_count",
    "quote_correction_accepted", "approved_for_comments", "reviewed_at", "review_scope",
    "scope_review_method", "scope_title_matches", "association_status", "qualification_status",
    "exclusion_reasons", "imported_evidence_semantics",
}
_NATIVE_SUMMARY_ORIGINS = {"bilibili_native_ai_summary", "douyin_native_ai_summary", "douyin_native_ai_chapters"}
_AUTH_KEYS = {"xsec_token", "access_token", "refresh_token", "authorization", "cookie", "cookies", "api_key", "apikey",
              "password", "headers", "storage_state", "csrf_token", "x-csrf-token", "token", "signature", "secret"}
_SOURCE_FIELDS = {
    "platform": "平台", "collected_at": "采集时间", "published_at": "发布时间",
    "source_url": "来源链接", "evidence_id": "证据编号", "id": "原记录编号",
    "source_id": "来源批次", "source_row": "原始行号", "source_version": "来源版本",
    "imported_at": "导入时间", "source_imported_at": "来源导入时间", "historical": "历史数据标记",
    "synthetic": "合成数据标记", "source_category": "来源原始分类", "parent_evidence_id": "父内容证据编号",
}


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"), allow_nan=False)


def _sanitize_auth(value):
    """Redact authentication material only; retain business fields and text."""
    if isinstance(value, dict):
        # In the explicit survey contract, headers means original question
        # labels, not HTTP headers. Authentication headers nested in source
        # records remain excluded normally.
        survey_set = value.get("record_type") == "survey" and isinstance(value.get("records"), list)
        return {k: _sanitize_auth(v) for k, v in value.items()
                if str(k).lower() not in _AUTH_KEYS or (survey_set and k == "headers" and isinstance(v, dict))}
    if isinstance(value, list):
        return [_sanitize_auth(v) for v in value]
    if not isinstance(value, str):
        return value
    value = re.sub(r"sk-[A-Za-z0-9_-]{12,}", "[认证信息已脱敏]", value)
    if value.lower().startswith(("https://", "http://")):
        # Keep each non-secret URL byte as saved: parsing/re-encoding a full
        # query would rewrite Chinese, spaces, percent escapes, and ordering.
        before_fragment, fragment_mark, fragment = value.partition("#")
        base, query_mark, query = before_fragment.partition("?")
        parts = query.split("&") if query_mark else []
        kept = [part for part in parts if unquote_plus(part.partition("=")[0]).lower() not in _AUTH_KEYS]
        authority_start = base.find("://") + 3
        authority_end = base.find("/", authority_start)
        if authority_end < 0:
            authority_end = len(base)
        authority = base[authority_start:authority_end]
        has_userinfo = "@" in authority
        if len(kept) == len(parts) and not has_userinfo:
            return value
        if has_userinfo:
            base = base[:authority_start] + authority.rsplit("@", 1)[-1] + base[authority_end:]
        value = (base + ("?" + "&".join(kept) if query_mark and kept else "")
                 + (fragment_mark + fragment if fragment_mark else ""))
    return value


def _display(value: Any) -> str:
    if value is None:
        return "未采集"
    if isinstance(value, str) and value == "":
        return "原值为空字符串"
    if isinstance(value, (dict, list, tuple)):
        value = _json(value)
    elif isinstance(value, bool):
        value = "true" if value else "false"
    else:
        value = str(value)
    # XML 1.0 cannot store these characters; make every such byte visible
    # rather than silently deleting it from the human-readable source export.
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", lambda m: "\\u%04x" % ord(m.group()), value)


def _rows(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [copy.deepcopy(r) if isinstance(r, dict) else {"value": copy.deepcopy(r)} for r in value]


def _raw(row: dict) -> dict:
    value = row.get("raw")
    return value if isinstance(value, dict) else {}


def _import_source_view(value):
    """Project imported collector wrappers to source fields for Word only.

    The opt-in import keeps complete old normalized records in raw and
    import_observations for audit. Those wrappers also contain old model gates;
    a raw container does not make their judgements platform source data.
    Preserve originals and native tags, without mutating the audit snapshots.
    """
    if isinstance(value, list):
        return [_import_source_view(item) for item in value]
    if not isinstance(value, dict):
        return value
    native_summary = value.get("summary_origin") in _NATIVE_SUMMARY_ORIGINS
    wrapper = "evidence_id" in value or "source_adapter" in value
    return {key: _import_source_view(item) for key, item in value.items()
            if key not in _IMPORT_PROCESS_KEYS and key not in _INTERNAL_PARENT_KEYS
            and not str(key).startswith("_raw_evidence")
            and (key not in {"category", "broad_category"} or not wrapper)
            and (key not in {"summary", "summary_origin"} or native_summary)}


def _first(row: dict, names: tuple[str, ...], *, raw_first=False):
    sources = (_raw(row), row) if raw_first else (row, _raw(row))
    for source in sources:
        for key in names:
            if source.get(key) is not None and source.get(key) != "":
                return source[key], ("raw." if source is _raw(row) else "") + key
    return None, None


def _parent_lookup(parents: Any) -> dict[str, dict]:
    lookup = {}
    values = parents.values() if isinstance(parents, dict) else parents if isinstance(parents, list) else []
    if isinstance(parents, dict):
        lookup.update({str(k): v for k, v in parents.items() if isinstance(v, dict)})
    for parent in values:
        if isinstance(parent, dict):
            for key in ("id", "evidence_id", "source_url", "url"):
                if parent.get(key) is not None:
                    lookup[str(parent[key])] = parent
    return lookup


def _parent_for(row: dict, lookup: dict[str, dict]):
    for key in ("_raw_evidence_parent", "_parent_content"):
        if isinstance(row.get(key), dict):
            return row[key]
    for key in ("parent_evidence_id", "product_id", "source_url"):
        parent = lookup.get(str(row.get(key)))
        if parent is not None:
            return parent
    return None


def plan_raw_evidence_documents(stage, payload, rows=None, *, max_records_per_volume=100) -> list[dict]:
    """Return immutable volume plans without reading/writing any files.

    Explicit input contract: ``payload['_raw_evidence_sets']`` is a list of
    ``{phase, record_type, records, parents?}`` dictionaries. ``parents`` may be
    a list or a map keyed by parent ID/evidence ID/URL. A record may instead
    carry ``_raw_evidence_parent``. These parent objects are displayed once per
    parent group per volume, never once for every comment.

    Without explicit sets, collection payloads expose all products/videos/
    comments; cleaning rows split strictly into keep=true, keep=false, and
    undecided. Unsupported analysis stages return no raw-evidence documents.
    """
    if isinstance(max_records_per_volume, bool) or not isinstance(max_records_per_volume, int) or max_records_per_volume < 1:
        raise ValueError("max_records_per_volume must be a positive integer")
    payload = payload if isinstance(payload, dict) else {}
    explicit = payload.get("_raw_evidence_sets")
    sets = []
    if explicit is not None:
        if not isinstance(explicit, list):
            raise ValueError("_raw_evidence_sets must be a list")
        for item in explicit:
            if not isinstance(item, dict) or item.get("phase") not in PHASE_NAMES or item.get("record_type") not in TYPE_NAMES:
                raise ValueError("Invalid raw-evidence phase or record type")
            if not isinstance(item.get("records"), list):
                raise ValueError("Raw-evidence records must be a list")
            sets.append(copy.deepcopy(item))
    elif str(stage).startswith("collection"):
        sets = [{"phase": "uncleaned", "record_type": key, "records": _rows(payload.get(key)), "parents": payload.get("videos", [])}
                for key in ("products", "videos", "comments") if isinstance(payload.get(key), list)]
    elif str(stage).startswith("videos"):
        sets = [{"phase": "uncleaned", "record_type": "videos", "records": _rows(rows if rows is not None else payload.get("videos", payload.get("rows", [])))}]
    elif str(stage).startswith(("cleaning", "products_cleaning")):
        records = _rows(rows if rows is not None else payload.get("rows", []))
        kind = "products" if str(stage).startswith("products_cleaning") else "comments"
        for phase, value in (("retained", True), ("removed", False), ("undecided", None)):
            part = [r for r in records if (r.get("keep") is value if value is not None else not isinstance(r.get("keep"), bool))]
            if part or phase != "undecided":
                sets.append({"phase": phase, "record_type": kind, "records": part, "parents": payload.get("_raw_evidence_parents", payload.get("videos", []))})
    elif str(stage) == "survey":
        records = _rows(rows if rows is not None else payload.get("rows", []))
        sets = [{"phase": "uncleaned", "record_type": "survey", "records": records}]
    plans = []
    for set_index, item in enumerate(sets, 1):
        records = _rows(item["records"])
        count = len(records)
        volume_count = max(1, (count + max_records_per_volume - 1) // max_records_per_volume)
        for volume in range(volume_count):
            start = volume * max_records_per_volume
            plans.append({"phase": item["phase"], "record_type": item["record_type"], "set_index": set_index,
                          "volume": volume + 1, "volume_count": volume_count, "total_records": count,
                          "start_record": start + 1 if count else 0, "end_record": min(start + max_records_per_volume, count),
                          "records": records[start:start + max_records_per_volume], "parents": copy.deepcopy(item.get("parents", {})),
                          "headers": copy.deepcopy(item.get("headers", {})),
                          "label": copy.deepcopy(item.get("label")),
                          "data_scope": item.get("data_scope", "market_source")})
    return plans


def plan_survey_matrices(plan, *, question_columns_per_table=6):
    """Lay out source answers only, never normalized analysis labels/codes.

    Survey input: ``record.id`` is the source respondent number,
    ``record.submitted_at`` the exact source submission time, and ``record.raw``
    maps original column IDs to original values. ``headers``
    maps those same IDs to their complete original question text.
    """
    if isinstance(question_columns_per_table, bool) or not isinstance(question_columns_per_table, int) or not 1 <= question_columns_per_table <= 8:
        raise ValueError("question_columns_per_table must be an integer from 1 to 8")
    records = plan.get("records", [])
    headers = plan.get("headers") if isinstance(plan.get("headers"), dict) else {}
    columns = list(headers)
    seen = set(columns)
    for record in records:
        for key in _raw(record):
            if key not in seen:
                columns.append(key); seen.add(key)
    matrices = []
    for start in range(0, len(columns), question_columns_per_table):
        group = columns[start:start + question_columns_per_table]
        values = []
        for record in records:
            respondent_id = record.get("id")
            answers = _raw(record)
            values.append([respondent_id, record.get("submitted_at"), *[answers.get(key) for key in group]])
        matrices.append({"question_columns": group, "headers": {key: headers.get(key) for key in group},
                         "matrix_headers": ["原A列 序号 id", "原B列 提交时间 submitted_at", *[str(key) for key in group]],
                         "rows": values})
    return matrices


def _document(title):
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    doc = Document()
    section = doc.sections[0]
    section.page_width = Cm(21); section.page_height = Cm(29.7)
    section.top_margin = Cm(1.8); section.bottom_margin = Cm(1.8)
    section.left_margin = Cm(2.0); section.right_margin = Cm(2.0)
    for name in ("Normal", "Title", "Subtitle", "Heading 1", "Heading 2", "Heading 3"):
        style = doc.styles[name]
        style.font.name = "Microsoft YaHei"; style.font.color.rgb = RGBColor(0, 0, 0)
        style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        style.paragraph_format.space_after = Pt(4)
    for border in doc.styles.element.xpath(".//w:pBdr"):
        border.getparent().remove(border)
    doc.styles["Normal"].font.size = Pt(9)
    doc.styles["Title"].font.size = Pt(20)
    doc.styles["Heading 1"].font.size = Pt(13)
    doc.styles["Heading 2"].font.size = Pt(11)
    doc.add_paragraph(re.sub(r"[^\w\s\u4e00-\u9fff]", " ", str(title)), "Title")
    return doc


def _table(doc, entries, *, headers=("原始字段", "原始内容")):
    from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    table = doc.add_table(rows=1, cols=2)
    table.autofit = False
    table.columns[0].width = Cm(3.8); table.columns[1].width = Cm(13.2)
    for i, text in enumerate(headers):
        table.rows[0].cells[i].text = text
    for key, value in entries:
        cells = table.add_row().cells
        cells[0].text = str(key); cells[1].text = _display(value)
    for index, row in enumerate(table.rows):
        for ci, cell in enumerate(row.cells):
            cell.width = Cm(3.8 if ci == 0 else 13.2)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            props = cell._tc.get_or_add_tcPr()
            shade = OxmlElement("w:shd"); shade.set(qn("w:fill"), "173C4B" if index == 0 else ("F0F5F7" if index % 2 == 0 else "FFFFFF")); props.append(shade)
            borders = OxmlElement("w:tcBorders")
            for edge in ("top", "left", "bottom", "right"):
                border = OxmlElement("w:" + edge)
                for k, v in (("val", "single"), ("sz", "4"), ("color", "D9D9D9")):
                    border.set(qn("w:" + k), v)
                borders.append(border)
            props.append(borders)
            margins = OxmlElement("w:tcMar")
            for edge in ("top", "left", "bottom", "right"):
                margin = OxmlElement("w:" + edge); margin.set(qn("w:w"), "85"); margin.set(qn("w:type"), "dxa"); margins.append(margin)
            props.append(margins)
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.space_after = Pt(2)
                paragraph.paragraph_format.line_spacing = 1.05
                paragraph.paragraph_format.keep_with_next = index == 0
                for run in paragraph.runs:
                    run.font.size = Pt(9); run.font.color.rgb = RGBColor.from_string("FFFFFF" if index == 0 else "14262F")
        if index == 0:
            repeat = OxmlElement("w:tblHeader"); row._tr.get_or_add_trPr().append(repeat)
        # Body rows deliberately may split across pages: a long original must
        # never be clipped or moved as an indivisible page-sized block.
    doc.add_paragraph()


def _source_entries(row, kind):
    if row.get("source_adapter") == "museum_sample_v1":
        row = _import_source_view(row)
        if kind == "videos" and isinstance(row.get("original_publication_fields"), dict):
            # Imported wrappers may have two nested raw levels. The adapter's
            # source-only publication projection contains the actual desc,
            # rather than a model summary or an inherited cleaned caption.
            row["raw"] = {**_raw(row), **row["original_publication_fields"]}
    entries = []
    core = ("platform", "collected_at", "published_at", "source_url")
    core_lines = []
    for field in core:
        value = row.get(field)
        core_lines.append(_SOURCE_FIELDS[field] + " " + field + "  " + _display(value))
    entries.append(("来源与时间", "\n".join(core_lines)))
    # Original platform timestamps remain separate from normalized top-level
    # fields, with their exact source names and values (including Unix units).
    for field in ("published_at", "time", "ctime", "create_time", "created_at", "publish_time", "pubdate"):
        if field in _raw(row):
            entries.append(("发布时间原始来源 raw." + field, _raw(row)[field]))
    rendered = set(core)
    provenance = {key: row[key] for key in _SOURCE_FIELDS if key not in rendered and key in row}
    if provenance:
        entries.append(("来源追溯字段 原值", provenance)); rendered.update(provenance)
    raw_native = copy.deepcopy(_raw(row))
    if kind == "comments":
        original, source_field = _first(row, ("original_text", "text", "content", "comment"))
        duplicate_fields = [key for key in ("text", "original_text", "content", "comment") if key in row and row[key] == original]
        native_fields = ["raw." + key for key in ("text", "original_text", "content", "comment") if key in raw_native and raw_native[key] == original]
        for field in native_fields:
            raw_native.pop(field[4:])
        rendered.update(duplicate_fields)
        source_names = duplicate_fields + native_fields
        entries.append(("评论原文 " + (" ".join(source_names) or source_field or "未采集"), original))
        if source_field and not source_field.startswith("raw."):
            rendered.add(source_field)
        if "follow_up_text" in row:
            entries.append(("追评原文 follow_up_text", row["follow_up_text"])); rendered.add("follow_up_text")
    elif kind in ("videos", "products"):
        name, name_key = _first(row, ("title", "name", "product_name"), raw_first=True)
        caption, caption_key = _first(row, ("description", "desc", "caption", "video_caption", "published_caption", "content_text"), raw_first=True)
        for value, names, key, label in ((name, ("title", "name", "product_name"), name_key, "发布标题原文 " if kind == "videos" else "商品名称原文 "),
                                         (caption, ("description", "desc", "caption", "video_caption", "published_caption", "content_text"), caption_key, "发布文案原文 " if kind == "videos" else "商品文案原文 ")):
            duplicates = [k for k in names if k in row and row[k] == value]
            native_names = ["raw." + k for k in names if k in raw_native and raw_native[k] == value]
            for native in native_names:
                raw_native.pop(native[4:])
            rendered.update(duplicates)
            # Keep the actual chosen source field first for unambiguous labels.
            source_names = list(dict.fromkeys(([key] if key else []) + duplicates + native_names))
            entries.append((label + (" ".join(source_names) or "未采集"), value))
    # Native fields represented in the labelled original-text rows above are
    # not copied again. Every remaining native field is preserved verbatim.
    if raw_native:
        entries.append(("采集器保留的全部原始字段 raw", raw_native))
    other = {k: v for k, v in row.items() if k not in rendered and k not in _PROCESS_KEYS and k not in _INTERNAL_PARENT_KEYS and k != "raw" and not k.startswith("_raw_evidence")}
    if other:
        entries.append(("其余已保存字段 原值", other))
    return entries


def _audit_entries(row):
    audit = {key: row[key] for key in row if key in _PROCESS_KEYS}
    entries = []
    # Context adapters deliberately keep every AI/cleaning judgement outside
    # the source record. Do not discard these namespaced fields as internals.
    processing = row.get("_raw_evidence_processing")
    if isinstance(processing, dict) and processing:
        entries.append(("独立机器清洗处理字段 _raw_evidence_processing", processing))
    if audit:
        entries.append(("顶层兼容机器处理字段", audit))
    return entries


def _matrix_table(doc, headings, rows):
    """Compact repeating-answer matrix with readable fixed identity columns."""
    from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    count = len(headings)
    table = doc.add_table(rows=1, cols=count)
    table.autofit = False
    if count > 2:
        widths = [1.4, 3.2] + [(17.0 - 4.6) / (count - 2)] * (count - 2)
    else:
        widths = [2.4, 14.6]
    for ci, heading in enumerate(headings):
        table.rows[0].cells[ci].text = str(heading)
        table.columns[ci].width = Cm(widths[ci])
    for values in rows:
        cells = table.add_row().cells
        for ci, value in enumerate(values):
            cells[ci].text = _display(value)
    for ri, row in enumerate(table.rows):
        for ci, cell in enumerate(row.cells):
            cell.width = Cm(widths[ci])
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            props = cell._tc.get_or_add_tcPr()
            shade = OxmlElement("w:shd"); shade.set(qn("w:fill"), "173C4B" if ri == 0 else ("F0F5F7" if ri % 2 == 0 else "FFFFFF")); props.append(shade)
            borders = OxmlElement("w:tcBorders")
            for edge in ("top", "left", "bottom", "right"):
                border = OxmlElement("w:" + edge)
                for key, value in (("val", "single"), ("sz", "4"), ("color", "D9D9D9")):
                    border.set(qn("w:" + key), value)
                borders.append(border)
            props.append(borders)
            margins = OxmlElement("w:tcMar")
            for edge in ("top", "left", "bottom", "right"):
                margin = OxmlElement("w:" + edge); margin.set(qn("w:w"), "65"); margin.set(qn("w:type"), "dxa"); margins.append(margin)
            props.append(margins)
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.space_after = Pt(2)
                paragraph.paragraph_format.line_spacing = 1.0
                paragraph.paragraph_format.keep_with_next = ri == 0
                for run in paragraph.runs:
                    run.font.size = Pt(8.5); run.font.color.rgb = RGBColor.from_string("FFFFFF" if ri == 0 else "14262F")
        if ri == 0:
            repeat = OxmlElement("w:tblHeader"); row._tr.get_or_add_trPr().append(repeat)
    doc.add_paragraph()


def _render_survey(doc, plan):
    records = plan["records"]
    if not records:
        doc.add_paragraph("本组没有原始答卷记录，未生成示例数据。")
        return
    doc.add_paragraph("下列矩阵保留源表全部原列。源表A列对应受访序号 id，B列对应原提交时间 submitted_at，分别固定展示；其余原列仅从 raw 原始字段取值，完整列名或题目原文列在各组表前。不补原值，不以归一化年龄或职业代码代替原答案。未采集值显示为“未采集”，原空字符串显示为“原值为空字符串”，原文本中的空白保持原样。")
    references = [[r.get("id"), r.get("evidence_id")] for r in records]
    doc.add_heading("受访记录来源索引", 1)
    _matrix_table(doc, ["原A列 序号 id", "证据编号 evidence_id"], references)
    matrices = plan_survey_matrices(plan)
    if not matrices:
        doc.add_paragraph("未提供A列和B列以外的原始字段。本文件不把归一化记录当作原答卷。")
        _matrix_table(doc, ["原A列 序号 id", "原B列 提交时间 submitted_at"], [[row[0], record.get("submitted_at")] for row, record in zip(references, records)])
        return
    for group_index, matrix in enumerate(matrices, 1):
        doc.add_heading(f"原始答卷列组 {group_index}", 1)
        _table(doc, [(str(key), matrix["headers"].get(key)) for key in matrix["question_columns"]], headers=("原始列", "完整列名或题目原文"))
        _matrix_table(doc, matrix["matrix_headers"], matrix["rows"])


def _render_records(doc, plan, kind):
    lookup = _parent_lookup(plan.get("parents"))
    groups = OrderedDict()
    for offset, row in enumerate(plan["records"], plan["start_record"]):
        parent = _parent_for(row, lookup) if kind == "comments" else None
        key = (str(parent.get("platform", "")), str(parent.get("evidence_id", parent.get("id", parent.get("source_url", ""))))) if parent else ("", "unlinked")
        groups.setdefault(key, {"parent": parent, "records": []})["records"].append((offset, row))
    if not groups:
        doc.add_paragraph("本组没有记录，未生成示例数据。")
    for group_index, group in enumerate(groups.values(), 1):
        parent = group["parent"]
        if kind == "comments":
            doc.add_heading(f"父内容组 {group_index}", 1)
            if parent is not None:
                _table(doc, _source_entries(parent, "videos"))
            else:
                doc.add_paragraph("未提供可核对的完整父内容记录。发布文案未采集，不使用AI总结或评论清洗引文代替。")
        for number, row in group["records"]:
            doc.add_heading(TYPE_NAMES[kind] + f"记录 {number}", 2)
            _table(doc, _source_entries(row, kind))
            # The phase identifies the existing cleaning group, but AI
            # judgements, rewritten text, rankings and explanations belong in
            # the frontend.  They must never enter a source-only Word export.


def _write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.stem + "_", suffix=".part", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def make_raw_evidence_documents(output_dir, stage, title, payload, rows=None, *, max_records_per_volume=100):
    """Create complete source-only Word volumes and a readable index.

    Artifacts match the pipeline's id/name/path/media_type/sha256/stage schema.
    This function changes files in output_dir only; it never mutates inputs,
    stores, scores, source snapshots, or cleaning decisions.
    """
    payload = _sanitize_auth(payload) if isinstance(payload, dict) else {}
    rows = _sanitize_auth(rows) if rows is not None else None
    plans = plan_raw_evidence_documents(stage, payload, rows, max_records_per_volume=max_records_per_volume)
    if not plans:
        return []
    output = Path(output_dir).resolve(); output.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^\w\-]+", "_", str(stage), flags=re.UNICODE).strip("._")[:70] or "stage"
    synthetic = payload.get("synthetic") is True or payload.get("mode") == "backtest" or any(r.get("synthetic") is True for plan in plans for r in plan["records"])
    artifacts = []; index_rows = []
    for plan in plans:
        phase = plan["phase"]; kind = plan["record_type"]
        label = PHASE_NAMES[phase] + " " + TYPE_NAMES[kind]
        doc = _document(str(title) + " " + label + f" 第{plan['volume']}卷 共{plan['volume_count']}卷")
        if synthetic:
            doc.add_paragraph("模拟回测数据 仅供流程验证 不作为真实市场研究证据")
        if plan.get("label"):
            doc.add_paragraph(str(plan["label"]))
        if plan.get("data_scope") == "operation_input":
            doc.add_paragraph("本文件仅记录本阶段实际操作输入，不含市场原始样本，不用分析结论补充原始数据。")
        doc.add_paragraph(f"本文件展示{label}，共{plan['total_records']}条，本卷为第{plan['start_record']}至{plan['end_record']}条。所有原文完整保留，不抽样、不改写、不截断。未采集字段明确标注。")
        doc.add_paragraph("发布时间与采集时间分开列示；平台原生AI总结保留其来源，不作为发布文案。文件按实际清洗状态分组，仅展示原始记录；机器判断、改写文本和分析结论在软件前端查看。认证令牌和Cookie已脱敏，原研究快照不受此导出影响。")
        if kind == "survey":
            _render_survey(doc, plan)
        else:
            _render_records(doc, plan, kind)
        filename = f"{slug}_原始明细_{phase}_{kind}_组{plan['set_index']:02d}_卷{plan['volume']:03d}.docx"
        target = output / filename
        stream = io.BytesIO(); doc.save(stream); _write_atomic(target, stream.getvalue())
        artifact = {"id": f"{slug}-raw-{plan['set_index']}-{phase}-{kind}-{plan['volume']}", "name": filename,
                    "path": str(target), "media_type": DOCX_MEDIA_TYPE, "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                    "stage": str(stage), "synthetic": synthetic, "raw_evidence": True, "format_version": FORMAT_VERSION,
                    "word_content": "raw_source_only", "data_scope": plan.get("data_scope", "market_source"),
                    "phase": phase, "record_type": kind, "record_count": len(plan["records"]),
                    "record_range": [plan["start_record"], plan["end_record"]], "volume": plan["volume"], "volume_count": plan["volume_count"]}
        artifacts.append(artifact)
        index_rows.append({key: artifact[key] for key in ("id", "name", "sha256", "phase", "record_type", "record_count", "record_range", "volume", "volume_count")})
    # The stage's existing structured JSON remains unique for snapshot readers.
    # A human-readable Markdown index avoids introducing a second JSON artifact.
    index_path = output / f"{slug}_原始明细索引.md"
    index = ["# " + str(title) + " 原始明细索引", "", "格式 " + FORMAT_VERSION,
             "", "全部原文完整保留，不抽样、不截断；认证秘密已脱敏。机器判断和分析结论在软件前端查看。", "",
             "|阶段状态|记录类型|分卷|记录范围|条数|Word文件|SHA256|", "|---|---|---|---|---:|---|---|"]
    for row in index_rows:
        start, end = row["record_range"]
        index.append(f"|{PHASE_NAMES[row['phase']]}|{TYPE_NAMES[row['record_type']]}|{row['volume']}/{row['volume_count']}|{start}至{end}|{row['record_count']}|[{row['name']}]({row['name']})|{row['sha256']}|")
    _write_atomic(index_path, ("\n".join(index) + "\n").encode("utf-8"))
    artifacts.append({"id": f"{slug}-raw-index", "name": index_path.name, "path": str(index_path), "media_type": "text/markdown",
                      "sha256": hashlib.sha256(index_path.read_bytes()).hexdigest(), "stage": str(stage), "synthetic": synthetic,
                      "raw_evidence": True, "format_version": FORMAT_VERSION, "word_content": "raw_source_only"})
    return artifacts

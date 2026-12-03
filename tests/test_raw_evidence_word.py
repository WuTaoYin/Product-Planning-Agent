"""Complete source evidence is distinct from summarized analytic reports."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from mvp.pipeline.raw_evidence_word import _audit_entries, _display, _sanitize_auth, _source_entries, make_raw_evidence_documents, plan_raw_evidence_documents, plan_survey_matrices


def all_doc_text(path):
    from docx import Document
    doc = Document(path)
    text = [p.text for p in doc.paragraphs]
    text.extend(cell.text for table in doc.tables for row in table.rows for cell in row.cells)
    return "\n".join(text)


def test_collection_plans_every_type_and_every_row_without_mutating():
    payload = {"products": [{"id": "p"}], "videos": [{"id": "v"}], "comments": [{"id": str(i)} for i in range(205)]}
    before = copy.deepcopy(payload)
    plans = plan_raw_evidence_documents("collection_wave1", payload, max_records_per_volume=100)
    comments = [p for p in plans if p["record_type"] == "comments"]
    assert [len(p["records"]) for p in comments] == [100, 100, 5]
    assert [r["id"] for p in comments for r in p["records"]] == [str(i) for i in range(205)]
    assert [(p["start_record"], p["end_record"]) for p in comments] == [(1,100),(101,200),(201,205)]
    assert payload == before


def test_cleaning_never_treats_missing_or_numeric_decisions_as_removed():
    plans = plan_raw_evidence_documents("cleaning_wave1", {"rows": [{"id":"a","keep":True},{"id":"b","keep":False},{"id":"c"},{"id":"d","keep":1}]})
    assert {p["phase"]: [r["id"] for r in p["records"]] for p in plans} == {"retained":["a"],"removed":["b"],"undecided":["c","d"]}
    assert plan_raw_evidence_documents("wave1", {"ranking":[{"category":"x"}]}) == []


def test_explicit_sets_and_empty_groups_are_retained():
    payload = {"_raw_evidence_sets":[{"phase":"uncleaned","record_type":"comments","records":[]}]}
    plans = plan_raw_evidence_documents("custom_stage", payload)
    assert len(plans) == 1 and plans[0]["start_record"] == 0 and plans[0]["end_record"] == 0
    with pytest.raises(ValueError):
        plan_raw_evidence_documents("x", {"_raw_evidence_sets":[{"phase":"../bad","record_type":"comments","records":[]}]})
    with pytest.raises(ValueError):
        plan_raw_evidence_documents("x", {}, max_records_per_volume=True)


def test_word_preserves_complete_originals_dates_and_omits_machine_results(tmp_path):
    text = "原始评论开头\n" + "原文不应截断" * 900 + "独有末尾标记"
    payload = {"rows":[{"id":"c1","evidence_id":"E1","platform":"bilibili","original_text":text,"text":text,
                         "cleaned_text":"这是机器清洗版本","keep":True,"reason":"原样保存的处理原因","published_at":"2020-01-02",
                         "collected_at":"2026-11-10","raw":{"custom_field":"完整原生字段","content":text}},
                        {"id":"c2","text":"已剔除的完整原文","keep":False,"published_at":None,"collected_at":"2026-11-10"}]}
    original = copy.deepcopy(payload)
    artifacts = make_raw_evidence_documents(tmp_path, "cleaning_wave1", "评论处理", payload)
    retained = next(a for a in artifacts if a.get("phase") == "retained")
    removed = next(a for a in artifacts if a.get("phase") == "removed")
    retained_text = all_doc_text(retained["path"])
    removed_text = all_doc_text(removed["path"])
    assert text in retained_text and "独有末尾标记" in retained_text
    assert "这是机器清洗版本" not in retained_text and "原样保存的处理原因" not in retained_text
    assert "机器清洗处理记录" not in retained_text
    assert "custom_field" in retained_text and "完整原生字段" in retained_text
    assert "2020-01-02" in retained_text and "2026-11-10" in retained_text
    assert "已剔除的完整原文" in removed_text and "未采集" in removed_text
    assert payload == original
    for artifact in artifacts:
        assert artifact["sha256"] == hashlib.sha256(Path(artifact["path"]).read_bytes()).hexdigest()
        assert artifact["word_content"] == "raw_source_only"


def test_parent_caption_grouped_once_and_ai_summary_never_becomes_caption(tmp_path):
    parent = {"id":"v1","evidence_id":"V1","platform":"bilibili","title":"来源标题","raw":{"description":"唯一父内容完整文案"},
              "summary":"AI生成的总结绝不能冒充发布文案","collected_at":"2026-11-10"}
    payload = {"comments":[{"id":"c1","text":"评论一","product_id":"v1"},{"id":"c2","text":"评论二","product_id":"v1"}], "videos":[parent]}
    artifacts = make_raw_evidence_documents(tmp_path,"collection_wave1","原始采集",payload)
    comment_doc = next(a for a in artifacts if a.get("record_type") == "comments")
    text = all_doc_text(comment_doc["path"])
    # One parent context block serves every comment in the same source group.
    assert text.count("发布文案原文 raw.description") == 1
    assert "唯一父内容完整文案" in text and "评论一" in text and "评论二" in text
    assert "AI生成的总结绝不能冒充发布文案" in text  # preserved as a saved field, not relabelled as original caption
    index = next(Path(a["path"]).read_text(encoding="utf-8") for a in artifacts if a["media_type"] == "text/markdown")
    assert "原始明细索引" in index
    assert sum(a["record_count"] for a in artifacts if a.get("record_type") == "comments") == 2
    assert not any(a["media_type"] == "application/json" for a in artifacts)


def test_summary_only_video_has_missing_original_caption(tmp_path):
    payload={"videos":[{"id":"v","title":"标题","summary":"仅有AI总结","collected_at":"2026-11-10"}]}
    artifacts=make_raw_evidence_documents(tmp_path,"collection_wave1","来源",payload)
    text=all_doc_text(next(a["path"] for a in artifacts if a.get("record_type")=="videos"))
    assert "发布文案原文 未采集" in text and "仅有AI总结" in text


def test_control_characters_are_visible_not_silently_dropped(tmp_path):
    payload={"comments":[{"id":"c","text":"开头\x01末尾"}]}
    artifacts=make_raw_evidence_documents(tmp_path,"collection_wave1","来源",payload)
    text=all_doc_text(next(a["path"] for a in artifacts if a.get("record_type")=="comments"))
    assert r"开头\u0001末尾" in text


@pytest.mark.parametrize("value, expected", [
    (None, "未采集"), ("", "原值为空字符串"), (0, "0"),
    (False, "false"), (" \t ", " \t "), ("\n  \n", "\n  \n"),
])
def test_original_value_display_distinguishes_missing_empty_zero_false_and_whitespace(value, expected):
    assert _display(value) == expected


def test_only_authentication_secrets_are_redacted():
    source = {"text":"文化IP期望保留原文", "IP":"文物IP", "user_id":"source-user", "xsec_token":"private-value",
              "raw":{"Cookie":"private-cookie", "source_url":"https://example.test/note?xsec_token=private-token&id=123", "age":"19-25"}}
    safe = _sanitize_auth(source)
    assert safe["text"] == source["text"] and safe["IP"] == "文物IP" and safe["user_id"] == "source-user"
    assert safe["raw"]["age"] == "19-25" and "id=123" in safe["raw"]["source_url"]
    assert "private" not in str(safe)
    assert source["xsec_token"] == "private-value"


@pytest.mark.parametrize("url", [
    "https://example.test/文物 路径?q=中文 空格&path=%2Fmuseum%2fitem&dup=1&dup=2#原片段",
    "https://example.test/path?empty=&literal=hello+world&encoded=%20%2F&bare&",
    "HTTPS://Example.test/原路径?text=你好 世界&route=%2F文物#片段",
])
def test_url_without_auth_is_preserved_exactly(url):
    assert _sanitize_auth(url) == url


def test_url_auth_redaction_preserves_other_query_literal_order_and_encoding():
    url = "https://example.test/文物 路径?q=中文 空格&token=private&path=%2Fmuseum%2fitem&dup=1&dup=2&%61ccess_token=hidden&bare#原片段"
    expected = "https://example.test/文物 路径?q=中文 空格&path=%2Fmuseum%2fitem&dup=1&dup=2&bare#原片段"
    assert _sanitize_auth(url) == expected
    assert _sanitize_auth("https://user:private@Example.test/路径?path=%2F 原值#片段") == "https://Example.test/路径?path=%2F 原值#片段"
    assert _sanitize_auth("https://example.test/a?token=private") == "https://example.test/a"


@pytest.mark.parametrize("normalized", [None, "", "2024年 原时间"])
def test_original_publication_times_never_fill_or_relabel_normalized_time(normalized):
    raw = {"published_at":"源发布时间", "time":1700000000, "ctime":0, "other_field":"完整保留"}
    row = {"platform":"bilibili", "collected_at":"采集时间值", "published_at":normalized, "raw":raw}
    entries = dict(_source_entries(row, "comments"))
    assert "发布时间 published_at  " + _display(normalized) in entries["来源与时间"]
    assert "源发布时间" not in entries["来源与时间"]
    assert entries["发布时间原始来源 raw.published_at"] == "源发布时间"
    assert entries["发布时间原始来源 raw.time"] == 1700000000
    assert entries["发布时间原始来源 raw.ctime"] == 0
    assert entries["采集器保留的全部原始字段 raw"] == raw


def test_word_shows_native_unix_time_with_exact_source_field(tmp_path):
    payload = {"comments":[{"id":"c", "platform":"bilibili", "text":"原评论", "published_at":None,
                "collected_at":"2026-11-10", "raw":{"time":1700000000}}]}
    artifacts = make_raw_evidence_documents(tmp_path, "collection_wave1", "原始采集", payload)
    target = next(a["path"] for a in artifacts if a.get("record_type") == "comments")
    text = all_doc_text(target)
    assert "发布时间 published_at  未采集" in text
    assert "发布时间原始来源 raw.time\n1700000000" in text
    assert "采集时间 collected_at  2026-11-10" in text


def test_namespaced_processing_is_kept_in_audit_and_out_of_original_fields():
    processing = {"keep":False,"reason":"未通过范围审核","custom_judgement":{"decision":"original audit value"}}
    row={"id":"c","text":"原始评论","keep":False,"_raw_evidence_processing":processing}
    entries = _audit_entries(row)
    assert entries[0][1] == processing
    assert "_raw_evidence_processing" in entries[0][0]
    assert "custom_judgement" not in str(_source_entries(row,"comments"))
    assert row["_raw_evidence_processing"] is processing


def test_museum_import_nested_wrapper_excludes_old_ai_judgements_without_mutation(tmp_path):
    parent = {"id":"v", "evidence_id":"v-source", "platform":"douyin",
              "title":"博物馆冰箱贴原标题", "source_adapter":"museum_sample_v1",
              "summary":"旧模型摘要不进原始Word", "summary_origin":"deepseek",
              "raw":{"relevance_model":"旧审核模型不可导出", "scope_evidence":"旧机器摘录不可导出",
                     "raw":{"desc":"平台文案原文\n保留换行和标签#博物馆", "relevance":"旧机器状态不可导出",
                            "sentiment":"平台原生标签保留", "time":None}},
              "import_observations":[{"relevance_reason":"旧理由不可导出", "quote_correction_audit":{"note":"旧引文修正不可导出"},
                                      "title":"原观察标题", "raw":{"desc":"原观察文案"}}]}
    comment = {"id":"c", "text":"评论原文一个字都不改", "product_id":"v",
               "source_adapter":"museum_sample_v1", "parent_heritage_quote":"旧父引用不可导出",
               "raw":{"text":"评论原文一个字都不改", "parent_relevance_model":"旧父审核不可导出"}}
    payload = {"videos":[parent], "comments":[comment]}
    before = copy.deepcopy(payload)
    artifacts = make_raw_evidence_documents(tmp_path, "collection_wave1", "真实导入原始记录", payload)
    text = all_doc_text(next(a["path"] for a in artifacts if a.get("record_type")=="comments"))
    for forbidden in ["旧审核模型不可导出","旧机器摘录不可导出","旧机器状态不可导出",
                      "旧理由不可导出","旧引文修正不可导出","旧父引用不可导出","旧父审核不可导出","旧模型摘要不进原始Word"]:
        assert forbidden not in text
    for original in ["评论原文一个字都不改","平台文案原文","保留换行和标签#博物馆",
                     "平台原生标签保留","原观察标题","原观察文案"]:
        assert original in text
    assert payload == before
    assert all(a["format_version"]=="raw_evidence_word_v3_source_only" for a in artifacts)


def test_museum_import_native_platform_ai_summary_remains_identified_source():
    row = {"source_adapter":"museum_sample_v1", "raw":{"summary":"平台官方总结原文",
           "summary_origin":"bilibili_native_ai_summary", "relevance_reason":"机器判断不展示"}}
    entries = str(_source_entries(row, "videos"))
    assert "平台官方总结原文" in entries and "bilibili_native_ai_summary" in entries
    assert "机器判断不展示" not in entries


def test_word_omits_namespaced_and_compat_ai_results_but_keeps_native_source(tmp_path):
    native = {"content":"平台原始内容", "sentiment":"平台自带的原始标签", "score":4.8}
    parent = {"id":"v", "title":"平台标题", "summary":"平台原生AI总结原文", 
              "summary_origin":"bilibili_native_ai_summary", "raw":{"description":"发布文案"}}
    row = {"id":"c", "text":"评论原文", "product_id":"v", "raw":native,
           "cleaned_text":"机器改写文本不能导出", "severity":"模型严重度不能导出",
           "category_assignment":{"reason":"模型分类解释不能导出"}, "keep":True,
           "_raw_evidence_processing":{"reason":"独立机器判断不能导出", "custom":"不能导出的处理结果"}}
    before = copy.deepcopy(row)
    outputs=make_raw_evidence_documents(tmp_path,"cleaning","清洗原始记录",{
        "_raw_evidence_sets":[{"phase":"retained","record_type":"comments","records":[row],"parents":[parent]}]})
    target=next(a for a in outputs if a.get("record_type")=="comments")
    content=all_doc_text(target["path"])
    assert "评论原文" in content and "平台自带的原始标签" in content and "4.8" in content
    assert "平台原生AI总结原文" in content and "bilibili_native_ai_summary" in content
    for result in ("机器改写文本不能导出","模型严重度不能导出","模型分类解释不能导出",
                   "独立机器判断不能导出","不能导出的处理结果"):
        assert result not in content
    assert target["word_content"] == "raw_source_only"
    assert row == before


def test_operation_word_carries_actual_input_without_claiming_market_samples(tmp_path):
    source={"category":"全国博物馆及文物衍生品", "actual_user_choice":"毛绒玩偶"}
    payload={"_raw_evidence_sets":[{"phase":"raw", "record_type":"records", "records":[source],
               "label":"已登记的实际用户输入", "data_scope":"operation_input"}]}
    outputs=make_raw_evidence_documents(tmp_path,"selection","选品操作输入",payload)
    target=next(a for a in outputs if a.get("record_type")=="records")
    content=all_doc_text(target["path"])
    assert "已登记的实际用户输入" in content and "不含市场原始样本" in content
    assert "全国博物馆及文物衍生品" in content and "毛绒玩偶" in content
    assert target["data_scope"] == "operation_input"


def test_survey_matrix_preserves_every_original_column_and_uses_only_raw_answers():
    headers = {f"Q{i}":f"完整题目原文{i}" for i in range(14)}
    record = {"id":"原序号42","submitted_at":"原始提交时间字符串","age_code":"normalized-not-an-answer",
              "raw":{**{f"Q{i}":str(i) for i in range(14)},"Q0":None,"EXTRA":"来源新增字段"}}
    before=copy.deepcopy(record)
    plans=plan_raw_evidence_documents("survey",{"_raw_evidence_sets":[{"phase":"raw","record_type":"survey","headers":headers,"records":[record]}]})
    matrices=plan_survey_matrices(plans[0])
    assert [len(m["question_columns"]) for m in matrices] == [6,6,3]
    assert [key for m in matrices for key in m["question_columns"]] == [*headers,"EXTRA"]
    assert matrices[0]["rows"][0][:3] == ["原序号42","原始提交时间字符串",None]
    assert matrices[2]["rows"][0][-1] == "来源新增字段"
    assert "normalized-not-an-answer" not in str(matrices)
    assert record == before


def test_survey_missing_raw_does_not_turn_normalized_codes_into_source_answers():
    matrix=plan_survey_matrices({"records":[{"id":"1","submitted_at":"原时间","age_code":"2","occupation_code":"1"}],"headers":{"H":"原始年龄题"}})
    assert matrix[0]["rows"] == [["1","原时间",None]]


def test_survey_missing_or_empty_original_identity_is_not_replaced_with_row_number():
    matrices = plan_survey_matrices({"start_record":101, "headers":{"G":"原题"}, "records":[
        {"id":None, "submitted_at":"", "raw":{"G":0}},
        {"id":"", "submitted_at":None, "raw":{"G":False}},
    ]})
    assert matrices[0]["rows"] == [[None, "", 0], ["", None, False]]


def test_auth_redaction_preserves_survey_question_headers_not_http_headers():
    source={"_raw_evidence_sets":[{"phase":"raw","record_type":"survey","headers":{"G":"完整原始问题"},
              "records":[{"id":"1","raw":{"G":"原答复","headers":{"Cookie":"secret"}}}]}]}
    result=_sanitize_auth(source)
    item=result["_raw_evidence_sets"][0]
    assert item["headers"] == {"G":"完整原始问题"}
    assert item["records"][0]["raw"] == {"G":"原答复"}


def test_survey_word_has_complete_headers_and_compact_source_matrix(tmp_path):
    question="完整问题原文"*40+"题目末尾标记"
    payload={"_raw_evidence_sets":[{"phase":"raw","record_type":"survey","headers":{"G":question,"H":"职业原题"},
                "records":[{"id":"源序号5","submitted_at":"2024/12/31 23:59:58","evidence_id":"survey:5",
                            "age_code":"normalized-secret-code","raw":{"G":"原值","H":None}}]}]}
    artifacts=make_raw_evidence_documents(tmp_path,"survey","问卷原始答卷",payload)
    target=next(a["path"] for a in artifacts if a.get("record_type")=="survey")
    text=all_doc_text(target)
    assert question in text and "题目末尾标记" in text
    assert "源序号5" in text and "2024/12/31 23:59:58" in text and "survey:5" in text
    assert "原值" in text and "未采集" in text
    assert "normalized-secret-code" not in text
    from docx import Document
    doc=Document(target)
    matrix=next(t for t in doc.tables if len(t.columns)==4)
    assert len(matrix.rows)==2
    assert matrix.rows[0]._tr.xpath("./w:trPr/w:tblHeader")


def test_survey_word_preserves_source_empty_values_and_metadata_columns(tmp_path):
    from docx import Document

    columns = {"C":"原用时列", "D":"原来源列", "E":"原来源详情", "F":"原IP列", "G":"原答卷字段"}
    record = {"id":"源序号5", "submitted_at":"原提交时间", "evidence_id":"survey:5",
              "raw":{"C":None, "D":"", "E":0, "F":False, "G":" \t "}}
    payload = {"_raw_evidence_sets":[{"phase":"raw", "record_type":"survey", "headers":columns, "records":[record]}]}
    original = copy.deepcopy(payload)
    artifacts = make_raw_evidence_documents(tmp_path, "survey", "问卷原始答卷", payload)
    target = next(a["path"] for a in artifacts if a.get("record_type") == "survey")
    doc = Document(target)
    matrix = next(table for table in doc.tables if len(table.columns) == 7)
    assert [cell.text for cell in matrix.rows[0].cells] == ["原A列 序号 id", "原B列 提交时间 submitted_at", *columns]
    assert [cell.text for cell in matrix.rows[1].cells] == ["源序号5", "原提交时间", "未采集", "原值为空字符串", "0", "false", " \t "]
    text = all_doc_text(target)
    assert "源表全部原列" in text and "源表A列" in text and "B列" in text
    assert "原来源详情" in text and "原IP列" in text
    assert "归一化年龄或职业代码代替原答案" in text
    assert payload == original

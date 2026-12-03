"""Complete evidence hydration is read-only, source-bound, and explicit."""
import copy
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile
from xml.sax.saxutils import escape

import pytest

from mvp.pipeline.raw_evidence_context import load_raw_evidence_context
from mvp.pipeline import raw_evidence_context


def write_bundle(root, *, wave=1, products=None, comments=None, videos=None):
    bundle = {"products": products or [], "comments": comments or [], "videos": videos or []}
    path = root / f"bundle_w{wave}.json"
    path.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")
    return bundle, path, hashlib.sha256(path.read_bytes()).hexdigest()


def parent(platform="bilibili", identifier="native-1", evidence="v-1"):
    return {"id": identifier, "evidence_id": evidence, "platform": platform, "title": "原始标题",
            "summary": "发布文案而非官方总结", "summary_origin": "video_caption", "content_basis": "video_caption",
            "raw": {"description": "完整发布文案", "published_at": 1700000000}}


def comment(identifier="c-1", *, platform="bilibili", product_id="native-1"):
    return {"id": identifier, "evidence_id": identifier, "platform": platform, "product_id": product_id,
            "original_text": "原文" * 500, "text": "原文" * 500, "raw": {"content": "原文" * 500}}


def test_collection_hydrates_all_comments_and_parent_context_without_mutating_inputs(tmp_path):
    products = [{"id": "p-1", "evidence_id": "p-1", "name": "原商品", "price": 0}]
    bundle, path, digest = write_bundle(tmp_path, products=products, comments=[comment()], videos=[parent()])
    state = {"analysis_repair_history": [{"collection_files": [{"wave": 1, "path": str(path), "sha256": digest}]}]}
    payload = {"product_count": 1, "comment_count": 1, "video_count": 1}
    before = copy.deepcopy((state, payload, products)); original_bytes = path.read_bytes()
    result = load_raw_evidence_context(state, tmp_path, "collection_wave1", payload, rows=products)
    assert result["counts"] == {"products.raw": 1, "comments.raw": 1}
    record = result["sets"][1]["records"][0]
    assert record["original_text"] == bundle["comments"][0]["original_text"]
    assert record["_raw_evidence_parent"]["raw"]["description"] == "完整发布文案"
    assert record["_raw_evidence_parent"]["summary_origin"] == "video_caption"
    assert result["sources"] == [{"path": str(path.resolve()), "sha256": digest, "kind": "bundle"}]
    assert (state, payload, products) == before and path.read_bytes() == original_bytes
    record["raw"]["content"] = "changed returned copy"
    assert json.loads(path.read_text(encoding="utf-8"))["comments"][0]["raw"]["content"] != record["raw"]["content"]


@pytest.mark.parametrize("stage", ["collection_wave2", "videos_wave2"])
def test_second_wave_reads_its_own_bundle(tmp_path, stage):
    write_bundle(tmp_path, videos=[parent(evidence="v-wrong")])
    _, _, digest = write_bundle(tmp_path, wave=2, videos=[parent(evidence="v-right")])
    result = load_raw_evidence_context({}, tmp_path, stage, {}, rows=[] if stage.startswith("collection") else None)
    assert result["sources"][0]["sha256"] == digest
    if stage.startswith("videos"):
        assert result["sets"][0]["records"][0]["evidence_id"] == "v-right"


def test_registered_collection_hash_mismatch_never_falls_back(tmp_path):
    _, path, _ = write_bundle(tmp_path)
    state = {"analysis_repair_history": [{"collection_files": [{"wave": 1, "path": str(path), "sha256": "0" * 64}]}]}
    with pytest.raises(ValueError, match="SHA256"):
        load_raw_evidence_context(state, tmp_path, "collection_wave1", {})


def test_latest_repair_binding_supersedes_older_binding(tmp_path):
    _, path, digest = write_bundle(tmp_path)
    state = {"analysis_repair_history": [
        {"collection_files": [{"wave": 1, "path": str(path), "sha256": "0" * 64}]},
        {"collection_files": [{"wave": 1, "path": str(path), "sha256": digest}]},
    ]}
    assert load_raw_evidence_context(state, tmp_path, "collection_wave1", {})["sources"][0]["sha256"] == digest


def test_outside_collection_path_is_rejected(tmp_path):
    root = tmp_path / "run"; root.mkdir()
    _, outside, digest = write_bundle(tmp_path)
    write_bundle(root)
    state = {"analysis_repair_history": [{"collection_files": [{"wave": 1, "path": str(outside), "sha256": digest}]}]}
    with pytest.raises(ValueError, match="越出"):
        load_raw_evidence_context(state, root, "collection_wave1", {})


def test_absent_legacy_fixture_bundle_has_explicit_empty_context(tmp_path):
    result = load_raw_evidence_context({}, tmp_path, "collection_wave1", {}, [])
    assert result["sets"] == [] and result["sources"] == [] and result["counts"] == {}
    assert result["availability"] == "no_verified_original_inputs"
    state = {"artifacts": [{"stage": "collection_wave1", "raw_evidence_sources": [
        {"path": str(tmp_path / "bundle_w1.json"), "sha256": "0" * 64, "kind": "bundle"}]}]}
    with pytest.raises(ValueError, match="缺失"):
        load_raw_evidence_context(state, tmp_path, "collection_wave1", {})


def test_existing_invalid_bundle_cannot_silently_fall_back(tmp_path):
    (tmp_path / "bundle_w1.json").write_text("bad json", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON"):
        load_raw_evidence_context({}, tmp_path, "collection_wave1", {})


@pytest.mark.parametrize("content", [[], {"products": []}])
def test_existing_bundle_requires_all_three_record_arrays(tmp_path, content):
    (tmp_path / "bundle_w1.json").write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(ValueError):
        load_raw_evidence_context({}, tmp_path, "collection_wave1", {})


@pytest.mark.parametrize("rows,payload", [([], {}), (None, {"product_count": 2}), (None, {"comment_count": True})])
def test_collection_rows_and_counts_must_match_source(tmp_path, rows, payload):
    write_bundle(tmp_path, products=[{"id": "p", "evidence_id": "p"}])
    with pytest.raises(ValueError, match="不一致"):
        load_raw_evidence_context({}, tmp_path, "collection_wave1", payload, rows)


def test_cleaning_splits_full_original_rows_and_keeps_processing_separate(tmp_path):
    originals = [comment("c-1"), comment("c-2"), comment("c-3")]
    write_bundle(tmp_path, comments=originals, videos=[parent()])
    decisions = [{**originals[0], "keep": True, "reason": "保留", "text": "AI处理文本", "parent_evidence_id": "v-1"},
                 {**originals[1], "keep": False, "reason": "无效"},
                 {**originals[2], "keep": True, "analysis_method": "pending", "reason": "待判定"}]
    before = copy.deepcopy(decisions)
    result = load_raw_evidence_context({}, tmp_path, "cleaning_wave1", {"rows": decisions})
    assert result["counts"] == {"comments.retained": 1, "comments.removed": 1, "comments.undecided": 1}
    record = result["sets"][0]["records"][0]
    assert record["original_text"] == originals[0]["original_text"] and record["text"] == originals[0]["text"]
    assert record["keep"] is True
    assert record["_raw_evidence_processing"]["reason"] == "保留"
    assert record["_raw_evidence_processing"]["cleaned_text"] == "AI处理文本"
    assert record["_raw_evidence_parent"]["evidence_id"] == "v-1"
    assert decisions == before


def test_product_cleaning_does_not_replace_observed_name_price_or_category(tmp_path):
    original = {"id": "p", "evidence_id": "p", "name": "原商品名", "price": 10, "category": "原类别"}
    write_bundle(tmp_path, products=[original])
    decision = {**original, "name": "AI名称", "price": 99, "category": "AI类别", "keep": False, "reason": "排除"}
    result = load_raw_evidence_context({}, tmp_path, "products_cleaning_wave1", {"rows": [decision]})
    record = result["sets"][1]["records"][0]
    assert (record["name"], record["price"], record["category"]) == ("原商品名", 10, "原类别")
    assert record["_raw_evidence_processing"]["price"] == 99


@pytest.mark.parametrize("kind", ["missing", "duplicate", "changed_original"])
def test_cleaning_identity_and_original_integrity_are_enforced(tmp_path, kind):
    original = comment();write_bundle(tmp_path, comments=[original], videos=[parent()])
    decisions = [{**original, "keep": True}]
    if kind == "missing": decisions = []
    elif kind == "duplicate": decisions.append(copy.deepcopy(decisions[0]))
    else: decisions[0]["original_text"] = "改写原文"
    with pytest.raises(ValueError):
        load_raw_evidence_context({}, tmp_path, "cleaning_wave1", {"rows": decisions})


def test_parent_matching_is_platform_scoped_and_invalid_explicit_parent_is_rejected(tmp_path):
    first, second = parent(), parent("xiaohongshu", evidence="v-2")
    source = comment(platform="xiaohongshu")
    write_bundle(tmp_path, comments=[source], videos=[first, second])
    result = load_raw_evidence_context({}, tmp_path, "collection_wave1", {})
    assert result["sets"][1]["records"][0]["_raw_evidence_parent"]["evidence_id"] == "v-2"
    with pytest.raises(ValueError, match="父内容"):
        load_raw_evidence_context({}, tmp_path, "cleaning_wave1", {"rows": [{**source, "keep": True, "parent_evidence_id": "v-1"}]})


def test_existing_raw_sources_are_verified_against_current_content(tmp_path):
    _, path, digest = write_bundle(tmp_path)
    state = {"artifacts": [{"stage": "collection_wave1", "raw_evidence_sources": [
        {"path": str(path), "sha256": digest, "kind": "bundle"}]}]}
    load_raw_evidence_context(state, tmp_path, "collection_wave1", {}, verify_existing=True)
    path.write_text(json.dumps({"products": [], "comments": [], "videos": [], "changed": True}))
    with pytest.raises(ValueError, match="漂移"):
        load_raw_evidence_context(state, tmp_path, "collection_wave1", {}, verify_existing=True)


def tiny_questionnaire(path):
    header = {"A": "序号", "B": "提交答卷时间", "C": "所用时间", "D": "来源", "E": "来源详情", "F": "来自IP",
              "G": "1、性别", "H": "2、年龄", "I": "30、IP/品牌知名度"}
    answers = [{"A": "7", "B": "2026-11-01", "C": "1秒", "D": "direct", "E": "private_source", "F": "private_ip", "G": "1", "H": "2", "I": "0"},
               {"A": "9", "B": "2026-11-02", "G": "2", "H": "", "I": "1"}]
    def xmlrow(number, values):
        return '<row r="'+str(number)+'">'+''.join('<c r="'+key+str(number)+'" t="inlineStr"><is><t>'+escape(value)+'</t></is></c>' for key,value in values.items())+'</row>'
    xml = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><dimension ref="A1:I1048576"/><sheetData>'+xmlrow(1,header)+''.join(xmlrow(i+2,row) for i,row in enumerate(answers))+'</sheetData></worksheet>'
    with ZipFile(path,"w") as archive:archive.writestr('xl/worksheets/sheet1.xml',xml)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_survey_full_original_codes_use_bound_xlsx_and_preserve_missing_values(tmp_path):
    root=tmp_path/'run';root.mkdir();path=tmp_path/'questionnaire.xlsx';digest=tiny_questionnaire(path)
    normalized=[{"id":"1","age_code":"2"},{"id":"2","age_code":None}]
    payload={"rows":normalized,"synthetic":False,"source":{"path":str(path),"sha256":digest,"evidence_id":"survey-source"}}
    result=load_raw_evidence_context({},root,"survey",payload)
    assert len(result['sets']) == 1
    raw=result['sets'][0]
    assert raw['phase']=='raw'
    assert raw['headers']=={'C':'所用时间','D':'来源','E':'来源详情','F':'来自IP',
                           'G':'1、性别','H':'2、年龄','I':'30、IP/品牌知名度'}
    assert raw['records'][0]['id']=='7' and raw['records'][0]['evidence_id']=='survey-source:7'
    assert raw['records'][0]['submitted_at']=='2026-11-01'
    assert raw['records'][0]['raw']=={'C':'1秒','D':'direct','E':'private_source','F':'private_ip',
                                    'G':'1','H':'2','I':'0'}
    assert raw['records'][1]['raw']['H'] is None
    assert raw['records'][0]['raw']['F']=='private_ip'
    assert raw['records'][0]['raw']['E']=='private_source'
    assert raw['records'][1]['raw']['C'] is None and raw['records'][1]['raw']['F'] is None
    assert normalized==[{"id":"1","age_code":"2"},{"id":"2","age_code":None}]
    assert result['sources']==[{'path':str(path.resolve()),'sha256':digest,'kind':'questionnaire'}]


def test_survey_source_hash_or_answer_count_mismatch_fails_closed(tmp_path):
    path=tmp_path/'questionnaire.xlsx';digest=tiny_questionnaire(path)
    payload={'rows':[{},{}],'source':{'path':str(path),'sha256':'0'*64}}
    with pytest.raises(ValueError,match='SHA256'):load_raw_evidence_context({},tmp_path,'survey',payload)
    payload['source']['sha256']=digest;payload['rows']=[{}]
    with pytest.raises(ValueError,match='数量不一致'):load_raw_evidence_context({},tmp_path,'survey',payload)


@pytest.mark.parametrize("status", ["missing", "not_applicable"])
def test_unused_questionnaire_has_no_raw_evidence_and_is_not_read(tmp_path, monkeypatch, status):
    def forbidden(*args, **kwargs):
        raise AssertionError("An unused questionnaire must not become raw evidence")
    monkeypatch.setattr(raw_evidence_context, "_read", forbidden)
    monkeypatch.setattr(raw_evidence_context, "_read_xlsx", forbidden)
    payload = {"status": status, "sample_size": 0, "rows": [],
               "source": {"path": str(tmp_path / "unused.xlsx")}, "synthetic": False}
    result = load_raw_evidence_context({}, tmp_path, "survey", payload, [])
    assert result["sets"] == [] and result["sources"] == [] and result["counts"] == {}
    assert result["availability"] == "no_verified_original_inputs"


@pytest.mark.parametrize("status", ["ready", None, "not_applicable"])
def test_unbound_questionnaire_with_answers_still_fails_closed(tmp_path, status):
    payload = {"rows": [{}], "source": {"path": str(tmp_path / "questionnaire.xlsx")}}
    if status is not None:
        payload["status"] = status
    with pytest.raises(ValueError, match="SHA256"):
        load_raw_evidence_context({}, tmp_path, "survey", payload)


def test_unused_questionnaire_does_not_suppress_existing_source_drift(tmp_path):
    path = tmp_path / "questionnaire.xlsx"
    state = {"artifacts": [{"stage": "survey", "raw_evidence_sources": [
        {"path": str(path), "sha256": "a" * 64, "kind": "questionnaire"}]}]}
    payload = {"status": "not_applicable", "rows": [], "source": {"path": str(path)}}
    with pytest.raises(ValueError, match="已有原始证据来源已漂移"):
        load_raw_evidence_context(state, tmp_path, "survey", payload, verify_existing=True)


def test_survey_without_original_workbook_does_not_relabel_normalized_rows_as_raw(tmp_path):
    result=load_raw_evidence_context({},tmp_path,'survey',{'rows':[{'id':'1','age_code':'2'}],'synthetic':True})
    assert result['sets'] == [] and result['sources'] == [] and result['counts'] == {}
    assert result['availability'] == 'no_verified_original_inputs'


@pytest.mark.parametrize("original", [None, "", "0", 0])
def test_survey_missing_identity_and_time_are_never_filled_from_row_number(tmp_path, monkeypatch, original):
    source = tmp_path / "questionnaire.xlsx"
    source.write_bytes(b"read-only questionnaire test fixture")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    answer = {"G": "1"}
    if original is not None:
        answer.update(A=original, B=original)
    monkeypatch.setattr(raw_evidence_context, "_read_xlsx", lambda path: ({"A":"序号","B":"提交答卷时间","G":"1、原题"}, [answer]))
    result = load_raw_evidence_context({}, tmp_path, "survey", {
        "rows": [{}], "source": {"path": str(source), "sha256": digest, "evidence_id": "survey-source"}})
    record = result["sets"][0]["records"][0]
    assert record["id"] == original and type(record["id"]) is type(original)
    assert record["submitted_at"] == original and type(record["submitted_at"]) is type(original)
    assert record["source_record"] == 1
    assert record["evidence_id"] == ("survey-source:row:1" if original in (None, "") else f"survey-source:{original}")


def test_unsupported_stage_never_reads_sources(tmp_path):
    state={'artifacts':[{'stage':'unknown_future','raw_evidence_sources':'malformed'}]}
    assert load_raw_evidence_context(state,tmp_path,'unknown_future',{},verify_existing=True)=={'sets':[],'sources':[],'counts':{}}


def test_analysis_stage_hydrates_verified_wave_originals_not_analysis_rows(tmp_path):
    products = [{"evidence_id":"p1", "name":"原商品", "price":20, "keep":True}]
    comments = [comment("c1"), comment("c2")]
    videos = [parent()]
    bundle, path, digest = write_bundle(tmp_path, products=products, comments=comments, videos=videos)
    state = {"analysis_repair_history":[{"collection_files":[{"wave":1,"path":str(path),"sha256":digest}]}]}
    # Bind the cleaning inputs to immutable report snapshots and their files.
    for stage, kind, records in (("products_cleaning_wave1", "products", products),
                                 ("cleaning_wave1", "comments", comments)):
        source_rows = [{**row, "keep": True} for row in records]
        payload = {"rows": source_rows}
        snapshot_id = ("a" if stage.startswith("products") else "b") * 32
        snapshot = {"snapshot_id":snapshot_id,"stage":stage,"payload":payload,"rows":source_rows}
        history = tmp_path / "history"; history.mkdir(exist_ok=True)
        (history / f"{stage}_{snapshot_id}.json").write_text(json.dumps(snapshot), encoding="utf-8")
        published = {"stage":stage,"payload":payload,"rows":source_rows}
        artifact_path = tmp_path / f"{stage}.json"
        artifact_path.write_text(json.dumps(published), encoding="utf-8")
        state.setdefault("artifacts",[]).append({"stage":stage,"media_type":"application/json","snapshot_id":snapshot_id,
            "path":str(artifact_path),"sha256":hashlib.sha256(artifact_path.read_bytes()).hexdigest()})
    result = load_raw_evidence_context(state,tmp_path,"wave1",{"ranking":[{"category":"GENERATED"}]})
    assert result["availability"] == "partial"  # questionnaire dependency is not registered in this fixture
    assert {d["stage"] for d in result["dependencies"]} >= {"products_cleaning_wave1","cleaning_wave1","videos_wave1"}
    assert not any(row.get("category") == "GENERATED" for item in result["sets"] for row in item["records"])
    comment_sets = [item for item in result["sets"] if item["record_type"] == "comments"]
    assert sum(len(item["records"]) for item in comment_sets) == 2
    assert all(item["data_scope"] in {"supporting_raw_inputs", "operation_input"} for item in result["sets"])


def test_planning_uses_both_wave_source_pools_and_marks_missing_survey(tmp_path):
    write_bundle(tmp_path,wave=1,products=[{"evidence_id":"p1"}])
    write_bundle(tmp_path,wave=2,products=[{"evidence_id":"p2"}])
    state={"id":"run","project_id":1,"category":"文创","mode":"live","synthetic":False,
           "decision":{"selected":"产品A","actor":"user"}}
    result=load_raw_evidence_context(state,tmp_path,"planning",{"concept":{"generated":"do not export"}})
    assert result["availability"] == "partial"
    assert {dependency["wave"] for dependency in result["dependencies"] if "wave" in dependency} == {1,2}
    assert "survey" in result["missing_dependencies"]
    assert all("generated" not in row for item in result["sets"] for row in item["records"])
    assert any(item.get("data_scope") == "operation_input" for item in result["sets"])


def test_brief_and_scope_export_only_actual_task_fields(tmp_path):
    state={"id":"run-1","project_id":2,"category":"文创","mode":"live","synthetic":False,
           "category_scope":{"status":"confirmed","original_request":"文创","category":"博物馆文创",
             "description":"用户确认范围","geography":"全国","exclusions":[],"profile":"generated_profile"}}
    result=load_raw_evidence_context(state,tmp_path,"brief",{"categories":["AI generated candidate"],"hypothesis":"generated"})
    record=result["sets"][0]["records"][0]
    assert record["raw"]["category_scope"]["description"] == "用户确认范围"
    assert "AI generated candidate" not in json.dumps(result,ensure_ascii=False)
    assert result["sets"][0]["data_scope"] == "operation_input"


def test_published_workflow_stage_families_have_raw_context_contract(tmp_path):
    stages = [
        "scope", "brief", "collection_wave1", "collection_wave2", "videos_wave1", "videos_wave2",
        "content_review_w1_bilibili", "content_review_w2_taobao", "survey", "product_form_discovery",
        "taxonomy_wave1", "products_cleaning_wave1", "products_cleaning_wave2", "cleaning_wave1", "cleaning",
        "expectations_wave1", "expectations_wave2", "evidence_wave1", "evidence_wave2",
        "industrial_wave1", "industrial_wave2", "scoring_wave1", "scoring_wave2", "wave1", "wave2",
        "selection", "planning",
    ]
    for stage in stages:
        result = load_raw_evidence_context({}, tmp_path, stage, {})
        assert "availability" in result, stage
        assert "dependencies" in result, stage
        assert "input_scope" in result, stage
        assert isinstance(result["sets"], list), stage

import json
import time

import httpx
import pytest

from mvp.pipeline import collectors, enterprise_collector as enterprise


TOKEN = "test-only-enterprise-credential"


@pytest.fixture
def operator(monkeypatch):
    monkeypatch.setenv("MVP_ENTERPRISE_COLLECTOR_PLATFORMS", "taobao,douyin")
    monkeypatch.setenv("MVP_ENTERPRISE_COLLECTOR_URL", "https://evidence.example.invalid/collect")
    monkeypatch.setenv("MVP_ENTERPRISE_COLLECTOR_TOKEN", TOKEN)


def _upstream(monkeypatch, rows, *, status="success", mutate=None):
    observed = []

    def handle(request):
        payload = json.loads(request.content)
        observed.append(payload)
        assert request.method == "POST"
        assert request.headers["Authorization"] == "Bearer " + TOKEN
        field = "items" if payload["operation"] == "search" else "comments"
        response = {key: payload[key] for key in ("schema_version", "platform", "channel", "operation")}
        response.update({"status": status, field: rows})
        if mutate:
            mutate(response)
        return httpx.Response(200, json=response)

    client = httpx.Client(transport=httpx.MockTransport(handle))

    def stream(method, url, **kwargs):
        assert kwargs.pop("trust_env") is False
        assert kwargs.get("follow_redirects") is False
        return client.stream(method, url, **kwargs)

    monkeypatch.setattr(enterprise.httpx, "stream", stream)
    return observed


def test_operator_route_uses_normalized_pipeline_and_withholds_configuration(monkeypatch, tmp_path, operator):
    rows = [{"id": "E-1", "name": "可叠放收纳盒", "source_url": "https://catalog.example.invalid/items/E-1",
             "price": 25, "currency": "CNY", "unexpected_metadata": TOKEN}]
    observed = _upstream(monkeypatch, rows)
    monkeypatch.setattr(collectors, "_worker_request", lambda request, _timeout: collectors._worker_execute(request))
    bundle = collectors.collect_bundle("收纳", {"keywords": ["桌面收纳"]}, 1, tmp_path, mode="live", settings={
        "platforms": ["taobao"], "use_llm": False, "include_existing": False, "collection_routes": {"taobao": "local"}})
    assert observed == [{"schema_version": enterprise.SCHEMA_VERSION, "platform": "taobao", "channel": "ecommerce",
                        "operation": "search", "keywords": ["桌面收纳"], "limit": 5}]
    assert bundle["products"][0]["price"] == 25
    assert bundle["products"][0]["source_url"] == rows[0]["source_url"]
    assert bundle["sources"][0]["adapter"] == enterprise.PROVIDER
    assert bundle["sources"][0]["acquisition"] == "enterprise_api"
    assert "unexpected_metadata" not in bundle["products"][0]["raw"]
    status = collectors.get_capabilities()
    assert status["enterprise_collector"]["configured"] is True
    assert status["collection_routes"]["taobao"]["operator_override"] == enterprise.PROVIDER
    assert TOKEN not in json.dumps(status)
    assert "evidence.example.invalid" not in json.dumps(status)


def test_social_comments_are_limited_to_freshly_reviewed_parent_ids(monkeypatch, operator):
    records = [{"id": "C-1", "parent_id": "approved", "text": "盖子有点松。", "source_url": "https://posts.example.invalid/comment/C-1"}]
    observed = _upstream(monkeypatch, records)
    approved = {"id": "approved", "summary": "收纳盒试用", "relevance": "relevant", "relevance_model": "test",
                "is_video": True, "summary_origin": "video_caption", "content_basis": "video_caption_text_only"}
    request = {"action": "comments", "platform": {"id": "douyin"}, "video_fallback": "caption", "limit": 1}
    result = collectors._worker_execute({**request, "items": [{**approved, "relevance": "pending_ai_screening"}]})
    assert result["status"] == "content_gate_pending" and observed == []
    result = collectors._worker_execute({**request, "items": [approved, {**approved, "id": "unapproved", "relevance": "irrelevant"}]})
    assert observed[0]["parent_ids"] == ["approved"]
    assert result["comments"][0]["video_id"] == "approved"
    assert result["comments"][0]["native_comment_id"] == "C-1"
    assert "收纳盒试用" not in json.dumps(observed, ensure_ascii=False)


def test_enterprise_product_reviews_use_the_confirmed_product_gate(monkeypatch, operator):
    rows = [{"id": "review-1", "parent_id": "SKU-A", "text": "抽屉安装方便。", "source_url": "https://catalog.example.invalid/review-1"}]
    observed = _upstream(monkeypatch, rows)
    request = {"action": "ecommerce_comments", "platform": {"id": "taobao"}, "limit": 1,
               "items": [{"id": "SKU-A", "content_text": "安装抽屉", "content_relevance": "relevant"}]}
    assert collectors._worker_execute(request)["status"] == "content_gate_pending"
    assert observed == []
    request["items"][0]["content_relevance_model"] = "fixture"
    result = collectors._worker_execute(request)
    assert observed[0]["channel"] == "ecommerce"
    assert observed[0]["parent_ids"] == ["SKU-A"]
    assert result["comments"][0]["product_id"] == "SKU-A"


@pytest.mark.parametrize("change", [
    lambda response: response.update(platform="jd"),
    lambda response: response["items"][0].update(synthetic=True),
    lambda response: response["items"][0].update(source_url="https://catalog.example.invalid/?token=hidden"),
    lambda response: response["items"].append(response["items"][0]),
])
def test_rejects_invalid_evidence_before_normalizing(monkeypatch, operator, change):
    _upstream(monkeypatch, [{"id": "E-1", "name": "收纳盒", "source_url": "https://catalog.example.invalid/E-1"}], mutate=change)
    result = collectors._worker_execute({"action": "search", "platform": {"id": "taobao"}, "keywords": ["收纳"], "limit": 1})
    assert result["status"] == "failed"
    assert result["items"] == []


def test_invalid_configuration_does_not_try_an_unselected_route(monkeypatch, operator):
    monkeypatch.setenv("MVP_ENTERPRISE_COLLECTOR_URL", "http://evidence.example.invalid/collect")
    monkeypatch.setattr(enterprise, "_read_response", lambda *args: pytest.fail("Invalid endpoint must not be called"))
    result = collectors._worker_execute({"action": "search", "platform": {"id": "taobao"}, "keywords": ["收纳"]})
    assert result["status"] == "action_required" and result["provider"] == enterprise.PROVIDER
    assert collectors.get_capabilities()["enterprise_collector"]["configured"] is False


def test_runtime_verification_is_private_operator_state(monkeypatch, tmp_path):
    monkeypatch.setenv("MVP_USER_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    collectors._record_live_verification("taobao", {"provider": enterprise.PROVIDER, "status": "success",
                                                    "items": [{"name": "A"}], "message": TOKEN})
    path = tmp_path / ".local" / "collector_live_verification.json"
    text = path.read_text(encoding="utf-8")
    assert TOKEN not in text
    assert json.loads(text)["taobao"]["records"] == 1


def test_expired_deadline_does_not_contact_operator_endpoint(monkeypatch, operator):
    monkeypatch.setattr(enterprise.httpx, "stream", lambda *args, **kwargs: pytest.fail("Expired operation contacted upstream"))
    result = enterprise.collect({"action": "search", "keywords": ["收纳"]}, {"id": "taobao", "channel": "ecommerce"},
                                time.monotonic() - 1, lambda *_: True, lambda *_: True)
    assert result["status"] == "timeout" and result["budget_exhausted"] is True

"""SDK LLM 集成测试：Coze 官方 SDK 检测、真实调用能力、失败回退规则模式。

运行：cd src && python -m pytest ../tests/test_llm_sdk.py -q

说明：
- test_llm_error_falls_back_to_rule：不依赖网络，验证 SDK 调用失败时自动降级规则基线；
- test_sdk_available_when_token_injected：依赖当前环境注入的平台凭据（无凭据环境跳过）。
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import pytest

from mvp import db
from mvp.services import consumer_analysis, llm_client, upload


@pytest.fixture(autouse=True)
def clean_db(tmp_path, monkeypatch):
    """每个测试使用独立 SQLite 文件。"""
    tmp_db = tmp_path / "test.db"
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_db}")
    import mvp.db as dbmod
    dbmod._engine = None
    dbmod._SessionLocal = None
    db.init_db()
    yield
    dbmod._engine = None
    dbmod._SessionLocal = None


def _upload_reviews():
    reviews = "review_text,rating\n水杯包装结实容量合适,5\n水杯盖子做工差价格偏贵,2\n日常通勤携带方便材质不错,4\n"
    dataset = upload.upload_dataset(
        "reviews.csv", reviews.encode("utf-8-sig"), "reviews", source="合成测试", collect_time="2026-01-01",
    )
    return dataset["id"]


def test_sdk_available_when_token_injected(monkeypatch):
    """平台注入 COZE_API_TOKEN 时，sdk_available() 与 get_llm_config().configured 应为 True。"""
    monkeypatch.setenv("COZE_API_TOKEN", "test-token")
    # 若 SDK 可导入，则视为可用（当前环境已安装 coze-coding-dev-sdk）
    try:
        import coze_coding_dev_sdk  # noqa: F401
    except ImportError:
        pytest.skip("coze-coding-dev-sdk 未安装")
    assert llm_client.sdk_available() is True
    cfg = llm_client.get_llm_config()
    assert cfg["configured"] is True
    assert cfg["provider"] == "coze-sdk"
    assert cfg["model"]  # 有模型名


def test_sdk_not_available_without_token(monkeypatch):
    """无平台凭据且无 MVP_LLM_* 时，configured=False，不应伪装 AI。"""
    for var in ("COZE_API_TOKEN", "COZE_WORKLOAD_IDENTITY_API_KEY", "COZE_INTEGRATION_MODEL_BASE_URL",
                "MVP_LLM_API_KEY", "MVP_LLM_BASE_URL", "MVP_LLM_MODEL"):
        monkeypatch.delenv(var, raising=False)
    cfg = llm_client.get_llm_config()
    assert cfg["configured"] is False
    assert llm_client.check_configured() is False


def test_llm_error_falls_back_to_rule(monkeypatch):
    """SDK/LLM 调用失败：analyze_consumer 自动降级规则基线，明确标注不冒充 AI。"""
    rid = _upload_reviews()

    # 模拟：LLM 已配置但调用抛异常（网络/超时/服务异常）
    monkeypatch.setattr(llm_client, "sdk_available", lambda: True)

    def _boom(*a, **k):
        raise RuntimeError("simulated llm service timeout")

    monkeypatch.setattr(llm_client, "chat_json", _boom)

    out = consumer_analysis.analyze_consumer(rid)
    assert out["method"].startswith("rule_based_fallback (llm_error:")
    assert out["review_count"] > 0
    assert isinstance(out["requirement_categories"], list)
    assert isinstance(out["pain_points"], list)
    assert isinstance(out["scenarios"], list)
    # 规则基线结论有内容（真实标签/词典聚合）
    assert any(c.get("category") for c in out["requirement_categories"])


def test_llm_error_force_llm_raises(monkeypatch):
    """force_llm=True 时 LLM 失败应抛错（不静默降级），保证调用方知晓。"""
    rid = _upload_reviews()
    monkeypatch.setattr(llm_client, "sdk_available", lambda: True)

    def _boom(*a, **k):
        raise RuntimeError("simulated llm failure")

    monkeypatch.setattr(llm_client, "chat_json", _boom)
    with pytest.raises(RuntimeError):
        consumer_analysis.analyze_consumer(rid, force_llm=True)

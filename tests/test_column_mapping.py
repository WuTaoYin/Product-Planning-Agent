"""字段智能映射测试：中文字段名销售数据（用户真实业务字段）上传与全链路识别。

覆盖用户实际场景：
- 月份、商品编号、商品名称、商品类别、文化主题、销售数量、退款数量、
  平均成交价、净销售额、销售渠道（10 列中文业务字段）
- 系统不得要求企业修改字段名；缺失必填字段时给出明确中文错误。

运行：cd src && python -m pytest ../tests -q
"""

import io
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import pytest

from mvp import db
from mvp.services import cleaning, opportunity, upload


@pytest.fixture(autouse=True)
def clean_db(tmp_path, monkeypatch):
    tmp_db = tmp_path / "test.db"
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_db}")
    import mvp.db as dbmod
    dbmod._engine = None
    dbmod._SessionLocal = None
    db.init_db()
    yield
    dbmod._engine = None
    dbmod._SessionLocal = None


def _xlsx_bytes(fields: list, rows: list) -> bytes:
    """用 openpyxl 生成真实 .xlsx 字节（模拟企业 Excel 文件）。"""
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(fields)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _sales_xlsx() -> bytes:
    """用户描述的《销售数据.xlsx》：中文字段，10 列。"""
    fields = ["月份", "商品编号", "商品名称", "商品类别", "文化主题", "销售数量", "退款数量", "平均成交价", "净销售额", "销售渠道"]
    rows = [
        ["2026-06-01", "YS-A001", "铁棍山药礼盒1kg", "礼盒装", "怀药文化", 30, 0, 99.8, 2994.0, "抖音"],
        ["2026-06-02", "YS-A001", "铁棍山药礼盒1kg", "礼盒装", "怀药文化", 25, 1, 99.8, 2495.0, "抖音"],
        ["2026-06-03", "YS-B002", "铁棍山药粉500g", "冲调粉", "怀药文化", 40, 0, 49.9, 1996.0, "天猫"],
        ["2026-06-04", "YS-B002", "铁棍山药粉500g", "冲调粉", "怀药文化", 35, 0, 49.9, 1746.5, "天猫"],
        ["2026-06-05", "YS-C003", "即食山药脆片", "休闲零食", "怀药文化", 50, 2, 19.9, 995.0, "拼多多"],
    ]
    return _xlsx_bytes(fields, rows)


def test_upload_chinese_columns_maps_standard_names():
    """中文列名上传成功，且字段智能映射到标准列（月份→date、商品编号→sku…）。"""
    r = upload.upload_dataset("销售数据.xlsx", _sales_xlsx(), "sales", source="电商后台导出")
    assert r["dataset_type"] == "sales"
    assert r["record_count"] == 5
    # 映射结果
    m = r["column_mapping"]
    assert m.get("月份") == "date"
    assert m.get("商品编号") == "sku"
    assert m.get("商品名称") == "product_name"
    assert m.get("销售数量") == "sales_qty"
    assert m.get("净销售额") == "sales_amount"
    assert m.get("平均成交价") == "unit_price"
    # 标准列名写入 dataset.columns
    assert "sku" in r["columns"]
    assert "sales_qty" in r["columns"]


def test_upload_missing_sku_clear_error():
    """缺少商品编号(SKU)字段时，报错信息必须明确（不得只给 530/状态码）。"""
    bad = _xlsx_bytes(["月份", "商品名称", "销售数量", "净销售额"], [
        ["2026-06-01", "铁棍山药礼盒1kg", 30, 2994.0],
    ])
    with pytest.raises(upload.UploadError) as ei:
        upload.upload_dataset("缺失SKU.xlsx", bad, "sales")
    msg = str(ei.value)
    assert "缺少必填字段" in msg
    assert "SKU" in msg or "商品编号" in msg


def test_chinese_columns_full_chain_clean_and_opportunity():
    """中文列销售数据上传→清洗→机会发现的完整链路（日期/SKU/销量/价格均被识别）。"""
    r = upload.upload_dataset("销售数据.xlsx", _sales_xlsx(), "sales", source="电商后台导出")
    ds_id = r["id"]

    rep = cleaning.clean_and_validate(ds_id)
    assert rep["quality_score"] > 0
    assert rep["trusted_level"] in ("A", "B", "C")

    stats = opportunity._load_sales_stats(ds_id)
    assert stats["available"] is True
    assert len(stats["top_skus"]) >= 1
    assert stats["top_skus"][0]["sku"] == "YS-A001" or stats["top_skus"][0]["sku"] in ("YS-A001", "YS-B002", "YS-C003")
    # 价格带来自「平均成交价」列
    assert stats["price_band"] is not None
    assert stats["price_band"]["min"] > 0


def test_upload_csv_chinese_columns_maps():
    """中文列名 CSV 同样支持映射（覆盖非 Excel 上传场景）。"""
    csv_bytes = ("月份,商品编号,商品名称,销售数量,净销售额,平均成交价\n"
                 "2026-06-01,YS-A001,铁棍山药礼盒1kg,30,2994.0,99.8\n").encode("utf-8-sig")
    r = upload.upload_dataset("销售数据.csv", csv_bytes, "sales")
    m = r["column_mapping"]
    assert m.get("商品编号") == "sku"
    assert r["record_count"] == 1

"""Synthetic retail tables for offline data import and evidence tests."""
import csv
from datetime import date, timedelta
from io import StringIO


def retail_csv(filename: str) -> bytes:
    table = filename.removesuffix(".csv")
    text = StringIO(newline="")
    writer = csv.writer(text)
    if table == "sales":
        writer.writerow(["sku", "商品", "日期", "销量", "销售额", "单价", "成本"])
        for index in range(72):
            day = date(2026, 1, 1) + timedelta(days=index // 5)
            quantity = index % 15 + 1
            writer.writerow([f"sku-{index % 5}", "合成商品", day, quantity, quantity * 20, 20, 9])
    elif table == "cost":
        writer.writerow(["sku", "商品", "成本价", "变动成本", "固定成本"])
        writer.writerows((f"sku-{index}", "合成商品", 9, 6, 3) for index in range(5))
    elif table == "inventory":
        writer.writerow(["sku", "商品", "库存量", "安全库存", "周转"])
        writer.writerows((f"sku-{index}", "合成商品", 30 + index, 10, 7) for index in range(5))
    elif table == "reviews":
        writer.writerow(["评价编号", "sku", "商品", "评价内容", "评分", "日期"])
        comments = [
            (5, "出差旅行携带方便"),
            (2, "外包装破损了，里面的杯子完好"),
            (2, "价格太贵，容量有点小"),
            (2, "分量太少，包装袋有异味"),
            (2, "颜色有色差，做工有瑕疵"),
            (4, "包装结实，性价比不错"),
            (5, "尺寸适合通勤，重量轻"),
            (4, "材质结实，颜色好看"),
        ]
        for index in range(32):
            score, comment = comments[index % len(comments)]
            day = date(2026, 1, 1) + timedelta(days=index)
            writer.writerow([f"r-{index}", f"sku-{index % 5}", "合成商品", comment, score, day])
    else:
        raise ValueError(f"Unknown synthetic table {table}")
    return text.getvalue().encode("utf-8-sig")

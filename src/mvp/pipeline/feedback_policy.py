"""One provenance-only policy for cleaning, analysis and acceptance exports."""
import re
from urllib.parse import urlsplit

ECOMMERCE = {"jd", "taobao", "tmall", "京东", "淘宝", "天猫"}
SOCIAL = frozenset({"douyin", "bilibili", "xiaohongshu", "weibo", "抖音", "哔哩哔哩", "b站", "小红书", "微博"})


def is_social_feedback(row):
    """Accept social aliases and explicitly segregated backtest feedback."""
    platform = str(row.get("platform") or "").strip().casefold()
    flag = row.get("synthetic")
    source_url = row.get("source_url")
    if platform == "synthetic_fixture":
        if (flag is not True or not isinstance(source_url, str)
                or not source_url.startswith("synthetic://")
                or re.search(r"\s|[\x00-\x1f\x7f\\]", source_url)):
            return False
        try:
            parsed = urlsplit(source_url)
        except ValueError:
            return False
        return bool(re.fullmatch(r"[a-z0-9][a-z0-9.-]*", parsed.netloc, re.I)
                    and parsed.path.strip("/"))
    if flag is not None and flag is not False:
        return False
    if isinstance(source_url, str) and source_url.lstrip().casefold().startswith("synthetic:"):
        return False
    return platform in SOCIAL


def _commerce_label(value):
    """Inspect declared source metadata, never review text or publication copy."""
    value = str(value or "").strip().lower()
    return (value in ECOMMERCE
            or any(label in value for label in ("京东", "淘宝", "天猫", "电商", "电子商务"))
            or bool(re.search(r"(?:^|[^a-z0-9])(?:jd(?:\.com)?|taobao(?:\.com)?|tmall(?:\.com)?)(?:$|[^a-z0-9])", value)))


def is_ecommerce_review(row, bundle):
    """Identify product feedback from explicit channel/source declarations."""
    source_id = row.get("source_id")
    source = next((s for s in bundle.get("sources", [])
                   if source_id and s.get("source_id") == source_id), {})
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    if (row.get("content_kind") == "product_review"
            or row.get("channel") == "ecommerce"
            or source.get("channel") == "ecommerce"):
        return True
    labels = [row.get("platform"), source.get("platform"),
              *[raw.get(key) for key in ("platform", "source_platform", "数据来源", "平台", "来源平台")]]
    return any(_commerce_label(label) for label in labels)


def split_comments(bundle, collect_ecommerce_reviews=False):
    if collect_ecommerce_reviews:
        return list(bundle.get("comments", [])), []
    accepted, archived = [], []
    for row in bundle.get("comments", []):
        review = is_ecommerce_review(row, bundle)
        (archived if review else accepted).append(row)
    return accepted, archived

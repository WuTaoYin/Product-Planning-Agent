"""Bounded ordinary scrolling for reviewed content's visible comment cards.

No private state or network interception. Without native IDs, equal text is
retained up to its maximum simultaneous visible multiplicity; repeated scans
never manufacture extra feedback. This may undercount virtualized duplicates.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import time


_SCROLL = """elements=>{
  const last=elements[elements.length-1];if(!last)return false;
  let node=last.parentElement;
  while(node&&node!==document.body){
    const style=getComputedStyle(node);
    if(node.scrollHeight>node.clientHeight+20&&/(auto|scroll)/.test(style.overflowY)){
      const before=node.scrollTop;node.scrollBy(0,Math.max(300,node.clientHeight*0.8));
      return node.scrollTop!==before;
    }
    node=node.parentElement;
  }
  last.scrollIntoView({block:'end',behavior:'instant'});return true;
}"""


def read_pages(page, selector: str, extractor: str, limit: int, deadline: float, *, blocked, validate):
    output, known, states, no_progress = [], set(), [], 0
    stop = "time_budget"
    first_data_deadline = min(deadline, time.monotonic() + 8.0)
    for index in range(21):
        if time.monotonic() >= deadline:
            break
        if not validate(page):
            stop = "unexpected_navigation"
            break
        if blocked(page):
            stop = "action_required"
            break
        raw = page.locator(selector).evaluate_all(extractor, min(limit * 3, 300))
        occurrences = Counter()
        added = 0
        for row in raw:
            text = row.get("text") or row.get("content")
            if not isinstance(text, str) or not text.strip():
                continue
            native = row.get("native_comment_id") or row.get("id")
            signature = json.dumps([text.strip(), row.get("published_at") or row.get("date"),
                                    row.get("spec") or row.get("product_variant")], ensure_ascii=False, sort_keys=True)
            digest = hashlib.sha256(signature.encode()).hexdigest()[:24]
            occurrences[digest] += 1
            key = "native:" + str(native) if native else f"visible:{digest}:{occurrences[digest]}"
            if key in known:
                continue
            known.add(key)
            output.append({**row, "visible_source_position": row.get("source_position"),
                           "source_position": len(output) + 1, "observation_key": key,
                           "identity_basis": "native_comment_id" if native else "visible_text_date_variant_max_multiplicity"})
            added += 1
            if len(output) >= limit:
                break
        states.append({"scan": index + 1, "rendered_rows": len(raw), "new_records": added, "total": len(output)})
        if len(output) >= limit:
            stop = "requested_limit"
            break
        no_progress = no_progress + 1 if not added and (output or time.monotonic() >= first_data_deadline) else 0
        if no_progress >= 3:
            stop = "no_new_visible_records"
            break
        if index == 20:
            stop = "scroll_budget"
            break
        if raw:
            page.locator(selector).evaluate_all(_SCROLL)
        remaining = deadline - time.monotonic()
        if remaining > 0:
            page.wait_for_timeout(min(700, max(1, int(remaining * 1000))))
    return {"rows": output, "page_states": states, "stop_reason": stop,
            "sample_scope": "bounded_visible_scroll_sample", "collected_unique_count": len(output),
            "identity_caveat": "无原生评论ID的记录按文本/日期/规格及同屏最大重数保守计数，不能证明独立用户数或全量覆盖。"}

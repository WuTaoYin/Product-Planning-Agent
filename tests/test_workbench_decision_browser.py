"""Verify how the decision overview scopes evidence to a chosen direction."""
from __future__ import annotations

import pytest

from test_chat_frontend_browser import STATIC
from test_workbench_navigation_browser import navigation_browser


@pytest.mark.parametrize("target_in_ranking", [False, True])
def test_development_target_and_reference_keep_their_own_scope(navigation_browser, target_in_ranking):
    shell = navigation_browser.new_page()
    try:
        shell.set_content('<main id="ui-workbench-decision"></main>')
        shell.add_script_tag(path=str(STATIC / "ui-workbench-decision.js"))
        ranking = [{
            "category": "摆件", "eligible_for_selection": True,
            "raw_metrics": {"comment_count": 430, "product_count": 180},
        }]
        if target_in_ranking:
            ranking.append({
                "category": "文创挂件", "eligible_for_selection": True,
                "raw_metrics": {"comment_count": 32, "product_count": 9},
            })
        shell.evaluate("""context => {
          window.workbenchDecision.render(document.getElementById('ui-workbench-decision'), context);
        }""", {
            "run": {"id": "decision-run", "status": "completed", "settings": {"research_track": "category"},
                    "development_target": {"name": "文创挂件", "first_product": "毛绒挂件"}},
            "wave1": {"ranking": ranking},
        })

        assert shell.locator(".wb-decision-lead h2").inner_text() == "文创挂件"
        assert shell.locator(".wb-decision-evidence > :first-child summary").inner_text() == "大类评论痛点"
        assert shell.locator(".wb-decision-commerce h3").inner_text() == (
            "文创挂件相关样本" if target_in_ranking else "大类候选参考 · 摆件"
        )
        assert shell.locator(".wb-decision-metrics dd").all_text_contents()[:2] == (
            ["32 条", "9 件"] if target_in_ranking else ["430 条", "180 件"]
        )
    finally:
        shell.close()

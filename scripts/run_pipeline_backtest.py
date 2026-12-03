"""Isolated synthetic integration run. Never confirms any real research task."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

def _select_synthetic_candidate(state, preferred=None):
    """Choose a fixture for integration coverage, never a commercial winner."""
    from mvp.pipeline import analysis_gateway

    if state.get("synthetic") is not True or state.get("mode") != "backtest":
        raise ValueError("回测选品只允许隔离合成任务")
    result = state["results"]["wave1"]
    candidates = [row["category"] for row in result.get("ranking", [])
                  if analysis_gateway.selectable_candidate(result, row)]
    if preferred is not None:
        if preferred not in candidates:
            raise RuntimeError("the named fixture product did not pass the Wave 1 selection gate")
        return preferred
    preferred = state.get("selected") or result.get("recommendation", {}).get("category")
    if preferred in candidates:
        return preferred
    if candidates:
        return candidates[0]
    raise RuntimeError("no eligible candidate")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--category", default="文具")
    parser.add_argument("--run-id", help="Resume an incomplete synthetic run only")
    parser.add_argument("--data-dir", type=Path, default=ROOT / ".test_runs", help="Dedicated output directory for simulation")
    parser.add_argument("--llm", action="store_true", help="Use real DeepSeek on explicitly synthetic fixtures")
    parser.add_argument("--analysis-provider", choices=("evidence_v2", "legacy"),
                        default="evidence_v2",
                        help="Exercise the current software logic by default; legacy is explicit")
    parser.add_argument("--executor", choices=("direct", "dsh"), default="direct",
                        help="Use embedded DSH to dispatch both waves, or test the business engine directly")
    parser.add_argument("--timeout", type=int, default=600, help="Per-wave integration timeout in seconds")
    args = parser.parse_args()
    demo_root = args.data_dir.expanduser().resolve() / "simulation"
    os.environ.update(MVP_DATA_DIR=str(demo_root),
                      MVP_DB_URL="sqlite:///" + (demo_root / "simulation.db").as_posix(),
                      PIPELINE_RUNS_DIR=str(demo_root / "runs"),
                      PROJECT_ARCHIVE_DIR=str(demo_root / "archive"))
    if args.executor == "dsh":
        os.environ["MVP_USE_DSH"] = "1"
    from mvp import db
    from mvp.pipeline import engine, store

    Path(db.DATA_DIR).mkdir(parents=True, exist_ok=True)
    db.init_db()
    if args.run_id:
        run = store.get(args.run_id)
        if not run["synthetic"] or run["mode"] != "backtest":
            raise ValueError("回测脚本拒绝恢复真实任务")
        if run["status"] in ("completed", "completed_with_gaps", "cancelled", "running"):
            raise ValueError("只可恢复未完成且未运行的回测")
        args.category, args.llm = run["category"], run["settings"].get("use_llm", False)
    else:
        project = db.add_project("隔离回测_" + args.category, "合成商品、评论与文案", is_demo=True)
        settings = {"use_llm": args.llm, "analysis_provider": args.analysis_provider}
        run = store.create(project.id, args.category, "backtest", settings, None)
    print(json.dumps({"run_id": run["id"], "status": "starting"}, ensure_ascii=True), flush=True)
    started = time.monotonic()
    dispatches = []
    def execute_wave():
        if args.executor == "direct":
            store.mutate(run["id"], lambda s: s.update(status="running"))
            engine.execute(run["id"])
            return
        from mvp.services import dsh_dispatch
        response = dsh_dispatch.submit(run["id"], "start")
        deadline = time.monotonic() + args.timeout
        while True:
            current = store.get(run["id"])
            dispatch = dsh_dispatch.get_dispatch(run["id"]) or response.get("dispatch", {})
            if dispatch.get("status") not in ("queued", "running") and current["status"] != "running":
                dispatches.append(dispatch)
                if not dispatch.get("tool_accepted"):
                    raise RuntimeError("嵌入式调度未接收：" + str(dispatch.get("message", dispatch.get("status"))))
                return
            if time.monotonic() >= deadline:
                raise RuntimeError("回测等待超时；保留原任务，不自动重试调度")
            time.sleep(0.5)
    if run["status"] != "waiting_product_confirmation":
        execute_wave()
    first = store.get(run["id"])
    print(json.dumps({"run_id": run["id"], "phase": 1, "status": first["status"]}, ensure_ascii=True), flush=True)
    if first["status"] != "waiting_product_confirmation" and not (first.get("selected") and first["status"] in ("completed", "completed_with_gaps")):
        print(json.dumps({"error": first.get("error"), "waiting_reason": first.get("waiting_reason")}, ensure_ascii=True), flush=True)
        return 1
    # Test-only confirmation: recorded as integration_backtest, never applied to real tasks.
    selected = _select_synthetic_candidate(first)
    if not first.get("selected"):
        engine.confirm(run["id"], selected, actor="integration_backtest", auto_start=False)
        execute_wave()
    last = store.get(run["id"])
    result = {"run_id": run["id"], "category": args.category, "synthetic": True,
              "deepseek_requested": args.llm, "status": last["status"], "selected": selected,
              "executor": args.executor, "real_dsh": args.executor == "dsh",
              "analysis_providers": {wave: last["results"].get(wave, {}).get("analysis_provider", {}).get("id")
                                     for wave in ("wave1", "wave2")},
              "validation_scope": "synthetic_software_integration_not_predictive_market_validation",
              "first_wave_paused": first["status"] == "waiting_product_confirmation",
              "dispatches": dispatches,
              "artifact_count": len(last["artifacts"]), "seconds": round(time.monotonic() - started, 2),
              "error": last.get("error"), "stages": [{"key": s["key"], "status": s["status"]} for s in last["stages"]],
              "provider_status": {"wave1": last["results"].get("wave1", {}).get("recommendation", {}).get("llm_status"),
                                  "wave2": last["results"].get("wave2", {}).get("concept", {}).get("llm_status")},
              "numeric_validation": {"wave1": last["results"].get("wave1", {}).get("recommendation", {}).get("numeric_validation", {}).get("status"),
                                     "wave2": last["results"].get("wave2", {}).get("concept", {}).get("numeric_validation", {}).get("status")}}
    output = demo_root / ("backtest_" + run["id"] + ".json")
    output.parent.mkdir(parents=True, exist_ok=True)
    store.write_json(output, result)
    print(json.dumps(result, ensure_ascii=True), flush=True)
    return 0 if last["status"] in ("completed", "completed_with_gaps") else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""AI商品企划智能体 · MVP Web 服务。

提供：
- Web 操作界面（/）
- REST API（/api/v1/*）
- N1–N20 节点状态查询（/api/v1/workflow/nodes），未实现节点明确返回 not_implemented

启动方式：
    python -m uvicorn mvp.app:app --host 127.0.0.1 --port 8000
    # 或（从 src 目录）
    python src/mvp_app.py
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from mvp import db
from mvp.access import enforce_access
from mvp.services import cleaning, consumer_analysis, dashboard, market, market_insight, opportunity, profile, project, upload, voc
from workflow.registry import get_node, implemented_node_ids, nodes_to_dict
from mvp.pipeline.api import router as research_router
from mvp.pipeline.survey_api import router as survey_router
from mvp.pipeline.archive_api import router as archive_router
from mvp.douyin_comments_api import router as douyin_comments_router
from mvp.research_chat_api import router as research_chat_router
from mvp.provider_settings_api import read_settings_payload, require_provider_admin, router as provider_settings_router
from mvp.pipeline import store as research_store
from mvp.enterprise_api import router as enterprise_router

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
app = FastAPI(title="企业商品企划智能体", version="1.0.0")
app.include_router(research_router)
app.include_router(survey_router)
app.include_router(archive_router)
app.include_router(douyin_comments_router)
app.include_router(research_chat_router)
app.include_router(provider_settings_router)
app.include_router(enterprise_router)
app.mount("/chat-assets", StaticFiles(directory=os.path.join(STATIC_DIR, "chat-vendor"), check_dir=False), name="chat-assets")


def _api_error(status_code: int, error_code: str, message: str, detail: str = "") -> HTTPException:
    """构造携带 error_code 的业务错误（编码进 detail，由统一异常处理器还原）。"""
    return HTTPException(
        status_code=status_code,
        detail=json.dumps(
            {"error_code": error_code, "message": message, "detail": detail},
            ensure_ascii=False,
        ),
    )


def _guess_error_code(status_code: int, detail: str) -> str:
    """根据后端 detail 推断稳定的 error_code，避免前端只看到数字状态码。"""
    s = detail or ""
    if status_code >= 500:
        return "INTERNAL_ERROR"
    if status_code == 404:
        return "NOT_FOUND"
    if status_code == 403:
        return "FORBIDDEN"
    if "没有可识别商品字段" in s or "无法定位商品数据工作表" in s or "未自动识别到商品名称" in s:
        return "FIELD_MAPPING_REQUIRED"
    if "文件为空" in s or "空文件" in s or "没有数据" in s or "没有可分析" in s:
        return "EMPTY_FILE"
    if "解析" in s or "无法识别文件" in s or "不支持" in s or "格式" in s or "文件类型" in s:
        return "EXCEL_PARSE_FAILED"
    if "字段映射" in s:
        return "FIELD_MAPPING_REQUIRED"
    if "不属于当前项目" in s or "未创建或选择" in s:
        return "PROJECT_REQUIRED"
    if "不存在" in s:
        return "NOT_FOUND"
    return "BAD_REQUEST"


@app.exception_handler(HTTPException)
async def _http_exception_handler(request: Request, exc: HTTPException):
    """统一 API 错误响应：{error_code, message, detail}。"""
    detail = exc.detail if isinstance(exc.detail, str) else (str(exc.detail) if exc.detail else "")
    error_code = None
    message = ""
    # 解析 _api_error 编码的 JSON detail
    if detail.startswith("{"):
        try:
            obj = json.loads(detail)
            if isinstance(obj, dict) and obj.get("error_code"):
                error_code = obj["error_code"]
                message = obj.get("message", "")
                detail = obj.get("detail", "") or message
        except Exception:
            pass
    if not error_code:
        error_code = _guess_error_code(exc.status_code, detail)
    if not message:
        message = detail or "请求处理失败"
    return JSONResponse(
        status_code=exc.status_code,
        content={"error_code": error_code, "message": message, "detail": detail},
        headers=exc.headers,
    )


@app.middleware("http")
async def _request_logger(request: Request, call_next):
    """请求级日志：记录 endpoint、HTTP status、耗时、异常与关键上下文标识。

    开发环境便于从服务日志直接定位「哪个接口、哪一行、什么异常」，
    不把前端看到的「加载失败：530」等笼统错误留给猜测。
    """
    start = time.monotonic()
    path = request.url.path
    method = request.method
    try:
        response = await call_next(request)
    except Exception as e:
        elapsed = round(time.monotonic() - start, 3)
        try:
            db.add_execution_log(
                "SYS", "HTTP请求", "error",
                f"{method} {path} 处理异常",
                json.dumps({
                    "endpoint": f"{method} {path}",
                    "http_status": 500,
                    "exception": type(e).__name__,
                }, ensure_ascii=False)[:2000],
            )
        except Exception:
            pass
        raise
    elapsed = round(time.monotonic() - start, 3)
    if path.startswith("/api/") and (response.status_code >= 400 or elapsed > 5):
        try:
            detail = None
            if response.status_code >= 400:
                detail = "见路由级 execution_log"
            db.add_execution_log(
                "SYS", "HTTP请求", "warn" if response.status_code < 500 else "error",
                f"{method} {path} → {response.status_code}（{elapsed}s）",
                json.dumps({
                    "endpoint": f"{method} {path}",
                    "http_status": response.status_code,
                    "elapsed_s": elapsed,
                    "detail": detail,
                    "project_id": request.query_params.get("project_id")
                    or request.query_params.get("pid") or "",
                    "dataset_id": request.query_params.get("dataset_id") or "",
                }, ensure_ascii=False)[:2000],
            )
        except Exception:
            pass
    return response


app.middleware("http")(enforce_access)


@app.on_event("startup")
def _startup():
    os.environ.setdefault("PIPELINE_RUNS_DIR", str(Path(db.DATA_DIR) / "runs"))
    db.init_db()
    # Another local service may share this database and still own running work.
    # Only confirmed dead process owners are recovered; legacy ownerless runs
    # need an explicit, scoped operator recovery instead of a blanket reset.
    research_store.recover_interrupted(recover_legacy=False)
    from mvp.services import dsh_dispatch
    dsh_dispatch.recover_interrupted()
    db.add_execution_log("SYS", "系统启动", "success", "MVP 服务已启动", "")


# ───────────────────────── 页面 ─────────────────────────
@app.get("/", include_in_schema=False)
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/research", include_in_schema=False)
def research_dashboard():
    return FileResponse(os.path.join(STATIC_DIR, "research.html"))


@app.get("/douyin-comments", include_in_schema=False)
def douyin_comments_dashboard():
    return FileResponse(os.path.join(STATIC_DIR, "douyin_comments.html"), headers={"Cache-Control": "no-cache"})


@app.get("/review.html", include_in_schema=False)
def review_galaxy():
    return FileResponse(os.path.join(STATIC_DIR, "review.html"), headers={"Cache-Control": "no-cache"})


@app.get("/static/{name}", include_in_schema=False)
def framework_static(name: str):
    if name not in {"review.js", "review.css"}:
        raise HTTPException(404, "文件不存在")
    return FileResponse(os.path.join(STATIC_DIR, name))


@app.get("/api/v1/health")
def health():
    return {"status": "ok", "service": "ai-product-planning-mvp"}


@app.get("/api/v1/llm/status")
def llm_status():
    """只读：LLM 配置状态（不返回密钥）。"""
    from mvp.services import model_settings
    cfg = model_settings.get_public_settings()
    preview_mode = os.environ.get("MVP_PREVIEW_MODE") == "1"
    return {
        **cfg,
        "preview_mode": preview_mode,
        "base_url_configured": bool(cfg["base_url"]),
        "hint": (
            "已连接我方 AI 预览代理。"
            if preview_mode and cfg["configured"]
            else "本地演示包尚未连接 AI 预览代理；模拟回测可直接体验，代理部署后无需重打包。"
            if preview_mode
            else
            "模型接口已配置，可用于语义清洗和分析。"
            if cfg["configured"]
            else "模型接口尚未配置。请在接口设置中填写地址、模型与密钥，并测试连接。"
        ),
    }


@app.put("/api/v1/llm/config")
async def save_model_config(request: Request):
    from starlette.concurrency import run_in_threadpool

    require_provider_admin(request)
    payload = await read_settings_payload(request)
    from mvp.services import model_settings
    try:
        settings = await run_in_threadpool(model_settings.save_settings, payload)
        return {"ok": True, **settings, "message": "模型配置已保存"}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except OSError:
        raise HTTPException(500, "模型配置无法写入本地私密目录") from None
    except RuntimeError:
        raise HTTPException(500, "模型配置无法写入本地私密目录") from None


@app.post("/api/v1/llm/test")
def test_model_config(request: Request):
    require_provider_admin(request)
    from mvp.services import model_settings
    return model_settings.test_connection()


@app.get("/api/v1/product-agent/status")
def product_agent_status():
    from mvp.services import embedded_agent
    return embedded_agent.get_status()


# ───────────────────────── 节点架构 ─────────────────────────
@app.get("/api/v1/workflow/nodes")
def workflow_nodes():
    return {"nodes": nodes_to_dict(), "implemented": sorted(implemented_node_ids())}


@app.get("/api/v1/workflow/nodes/{node_id}")
def workflow_node(node_id: str):
    node = get_node(node_id)
    if node is None:
        raise HTTPException(status_code=404, detail=f"节点 {node_id} 不存在")
    if node.status.value != "implemented":
        return JSONResponse(
            status_code=501,
            content={
                "node_id": node.node_id,
                "name": node.name,
                "status": "not_implemented",
                "message": f"节点 {node.node_id}（{node.name}）尚未实现，属于后续阶段开发范围。",
                "spec": {
                    "description": node.description,
                    "inputs": node.inputs,
                    "outputs": node.outputs,
                    "next_nodes": node.next_nodes,
                },
            },
        )
    return {"node_id": node.node_id, "name": node.name, "status": "implemented"}


# ───────────────────────── N1 企业需求采集 ─────────────────────────
@app.post("/api/v1/company-profile")
def save_profile(payload: dict):
    try:
        from mvp.services import project as project_svc
        pid = project_svc.get_active_project_id()
        return {"profile": profile.save_company_profile(payload, project_id=pid)}
    except Exception as e:
        db.add_execution_log("N1", "企业需求采集", "error", "保存失败", str(e))
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/v1/company-profile")
def get_profile():
    from mvp.services import project as project_svc
    pid = project_svc.get_active_project_id()
    return profile.get_company_profile(project_id=pid)


# ───────────────────────── 企划项目/数据空间 ─────────────────────────
@app.get("/api/v1/projects")
def list_projects():
    """全部企划项目（含数据集使用统计）。"""
    return {"projects": db.list_projects()}


@app.post("/api/v1/projects")
def create_project(payload: dict):
    """新建并激活企划项目（重名返回已有项目并激活）。

    前端创建项目后会立即刷新当前工作区。将新项目写入当前活动状态，
    保证随后不带 ``project_id`` 的接口（档案、数据中心、分析等）读取
    的确实是刚创建的数据空间，而不是创建前仍处于活动状态的旧项目。
    """
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="缺少项目名称 name")
    try:
        proj = db.add_project(name=name, description=payload.get("description", ""))
        db.set_active_project_id(proj.id)
        return {"project": proj.to_dict(), "created": True}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/v1/projects/active")
def get_active_project():
    """当前激活项目及其数据来源摘要。"""
    return {"project": project.get_active_project_info()}


@app.post("/api/v1/projects/active")
def set_active_project(payload: dict):
    """切换当前激活项目。"""
    pid = payload.get("project_id")
    if not pid:
        raise HTTPException(status_code=400, detail="缺少 project_id")
    try:
        proj = project.set_active_project(int(pid))
        return {"project": proj, "data_source": project.data_source_summary(int(pid))}
    except project.ProjectError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/v1/projects/data-source")
def active_project_data_source():
    """当前激活项目的数据来源摘要（分析页“本次分析数据来源”）。"""
    return {"data_source": project.data_source_summary()}


@app.get("/api/v1/projects/{project_id}/data-source")
def project_data_source(project_id: int):
    """指定项目的数据来源摘要。"""
    return {"data_source": project.data_source_summary(project_id)}


# ───────────────────────── N2 企业数据管理 ─────────────────────────
@app.post("/api/v1/datasets/upload")
async def upload_dataset(
    file: UploadFile = File(...),
    dataset_type: Optional[str] = Form(None),
    source: str = Form(""),
    collect_time: str = Form(""),
    project_id: Optional[int] = Form(None),
):
    try:
        pid = project_id if project_id is not None else project.get_active_project_id()
        if pid is None:
            raise upload.UploadError("尚未创建或选择企划项目，请先新建/切换项目后再上传数据")
        if db.get_project(pid) is None:
            raise upload.UploadError("企划项目不存在，请重新选择项目")
        raw = await file.read()
        result = upload.upload_dataset(
            file_name=file.filename or "unnamed",
            file_bytes=raw,
            dataset_type=dataset_type,
            source=source,
            collect_time=collect_time,
            project_id=pid,
        )
        pid = result.get("project_id")
        return {
            "dataset": result,
            "data_source": project.data_source_summary(pid) if pid is not None else project.data_source_summary(),
        }
    except upload.UploadError as e:
        db.add_execution_log("N2", "企业内部数据读取", "error", "上传失败", str(e))
        raise _api_error(400, "EXCEL_PARSE_FAILED", "Excel文件解析失败", str(e))
    except Exception as e:
        db.add_execution_log("N2", "企业内部数据读取", "error", "上传失败", str(e))
        raise _api_error(500, "UPLOAD_FAILED", "数据集上传失败", str(e))


@app.get("/api/v1/datasets")
def list_datasets(dataset_type: Optional[str] = None, project_id: Optional[int] = None, active_only: bool = False):
    """数据集列表；project_id/active_only 用于查看指定项目数据空间。"""
    return {"datasets": db.list_datasets(dataset_type=dataset_type, project_id=project_id, active_only=active_only)}


@app.get("/api/v1/datasets/{dataset_id}")
def dataset_detail(dataset_id: int):
    ds = db.get_dataset(dataset_id)
    if ds is None:
        raise HTTPException(status_code=404, detail="数据集不存在")
    out = ds.to_dict()
    # 预览前 10 行
    try:
        df = cleaning.load_dataset_frame(dataset_id)
        out["preview"] = json.loads(df.head(10).to_json(orient="records", force_ascii=False))
    except Exception as e:
        out["preview_error"] = str(e)
    return {"dataset": out}


# ───────────────────────── N4 数据清洗与验证 ─────────────────────────
@app.post("/api/v1/datasets/{dataset_id}/clean")
def clean_dataset(dataset_id: int, payload: dict = None):
    payload = payload or {}
    force = bool(payload.get("force", False))
    try:
        result = cleaning.clean_and_validate(dataset_id, force=force)
        return {"result": result, "data_source": project.data_source_summary()}
    except Exception as e:
        db.add_execution_log("N4", "数据可信度验证与清洗", "error", "清洗失败", str(e))
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/v1/datasets/{dataset_id}/cleaning-report")
def cleaning_report(dataset_id: int):
    return cleaning.get_report(dataset_id)


@app.post("/api/v1/datasets/{dataset_id}/move")
def move_dataset(dataset_id: int, payload: dict):
    """将数据集移动到指定项目。"""
    pid = payload.get("project_id")
    if not pid:
        raise HTTPException(status_code=400, detail="缺少 project_id")
    try:
        ds = db.move_dataset(dataset_id, int(pid))
        return {"dataset": ds.to_dict(), "data_source": project.data_source_summary()}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/v1/datasets/{dataset_id}/activate")
def activate_dataset(dataset_id: int):
    """标记数据集为“当前使用”。"""
    ds = db.set_dataset_active(dataset_id, True)
    return {"dataset": ds.to_dict()}


@app.post("/api/v1/datasets/{dataset_id}/deactivate")
def deactivate_dataset(dataset_id: int):
    """停用数据集（不参与分析）。"""
    ds = db.set_dataset_active(dataset_id, False)
    return {"dataset": ds.to_dict()}


@app.delete("/api/v1/datasets/{dataset_id}")
def delete_dataset(dataset_id: int):
    """删除数据集（记录 + 清洗报告 + 数据文件）。"""
    try:
        deleted = db.delete_dataset(dataset_id)
        return {"deleted": deleted, "dataset_id": dataset_id}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ───────────────────────── 市场数据模块 V1 ─────────────────────────

@app.post("/api/v1/market/upload")
async def upload_market_file(
    file: UploadFile = File(...),
    data_source: str = Form("其他"),
    data_granularity: str = Form("商品市场数据"),
    dataset_name: str = Form(""),
    project_id: Optional[int] = Form(None),
):
    """市场数据上传：解析 → 表头识别 → 自动字段映射（10 步流程的前 4 步）。

    上传即创建 processing 数据集记录；用户确认映射后调用 confirm-mapping 完成导入。
    """
    try:
        pid = project_id if project_id is not None else project.get_active_project_id()
        if pid is None:
            raise market.MarketUploadError("尚未创建或选择企划项目，请先新建/切换项目")
        if db.get_project(pid) is None:
            raise market.MarketUploadError("企划项目不存在，请重新选择项目")
        raw = await file.read()
        parsed = market.parse_market_file(
            file_name=file.filename or "unnamed",
            file_bytes=raw,
            data_source=data_source,
            data_granularity=data_granularity,
            project_id=pid,
        )
        ds = db.add_market_dataset(
            project_id=pid,
            dataset_name=(dataset_name or parsed["dataset_name"]),
            data_source=data_source,
            data_scope="external",
            data_granularity=data_granularity,
            file_name=parsed["file_name"],
            source_file=parsed["source_file"],
            record_count=parsed["total_rows"],
            is_estimated=True,
            import_status="processing",
            status="processing",
            sheet_summary=json.dumps(parsed["sheets"], ensure_ascii=False),
        )
        db.add_execution_log(
            "market", "市场数据上传", "success",
            f"市场数据文件已上传待确认：{parsed['file_name']}（来源={data_source}，{parsed['total_rows']} 行）",
            json.dumps({"market_dataset_id": ds.id, "sheets": parsed["sheets"]}, ensure_ascii=False)[:1000],
        )
        return {
            "dataset": ds.to_dict(),
            "draft": {
                "dataset_id": ds.id,
                "file_name": parsed["file_name"],
                "data_source": data_source,
                "data_granularity": data_granularity,
                "dataset_name": ds.dataset_name,
                "main_sheet": parsed["main_sheet"],
                "mapping": parsed["mapping"],
                "preview": parsed["preview"],
                "sheets": parsed["sheets"],
                "review_sheets_detected": parsed["review_sheets_detected"],
                "total_rows": parsed["total_rows"],
                "record_count": parsed["total_rows"],
                "recognized_fields": parsed["recognized_fields"],
                "recognized_count": parsed["recognized_fields"],
                "recognized": [{"raw": k, "std": v} for k, v in parsed["mapping"].items() if v],
                "unrecognized": parsed["unrecognized_fields"],
                "unrecognized_fields": parsed["unrecognized_fields"],
                "is_estimated": True,
            },
            "main_sheet": parsed["main_sheet"],
            "mapping": parsed["mapping"],
            "preview": parsed["preview"],
            "sheets": parsed["sheets"],
            "review_sheets_detected": parsed["review_sheets_detected"],
            "total_rows": parsed["total_rows"],
            "recognized_fields": parsed["recognized_fields"],
            "unrecognized_fields": parsed["unrecognized_fields"],
        }
    except market.MarketUploadError as e:
        db.add_execution_log("market", "市场数据上传", "error", "市场数据上传失败", str(e))
        raise _api_error(400, _guess_error_code(400, str(e)), str(e) or "市场数据上传失败", str(e))
    except Exception as e:
        db.add_execution_log("market", "市场数据上传", "error", "市场数据上传异常", str(e))
        raise _api_error(500, "MARKET_UPLOAD_FAILED", "市场数据上传失败", str(e))


@app.post("/api/v1/market/datasets/{dataset_id}/confirm-mapping")
def confirm_market_mapping(dataset_id: int, payload: dict):
    """STEP 5-10：用户确认（或手动调整）字段映射 → 校验 → 质量评分 → 标准化存储 → 数据集就绪。"""
    mapping = payload.get("mapping")
    if not isinstance(mapping, dict) or not mapping:
        raise _api_error(400, "FIELD_MAPPING_REQUIRED", "部分字段无法自动识别，请确认字段映射", "缺少字段映射 mapping")
    try:
        result = market.import_market_dataset(dataset_id, mapping)
        return result
    except market.MarketUploadError as e:
        raise _api_error(400, _guess_error_code(400, str(e)), str(e) or "字段映射确认失败", str(e))
    except Exception as e:
        db.add_execution_log("market", "市场数据导入", "error", "市场数据导入异常", str(e))
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/v1/market/datasets")
def list_market_datasets(project_id: Optional[int] = None):
    pid = project_id if project_id is not None else project.get_active_project_id()
    return {"datasets": db.list_market_datasets(project_id=pid)}


@app.get("/api/v1/market/datasets/{dataset_id}")
def market_dataset_detail(dataset_id: int):
    ds = db.get_market_dataset(dataset_id)
    if ds is None:
        raise HTTPException(status_code=404, detail="市场数据集不存在")
    pid = project.get_active_project_id()
    if pid is None or ds.project_id != pid:
        raise HTTPException(status_code=403, detail="市场数据集不属于当前项目")
    return {"dataset": ds.to_dict()}


@app.post("/api/v1/market/datasets/{dataset_id}/remap")
def remap_market_dataset(dataset_id: int):
    """重新映射：重新解析原始文件并返回自动映射，供用户调整后再次 confirm-mapping。"""
    try:
        ds = db.get_market_dataset(dataset_id)
        if ds is None:
            raise market.MarketUploadError("市场数据集不存在")
        pid = project.get_active_project_id()
        if pid is None or ds.project_id != pid:
            raise market.MarketUploadError("市场数据集不属于当前项目")
        if not ds.source_file or not os.path.exists(ds.source_file):
            raise market.MarketUploadError("原始文件不存在，请重新上传")
        ext = os.path.splitext(ds.source_file)[1].lower()
        if ext in (".csv",):
            df = market._parse_csv(ds.source_file)
        else:
            sheets = market._parse_excel_sheets(ds.source_file)
            main_sheet = None
            for name, frame in sheets.items():
                if market.classify_sheet(name, frame) == "main":
                    main_sheet = name
                    break
            if main_sheet is None:
                raise market.MarketUploadError("无法定位商品数据工作表")
            df = sheets[main_sheet]
        mapping = market.auto_map_columns(df, market.MARKET_ALIASES)
        preview = json.loads(df.head(5).to_json(orient="records", force_ascii=False))
        return {
            "dataset_id": dataset_id,
            "mapping": mapping,
            "preview": preview,
            "total_rows": int(len(df)),
            "record_count": int(len(df)),
            "recognized_fields": [k for k, v in mapping.items() if v],
            "recognized_count": len([v for v in mapping.values() if v]),
            "unrecognized_fields": [k for k, v in mapping.items() if not v],
            "unrecognized": [k for k, v in mapping.items() if not v],
            "file_name": ds.file_name,
            "data_source": ds.data_source,
            "data_granularity": ds.data_granularity,
            "dataset_name": ds.dataset_name,
            "is_estimated": True,
        }
    except market.MarketUploadError as e:
        raise _api_error(400, _guess_error_code(400, str(e)), str(e) or "市场数据集操作失败", str(e))


@app.post("/api/v1/market/datasets/{dataset_id}/reanalyze")
def reanalyze_market_dataset(dataset_id: int):
    """重新分析：基于已导入标准化数据重算市场指标与 FACT（不改动原始数据）。"""
    try:
        ds = db.get_market_dataset(dataset_id)
        if ds is None:
            raise market.MarketUploadError("市场数据集不存在")
        pid = project.get_active_project_id()
        if pid is None or ds.project_id != pid:
            raise market.MarketUploadError("市场数据集不属于当前项目")
        result = market.analyze_market(dataset_id=dataset_id, project_id=pid)
        return result
    except market.MarketUploadError as e:
        raise _api_error(400, _guess_error_code(400, str(e)), str(e) or "市场数据分析失败", str(e))


@app.post("/api/v1/market/datasets/{dataset_id}/archive")
def archive_market_dataset(dataset_id: int):
    ds = db.get_market_dataset(dataset_id)
    if ds is None:
        raise HTTPException(status_code=404, detail="市场数据集不存在")
    pid = project.get_active_project_id()
    if pid is None or ds.project_id != pid:
        raise HTTPException(status_code=403, detail="市场数据集不属于当前项目")
    db.update_market_dataset(dataset_id, status="archived", import_status="archived")
    db.add_execution_log("market", "市场数据归档", "success", f"市场数据集已归档: {ds.dataset_name}", "")
    return {"dataset": db.get_market_dataset(dataset_id).to_dict()}


@app.delete("/api/v1/market/datasets/{dataset_id}")
def delete_market_dataset(dataset_id: int):
    """删除市场数据集（含商品/趋势明细与原始文件；前端需二次确认后调用）。"""
    ds = db.get_market_dataset(dataset_id)
    if ds is None:
        raise HTTPException(status_code=404, detail="市场数据集不存在")
    pid = project.get_active_project_id()
    if pid is None or ds.project_id != pid:
        raise HTTPException(status_code=403, detail="市场数据集不属于当前项目")
    source_file = ds.source_file
    ok = db.delete_market_dataset(dataset_id)
    if ok and source_file and os.path.exists(source_file):
        try:
            os.remove(source_file)
        except OSError:
            pass
    db.add_execution_log("market", "市场数据删除", "success", f"市场数据集已删除: {ds.dataset_name}", "")
    return {"deleted": ok, "dataset_id": dataset_id}


@app.get("/api/v1/market/analysis")
def market_analysis(project_id: Optional[int] = None, dataset_id: Optional[int] = None):
    """市场分析服务：16 项指标代码计算 + market_facts（缺字段返回 insufficient_data）。"""
    try:
        result = market.analyze_market(
            dataset_id=int(dataset_id) if dataset_id else None,
            project_id=int(project_id) if project_id else None,
        )
        return result
    except market.MarketUploadError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/v1/market/sources")
def market_sources():
    """市场数据来源与粒度选项（供前端下拉框）。"""
    return {
        "data_sources": market.MARKET_DATA_SOURCES,
        "granularities": market.MARKET_GRANULARITIES,
    }


# ───────────────────────── 市场洞察 Agent V1（市场大盘分析 / 单品类分析） ─────────────────────────

@app.post("/api/v1/market-insight/overview")
def market_insight_overview(payload: dict = None):
    """入口A 市场大盘分析：分析整个文创市场商品结构。

    输入：project_id（可选，默认当前激活项目）、dataset_ids（可选，默认全部 ready/warning）。
    输出：商品总数量、大类分布、细分类别分布、平台差异、AI市场总结。
    """
    payload = payload or {}
    pid = payload.get("project_id")
    try:
        from mvp.services import project as project_svc
        pid = int(pid) if pid is not None else project_svc.get_active_project_id()
        if pid is None:
            raise market_insight.MarketInsightError("尚未创建或选择企划项目，请先新建/切换项目")
        dataset_ids = payload.get("dataset_ids")
        result = market_insight.analyze_overview(project_id=pid, dataset_ids=dataset_ids)
        return {"result": result, "data_source": project.data_source_summary(pid)}
    except market_insight.MarketInsightError as e:
        db.add_execution_log("market-insight", "市场大盘分析", "error", "分析失败", str(e))
        raise _api_error(400, _guess_error_code(400, str(e)), str(e) or "市场大盘分析失败", str(e))
    except Exception as e:
        db.add_execution_log("market-insight", "市场大盘分析", "error", "分析异常", str(e))
        raise _api_error(500, "MARKET_INSIGHT_FAILED", "市场大盘分析失败", str(e))


@app.post("/api/v1/market-insight/category")
def market_insight_category(payload: dict = None):
    """入口B 单品类分析：分析某一具体商品类别的价格、销量与销售表现。

    输入：dataset_id（必填）、category（可选，指定分析数据集内的某一品类）、
    project_id（可选，默认当前激活项目）。
    输出：品类概览、价格带分布、销量/销售额贡献、TOP商品、AI分析结论。
    """
    payload = payload or {}
    dataset_id = payload.get("dataset_id")
    if not dataset_id:
        raise _api_error(400, "BAD_REQUEST", "缺少 dataset_id", "单品类分析必须指定数据集 dataset_id")
    pid = payload.get("project_id")
    try:
        from mvp.services import project as project_svc
        pid = int(pid) if pid is not None else project_svc.get_active_project_id()
        if pid is None:
            raise market_insight.MarketInsightError("尚未创建或选择企划项目，请先新建/切换项目")
        result = market_insight.analyze_category(project_id=pid, dataset_id=int(dataset_id),
                                                 category=payload.get("category"))
        return {"result": result, "data_source": project.data_source_summary(pid)}
    except market_insight.MarketInsightError as e:
        db.add_execution_log("market-insight", "单品类分析", "error", "分析失败", str(e))
        raise _api_error(400, _guess_error_code(400, str(e)), str(e) or "单品类分析失败", str(e))
    except Exception as e:
        db.add_execution_log("market-insight", "单品类分析", "error", "分析异常", str(e))
        raise _api_error(500, "MARKET_INSIGHT_FAILED", "单品类分析失败", str(e))


# ───────────────────────── N6 消费者需求分析 ─────────────────────────
@app.post("/api/v1/analysis/consumer")
def analyze_consumer(payload: dict):
    dataset_id = payload.get("dataset_id")
    force_llm = bool(payload.get("force_llm", False))
    pid = payload.get("project_id")
    try:
        analysis = consumer_analysis.analyze_consumer(
            int(dataset_id) if dataset_id else None,
            force_llm=force_llm,
            project_id=int(pid) if pid else None,
        )
        return {"analysis": analysis, "data_source": project.data_source_summary()}
    except consumer_analysis.llm_client.LLMNotConfiguredError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        db.add_execution_log("N6", "消费者需求洞察", "error", "分析失败", str(e))
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/v1/analysis/consumer")
def latest_consumer_analysis(project_id: Optional[int] = None):
    return {**consumer_analysis.get_latest_analysis(project_id=project_id), "data_source": project.data_source_summary()}



# ───────────────────────── AI-VOC 消费者洞察（产品化升级） ─────────────────────────
@app.post("/api/v1/analysis/consumer/voc")
def build_voc(payload: dict):
    dataset_id = payload.get("dataset_id")
    force_llm = bool(payload.get("force_llm", False))
    pid = payload.get("project_id")
    try:
        v = voc.build_voc(
            int(dataset_id) if dataset_id else None,
            force_llm=force_llm,
            project_id=int(pid) if pid else None,
        )
        return {"voc": v, "data_source": project.data_source_summary(int(pid) if pid else None)}
    except consumer_analysis.llm_client.LLMNotConfiguredError as e:
        db.add_execution_log(
            "N6", "AI-VOC消费者洞察", "error", "构建失败（LLM 未配置）",
            json.dumps({
                "endpoint": "POST /api/v1/analysis/consumer/voc",
                "http_status": 503,
                "exception": str(e)[:300],
                "project_id": pid,
                "dataset_id": dataset_id,
            }, ensure_ascii=False)[:2000],
        )
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        db.add_execution_log(
            "N6", "AI-VOC消费者洞察", "error", "构建失败",
            json.dumps({
                "endpoint": "POST /api/v1/analysis/consumer/voc",
                "http_status": 400,
                "exception": f"{type(e).__name__}: {str(e)[:300]}",
                "project_id": pid,
                "dataset_id": dataset_id,
            }, ensure_ascii=False)[:2000],
        )
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/v1/analysis/consumer/voc")
def latest_voc(project_id: Optional[int] = None):
    result = voc.get_latest_voc(project_id=project_id)
    if result.get("error"):
        db.add_execution_log(
            "N6", "AI-VOC消费者洞察", "error", "读取最近洞察失败",
            json.dumps({
                "endpoint": "GET /api/v1/analysis/consumer/voc",
                "exception": result["error"][:300],
                "project_id": project_id,
            }, ensure_ascii=False)[:2000],
        )
    # When a caller explicitly requests a project, provenance must describe that
    # project rather than the globally active one returned by the default summary.
    return {**result, "data_source": project.data_source_summary(project_id)}



# ───────────────────────── N8/N9 商品机会发现与机会池 ─────────────────────────
@app.post("/api/v1/opportunities/generate")
def generate_opportunities(payload: dict):
    force_llm = bool(payload.get("force_llm", False))
    pid = payload.get("project_id")
    try:
        result = opportunity.generate_opportunities(
            force_llm=force_llm,
            project_id=int(pid) if pid else None,
        )
        return {"result": result, "data_source": project.data_source_summary()}
    except consumer_analysis.llm_client.LLMNotConfiguredError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        db.add_execution_log("N8", "商品机会多维发现", "error", "生成失败", str(e))
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/v1/opportunities")
def opportunity_pool(project_id: Optional[int] = None):
    return opportunity.get_opportunity_pool(project_id=project_id)


@app.get("/api/v1/opportunities/cards")
def opportunity_cards(project_id: Optional[int] = None):
    """机会池卡片视图（产品化升级）：含证据链与六维评分占位（待计算）。只读当前项目。"""
    return {
        **opportunity.get_opportunity_cards(project_id=project_id),
        "data_source": project.data_source_summary(),
    }


@app.get("/api/v1/opportunities/{opportunity_id}")
def opportunity_detail(opportunity_id: int, project_id: Optional[int] = None):
    result = opportunity.get_opportunity_detail(opportunity_id, project_id=project_id)
    if result is None:
        raise HTTPException(status_code=404, detail="候选机会不存在")
    return result


# ───────────────────────── 经营驾驶舱（产品化升级） ─────────────────────────
@app.get("/api/v1/dashboard/summary")
def dashboard_summary(project_id: Optional[int] = None):
    """经营驾驶舱：全部指标来自系统真实数据计算（当前项目数据空间）。"""
    return {
        **dashboard.get_dashboard_summary(project_id=project_id),
        "data_source": project.data_source_summary(),
    }


# ───────────────────────── 执行日志 ─────────────────────────
@app.get("/api/v1/logs")
def execution_logs(limit: int = 100):
    return {"logs": db.list_execution_logs(limit=limit)}

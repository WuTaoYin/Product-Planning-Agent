# 企业接入与部署

## 服务边界

默认绑定 `127.0.0.1`。需要服务间调用时，为每个部署独立设置 `MVP_ENTERPRISE_TOKEN` 与 `MVP_ENTERPRISE_TRUSTED_HOSTS`。后者是允许访问的逗号分隔主机名。接入 HTTPS 反向代理，保留请求的 Host，并限制请求体大小与并发。浏览器使用 HTTP Basic 用户名 `admin` 和该部署凭据。机器调用使用 `Authorization: Bearer <token>`。运行一个 Uvicorn worker，备份数据目录及数据库。项目隔离用于单组织内业务数据区分。不同企业分别部署各自的工作区、凭据和存储。

运行参数 `--data-dir` 指定数据库、项目文件和导入材料目录。环境变量 `MVP_USER_DATA_DIR` 可单独指定本地供应商配置及浏览器状态根目录。服务端密钥可由部署环境注入，包括 DeepSeek 或兼容模型的 `MVP_LLM_API_KEY`、TikHub 的 `TIKHUB_API_KEY`、Apify 的 `APIFY_TOKEN`。配置页只返回配置状态。已有供应商授权和计费由企业账号管理。

## 选品智能体

| 操作 | HTTP 入口 |
| --- | --- |
| 查询版本、扩展入口和可用功能 | `GET /api/v1/integrations` 和 `GET /api/v1/research/capabilities` |
| 创建项目与研究 | `POST /api/v1/projects` 和 `POST /api/v1/research/runs` |
| 录入研究范围 | `POST /api/v1/research/runs/{run_id}/scope` |
| 提交企业数据 | `POST /api/v1/research/runs/{run_id}/inputs` |
| 执行、确认单品和恢复 | 同一研究路径下的 `start`、`confirm` 和 `resume` |
| 查询运行状态、证据和阶段成果 | 同一研究路径下的 `stages`、`collection`、`voc` 和 `artifacts/{artifact_id}` |
| 导出设计简报 | `GET /api/v1/integrations/design-briefs/{run_id}` |

标准导入使用 multipart 的 `file`、`kind` 与 `platform`，`kind` 支持 `product`、`comment`、`video`、`survey`、`survey_wave2`。JSON 可提交对象数组，商品常用 `id`、`name`、`category`、`price`、`sales`，评论常用 `id`、`text`、`product_id`、`product_name`、`category`。保留原始平台 ID 方便跨源归因。在等待阶段导入，先轮询状态，再提交需要人工确认的选品。无授权数据时，适配器的替代输入也是这条接口。

## 企业采集适配器

部署方设置 `MVP_ENTERPRISE_COLLECTOR_URL`、`MVP_ENTERPRISE_COLLECTOR_TOKEN` 和 `MVP_ENTERPRISE_COLLECTOR_PLATFORMS`。地址使用 HTTPS 或本机环回 HTTP。平台为逗号分隔的内置平台标识，例如 `taobao,douyin`。服务端用 `Authorization: Bearer <token>` 向固定地址发送 JSON。指定平台的在线研究使用该适配器，配置不完整时显示待配置状态。能力接口提供启用平台、协议版本和配置状态。

企业服务负责按照自身授权检索和返回数据。检索请求包含关键词和每个关键词的条数上限。评价请求包含通过相关性审核的父记录 ID 和每条父记录的评价上限。商品评价还需要研究任务显式启用。商品和评论会沿用现有的清洗、归档和证据关联流程。

```json
{
  "schema_version": "enterprise_collector_v1",
  "platform": "taobao",
  "channel": "ecommerce",
  "operation": "search",
  "keywords": ["桌面收纳"],
  "limit": 5
}
```

```json
{
  "schema_version": "enterprise_collector_v1",
  "platform": "taobao",
  "channel": "ecommerce",
  "operation": "search",
  "status": "success",
  "items": [{"id": "SKU-001", "name": "桌面收纳盒", "category": "桌面收纳", "price": 25, "currency": "CNY", "source_url": "https://catalog.example.invalid/items/SKU-001"}]
}
```

响应使用 HTTP 200 和 `Content-Type: application/json`，回填请求的 `schema_version`、`platform`、`channel` 与 `operation`。`status` 可取 `success`、`partial`、`empty`、`unsupported`。有数据时使用 `success` 或 `partial`，无数据时返回空数组并标为 `empty` 或 `unsupported`。记录须提供稳定 `id` 与可核查的 `source_url`。社交搜索使用 `channel: "social"`，记录同时包含 `title`、`is_video`，可选 `description`。视频可用发布文案策略审核，平台没有视频全文时保留内容缺口状态。

评论请求使用 `parent_ids` 替代 `keywords`。社媒评论的 `operation` 为 `comments`，商品评价为 `ecommerce_comments`。两种响应都使用 `comments` 数组，记录包含 `id`、`parent_id`、`text`、`source_url`，可选 `published_at`、`likes` 与 `rating`。每条评论应归属请求中的父记录。响应上限为 8 MiB 且最多 10,000 条。供应商可在达到时限或分页预算时返回已取得的部分记录。适配器仅保存合同规定的记录字段。最近采集验证写在工作区的 `.local/collector_live_verification.json`，记录状态和条数。

## 导出设计简报

工作台和导出接口以 `{ "design_brief": ... }` 提供设计方向、研究证据和建议，便于企业内部归档或人工评审。

研究方先确认设计原型、产品和风格。可以设置 `MVP_CREATIVE_MATERIAL_CATALOG`，指向部署方管理的授权素材目录 JSON 文件。文件内容为对象数组，每项提供 `id`、`name` 以及可选的授权和来源字段。设计方向保存后，工作台按 `prototype_id` 关联目录记录。

## 接入外部评分智能体

新建研究时设置 `settings.analysis_provider=external`。研究到达 `waiting_scoring` 后，调用 `GET /api/v1/integrations/research/{run_id}/scoring/{wave}/input` 获取冻结输入和 `input_snapshot_id`。将匹配该快照的结果提交到同一路径的 `PUT .../result`，携带 `input_snapshot_id`、`provider_version`、`result_payload` 和可选的 `evidence_refs`。框架核对当前波次、快照、候选和证据编号。收到 `ready_to_resume` 后，调用研究的 `POST .../resume`，第一波继续进入选品确认，第二波继续形成企划。

## 供应商与部署范围

默认使用内置 Python 引擎。前端提供「大类研究」和「单品深研」两个独立入口。分别选择对应项目并创建任务，大类任务执行第一波，单品任务独立执行第二波，研究对象由用户填写。已有双波任务和连续双波 API 仍可用于集成。研究页的证据和报告可离线查看。「分析」「优化」和其他问答均使用已配置模型及当前任务材料。浏览器采集需要准备支持的浏览器会话。可通过文件输入接入有授权的企业数据供应商。

### 本地 Skill 与内置 Agent

本地 `product-research` Skill 通过 CLI 访问当前运行的工作台。用 `python scripts/dsh_research_bridge.py --port 8000 capabilities` 检查服务，用 `list`、`status RUN_ID` 和 `artifacts RUN_ID` 获取任务数据。桥接接受本机端口，启用企业令牌时从进程环境读取 `MVP_ENTERPRISE_TOKEN`。

要启用内置 DSH 工具调度及聊天，需要 Node.js 24.9 或更新版本。在项目根目录把 `npm_config_cache` 设置为 `.local/dsh-npm-cache` 的绝对路径，然后运行：

```text
npx --yes --package=@deepseek-ai/dsh@0.2.2-rc.1 dsh --version
python scripts/dsh_agent.py check
```

可用 `DSH_NPM_CACHE` 指定既有 npm 缓存。配置受支持的 DeepSeek 官方模型和密钥，设置 `MVP_USE_DSH=1`，重启工作台。Agent 使用随包 Skill 和绑定当前任务的工具。数据由工作台的采集 API、企业适配器或已导入文件提供。

当前持久化以 SQLite 和单进程任务调度为基础。跨租户权限、企业 SSO、任务队列集群、统一审计和高可用存储属于后续部署扩展，需由集成方根据并发量与合规要求配置。

## 业务能力边界

旧版 `/api/v1/workflow/nodes` 返回 N1–N20 目录和各节点状态。独立的双波研究接口已覆盖选品、报告、证据核查和设计方向。旧目录中的经营趋势、SKU 与成本核算、上市后验证及策略回流仍是规划节点。企业可通过项目文件及标准采集契约导入经营数据，经外部评分契约提交对当前研究有证据绑定的结果。要把这些规划节点变成持续的经营闭环，仍需接入企业 ERP、销售及成本数据、实际结果和业务规则。

实时平台采集、付费模型及企业内部服务均依赖部署方自己的授权。离线验收覆盖合成数据、模拟供应商、研究状态和报告导出。实时数据质量及评分效度要由部署方按行业数据复核。

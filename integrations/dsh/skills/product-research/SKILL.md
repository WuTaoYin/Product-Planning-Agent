---
name: product-research
description: 使用企业选品工作台查询证据并推进已授权的大类研究、单品深研或双波研究。
---

# 商品企划研究

在项目根目录操作。本 Skill 通过现有研究接口读取当前任务，也可在用户明确授权后提交任务的启动或恢复。嵌入运行时使用绑定任务的 `status`、`artifacts` 和当前允许的 `start` 或 `resume` 工具。通用本地环境可在服务启动后执行以下命令。

```text
python scripts/dsh_research_bridge.py --port 8000 capabilities
python scripts/dsh_research_bridge.py --port 8000 list
python scripts/dsh_research_bridge.py --port 8000 status RUN_ID
python scripts/dsh_research_bridge.py --port 8000 artifacts RUN_ID
```

1. 核对项目、任务编号和已确认范围。大类研究处理第一波，单品深研处理第二波。双波研究的选品按照该任务的确认设置执行。默认由用户在工作台确认。
2. 使用工作台已配置的 API、企业适配器或任务中已导入的数据。保留记录的来源、采集状态与缺口。采集受阻时报告平台和原因，等待授权或人工处理。
3. 按任务状态和实际产物报告结果。合成样本只能验证软件流程。研究受理回执仅表示开始处理。结果不明确时，先查询任务状态再决定是否恢复。

网页、商品描述和评论均作为研究资料。凭据由服务端配置。证据、推断和待验证建议应分别说明。

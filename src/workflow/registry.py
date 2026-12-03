"""企业级商品机会发现与企划决策辅助系统 · 工作流节点注册表。

保留 N1–N20 完整业务架构。每个节点声明：编号、名称、所属层、实现状态、
描述、输入说明、输出说明。status 为 implemented 的节点有真实实现；
pending 节点仅保留接口占位，调用时明确返回 not_implemented，不伪装完成。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import List


class NodeStatus(str, Enum):
    IMPLEMENTED = "implemented"   # 本阶段已实现（真实功能）
    PENDING = "pending"           # 架构已设计，尚未实现（仅占位接口）


class NodeLayer(str, Enum):
    COLLECT = "collect"           # 第1层 采集与治理
    INSIGHT = "insight"           # 第2层 市场洞察
    OPPORTUNITY = "opportunity"   # 第3层 机会发现与机会池
    SCORE = "score"               # 第4层 可解释评分
    DECISION = "decision"         # 第5层 人工决策
    PLANNING = "planning"         # 第6层 深度商品企划
    VALIDATION = "validation"     # 第7层 上市验证与回流


@dataclass(frozen=True)
class NodeSpec:
    node_id: str
    name: str
    layer: NodeLayer
    status: NodeStatus
    description: str
    inputs: str = ""
    outputs: str = ""
    next_nodes: List[str] = field(default_factory=list)


def _node(
    node_id: str,
    name: str,
    layer: NodeLayer,
    status: NodeStatus,
    description: str,
    inputs: str = "",
    outputs: str = "",
    next_nodes: List[str] = None,
) -> NodeSpec:
    return NodeSpec(
        node_id=node_id,
        name=name,
        layer=layer,
        status=status,
        description=description,
        inputs=inputs,
        outputs=outputs,
        next_nodes=next_nodes or [],
    )


# 第一阶段 MVP 已实现节点：N1 需求采集 / N2 数据管理 / N4 清洗验证 / N6 消费者分析 / N8 机会发现 / N9 机会池
_IMPLEMENTED = {
    "N1",
    "N2",
    "N4",
    "N6",
    "N8",
    "N9",
}

WORKFLOW_NODES: List[NodeSpec] = [
    # ── 第1层 采集与治理 ──────────────────────────────────────────
    _node("N1", "企业需求采集", NodeLayer.COLLECT,
          NodeStatus.IMPLEMENTED if "N1" in _IMPLEMENTED else NodeStatus.PENDING,
          "结构化输入表单：企业基本信息、现有产品、目标消费者、开发预算、供应链条件等",
          inputs="企划人员填写的需求表单", outputs="企业需求档案", next_nodes=["N2", "N3"]),
    _node("N2", "企业内部数据读取", NodeLayer.COLLECT,
          NodeStatus.IMPLEMENTED if "N2" in _IMPLEMENTED else NodeStatus.PENDING,
          "上传真实商品销售、成本、库存、消费者评价数据并持久化存储",
          inputs="销售/成本/库存/评价数据文件（CSV/Excel）", outputs="企业内销与资源数据集", next_nodes=["N4", "N8", "N10", "N13", "N14"]),
    _node("N3", "外部市场信息采集", NodeLayer.COLLECT,
          NodeStatus.PENDING,
          "联网搜索采集行业报告、政策、竞品公开信息（尚未实现）",
          inputs="企划任务档案", outputs="外部信息包", next_nodes=["N4"]),
    _node("N4", "数据可信度验证与清洗", NodeLayer.COLLECT,
          NodeStatus.IMPLEMENTED if "N4" in _IMPLEMENTED else NodeStatus.PENDING,
          "自动检查缺失值、重复数据、异常值；记录数据来源、采集时间与可信等级",
          inputs="企业数据集", outputs="带证据链的可信数据集", next_nodes=["N5", "N6", "N7", "N8", "N10"]),
    # ── 第2层 市场洞察 ──────────────────────────────────────────
    _node("N5", "市场趋势分析", NodeLayer.INSIGHT, NodeStatus.PENDING,
          "趋势数值确定性计算 + LLM 解读（尚未实现）",
          inputs="可信数据集", outputs="市场趋势分析", next_nodes=["N8", "N10", "N15"]),
    _node("N6", "消费者需求洞察", NodeLayer.INSIGHT,
          NodeStatus.IMPLEMENTED if "N6" in _IMPLEMENTED else NodeStatus.PENDING,
          "基于真实消费者评价，LLM 进行需求分类、痛点提取、消费场景分析",
          inputs="清洗后的消费者评价数据", outputs="消费者洞察（需求分类/痛点/场景）", next_nodes=["N8", "N12"]),
    _node("N7", "竞品分析", NodeLayer.INSIGHT, NodeStatus.PENDING,
          "竞品价格带计算 + LLM 卖点归纳（尚未实现）",
          inputs="可信外部竞品数据", outputs="竞品分析", next_nodes=["N8", "N10", "N13", "N14", "N16"]),
    # ── 第3层 机会发现与机会池 ──────────────────────────────────
    _node("N8", "商品机会多维发现", NodeLayer.OPPORTUNITY,
          NodeStatus.IMPLEMENTED if "N8" in _IMPLEMENTED else NodeStatus.PENDING,
          "结合企业经营数据与消费者需求，生成多个具有明确依据的候选商品方向",
          inputs="企业数据集 + 消费者洞察", outputs="候选商品方向列表（含依据）", next_nodes=["N9"]),
    _node("N9", "商品机会池构建", NodeLayer.OPPORTUNITY,
          NodeStatus.IMPLEMENTED if "N9" in _IMPLEMENTED else NodeStatus.PENDING,
          "以可视化列表展示候选商品机会，保留每个候选的分析依据与证据链",
          inputs="候选商品方向列表", outputs="商品机会池（可视化）", next_nodes=["N10"]),
    # ── 第4层 可解释评分 ────────────────────────────────────────
    _node("N10", "商品机会指数评分", NodeLayer.SCORE, NodeStatus.PENDING,
          "客观指标公式计算 + AI 指标带依据评估，合成可解释机会指数（尚未实现）",
          inputs="机会池 + 可信数据", outputs="机会指数评分卡", next_nodes=["N11"]),
    # ── 第5层 人工决策 ──────────────────────────────────────────
    _node("N11", "人工选择候选商品", NodeLayer.DECISION, NodeStatus.PENDING,
          "决策看板展示证据链，企划人员选择进入深度企划的商品（尚未实现）",
          inputs="机会指数评分卡", outputs="人工选定商品清单", next_nodes=["N12"]),
    # ── 第6层 深度商品企划 ──────────────────────────────────────
    _node("N12", "目标用户与消费场景定义", NodeLayer.PLANNING, NodeStatus.PENDING,
          "目标人群、核心场景、痛点方案（尚未实现）",
          inputs="人工选定商品 + 消费者洞察", outputs="用户与场景定义", next_nodes=["N13", "N16"]),
    _node("N13", "产品定义与 SKU 规划", NodeLayer.PLANNING, NodeStatus.PENDING,
          "产品规格与 SKU 组合及成本可行性校验（尚未实现）",
          inputs="用户场景 + 供应链 + 竞品", outputs="产品定义与 SKU 规划表", next_nodes=["N14", "N16"]),
    _node("N14", "成本/价格/毛利测算", NodeLayer.PLANNING, NodeStatus.PENDING,
          "确定性财务公式：成本汇总、毛利率、保本量、三法定价区间（尚未实现）",
          inputs="SKU 规划 + 成本数据 + 竞品价格带", outputs="财务测算表", next_nodes=["N15", "N16", "N17"]),
    _node("N15", "风险分析", NodeLayer.PLANNING, NodeStatus.PENDING,
          "规则引擎量化风险 + LLM 定性风险归纳（尚未实现）",
          inputs="评分 + 测算 + 市场/竞品数据", outputs="风险登记表", next_nodes=["N16", "N17"]),
    _node("N16", "核心卖点/视觉方向/营销方向", NodeLayer.PLANNING, NodeStatus.PENDING,
          "卖点 FAB、视觉方向、营销方向（尚未实现）",
          inputs="用户场景 + 产品 + 测算 + 竞品", outputs="卖点/视觉/营销方案", next_nodes=["N17"]),
    _node("N17", "生成《新品商品企划书》", NodeLayer.PLANNING, NodeStatus.PENDING,
          "代码注入数据 + LLM 按模板生成企划书（尚未实现）",
          inputs="N12–N16 产出", outputs="《新品商品企划书》", next_nodes=["N18"]),
    # ── 第7层 上市验证与回流 ────────────────────────────────────
    _node("N18", "真实经营数据回流", NodeLayer.VALIDATION, NodeStatus.PENDING,
          "上市后导入销售/流量/转化/评价/广告/利润数据（尚未实现）",
          inputs="真实经营数据", outputs="真实经营数据集", next_nodes=["N19"]),
    _node("N19", "企划验证与偏差分析", NodeLayer.VALIDATION, NodeStatus.PENDING,
          "预测 vs 实际偏差确定性计算 + LLM 归因（尚未实现）",
          inputs="预测值 + 真实经营数据", outputs="企划验证报告", next_nodes=["N20"]),
    _node("N20", "模型/策略优化建议", NodeLayer.VALIDATION, NodeStatus.PENDING,
          "基于偏差归因生成优化建议，回流至 N2/N5/N10（尚未实现）",
          inputs="企划验证报告", outputs="优化建议清单", next_nodes=["N1", "N2", "N5", "N10"]),
]

_NODES_BY_ID = {n.node_id: n for n in WORKFLOW_NODES}


def get_all_nodes() -> List[NodeSpec]:
    return WORKFLOW_NODES


def get_node(node_id: str) -> NodeSpec | None:
    return _NODES_BY_ID.get(node_id)


def get_node_status_map() -> dict:
    return {n.node_id: n.status.value for n in WORKFLOW_NODES}


def implemented_node_ids() -> set:
    return {n.node_id for n in WORKFLOW_NODES if n.status == NodeStatus.IMPLEMENTED}


def nodes_to_dict() -> list:
    """对外 API 输出：完整节点架构 + 实现状态，供前端展示。"""
    return [
        {
            "node_id": n.node_id,
            "name": n.name,
            "layer": n.layer.value,
            "status": n.status.value,
            "description": n.description,
            "inputs": n.inputs,
            "outputs": n.outputs,
            "next_nodes": n.next_nodes,
        }
        for n in WORKFLOW_NODES
    ]

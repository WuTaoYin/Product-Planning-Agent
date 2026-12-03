# Product Planning Agent

[简体中文](README.md) · **English**

> Commercial use requires the author's prior written permission. For project integration or commercial licensing, see the author's GitHub profile. [WuTaoYin](https://github.com/WuTaoYin)

## Overview

**Project scope.** This is a starter framework for building a tailored enterprise product research tool. It provides a locally runnable workspace, two research workflows, and integration interfaces. Before production use, teams need to connect authorized data sources and models, adapt collection, analysis, and scoring rules to their categories and business needs, and configure access controls, deployment, and operations.

Product Planning Agent is a starter framework for an enterprise e-commerce product research agent. It supports product selection and assortment planning through category research and product deep dives, with competitor analysis, consumer insights, customer review analysis, and social listening workflows. It brings product listings, prices, platform-displayed sales figures, social media content, consumer comments, and internal files into a research project. Teams can define the scope, organize the evidence, compare opportunities, and give colleagues a record they can review.

**Category research** helps teams choose what to investigate further, such as comparing the available supply and recurring customer needs for notebooks, pencil cases, and desktop organizers. **Product deep dive** starts with a specific product and examines comparable listings, observed prices, and customer pain points. A team can run both in separate projects or start directly with a product it already has in mind.

Outputs include candidate comparisons, competitor and pain-point analyses, source records, stage reports, and structured exports. The analysis retains sources, measurement definitions, and gaps in coverage so the business team can make the final selection. Enterprises can connect product catalogs, authorized collection services, or custom scoring. Developers can use the REST API, the bundled local Skill, or the optional DSH Agent.

## Two Independent Research Workflows

| Workflow | When to use it | Main outputs |
| --- | --- | --- |
| Category research (`大类研究`) | You have a category scope and want to compare several product opportunities, such as notebooks, pencil cases, and organizers within stationery | Evidence comparisons, candidate product directions, source records, and a research report |
| Product deep dive (`单品深研`) | You know which product to research, such as a pocket notebook | Comparable products, observed price ranges, customer pain points, and improvement proposals |

Each workflow has its own task, scope confirmation, execution, and archive. To follow up on a category finding, create a product deep dive in the target project and enter the selected product manually.

## Research Workflow

```mermaid
flowchart LR
    A["Project 1: Create category research"] --> B["Confirm the category scope and collect evidence by source"]
    B --> C["Compare product opportunities and export the category report"]
    D["Project 2: Create a product deep dive"] --> E["Confirm the target product and collect evidence by source"]
    E --> F["Review competing products, prices, and pain points, then export the proposal"]
    C -.->|Enter the selected product manually when needed| D
```

### 1. Create a Project and Research Task

Open an existing project or create one for the business topic. Choose category research or product deep dive, then enter the category or specific product. The project groups uploads and past tasks. Each task records its own scope, collection settings, execution status, and deliverables.

### 2. Choose Evidence Sources

| Data mode | What to do | Typical use |
| --- | --- | --- |
| Historical data (`历史真实数据`) | Reuse materials in the current project or import CSV, Excel, or JSON files | Analyze internal product records, historical market listings, or authorized reviews |
| Online collection (`在线采集`) | Configure a provider or enterprise collector and select the e-commerce and social platforms to use | Collect available listings and content using the confirmed search terms |
| Synthetic backtest (`模拟回测`) | Select this mode for the task and the workspace generates synthetic sample data | Walk through the research steps and check stage reports and exports |

Use the settings page to configure the language model, TikHub, or Apify. For a custom enterprise collection service, the deployer sets its endpoint and supported platforms. Model access and data collection are configured separately.

### 3. Confirm Scope and Sampling

Review the product definition, use cases, geography, and exclusions. Edit the proposed search terms, the number of items to collect per term, and the comment target. For a pocket notebook, for example, the scope could include small paper notebooks and exclude electronic note-taking devices. The task retains the confirmed scope and keywords so reviewers can trace how the sample was obtained.

### 4. Collect Evidence by Source

- **E-commerce platforms.** Collect product titles, prices, and any sales figures the platform displays. Record the source and how each figure is defined. Check product names, categories, and specifications to retain comparable listings within scope.
- **Social platforms.** Review available post titles or captions for relevance, then retrieve their comments. Keep the original comments linked to the source posts or videos so reviewers can see what people were discussing.
- **Enterprise files and external data.** When a task accepts supplemental input, import authorized records as products, comments, or videos for the relevant study.

Collection status shows sample counts, available sources, and blockers. The task view lets the team check progress, resume research as the task state allows, and address missing inputs.

### 5. Clean the Data and Review the Sample

Deduplicate product listings and check their relevance. Deduplicate comments and filter them for scope and semantic relevance. Source records retain provenance, timestamps, evidence IDs, and screening decisions. The comment visualization (`评论星云`) lets reviewers find original comments by topic or keyword.

### 6. Compare Candidates in Category Research

Use the product selection view (`选品决策`) to compare product coverage, price distributions, platform-displayed sales figures, and social feedback. Metrics are shown separately by platform and observation window. The business team selects a direction based on positioning, supply constraints, and gaps in evidence. To investigate a candidate, create a separate product deep dive in the target project and enter the product manually.

### 7. Turn Competitor Evidence and Pain Points into a Proposal

Confirm the product definition, use cases, and search terms for the deep dive, then review comparable products and observed price bands. Pain points link back to qualifying source content and original comments. Occurrence counts use distinct qualifying posts or videos, with comment counts shown alongside them. For example, comments about a pocket notebook springing shut can motivate a binding change and a lay-flat test. Use the evidence to propose changes to specifications, materials, usability, or product information.

### 8. Ask Follow-Up Questions, Review, and Archive

Use the results Q&A (`结果问答`) to ask which complaints cluster around the same use case or which price band needs more comparable listings. The language model answers using the task's research materials. With the optional DSH integration enabled, the task-bound agent can query evidence and invoke research operations within its permissions. Download the source records from `原始资料与补充输入` and revisit existing deliverables from the research history.

| Deliverable | Use |
| --- | --- |
| Excel product and comment records | Review original records, sources, and sampling definitions |
| Stage reports and generated Word and JSON files | Review the scope, collection, cleaning, and analysis, and archive or ingest the results |
| Product improvement proposal and JSON design brief | Document evidence-backed directions, improvement goals, and follow-up validation |

## Research Basis and Public Data Validation

### Published Research

- **Discovering customer needs in reviews.** Timoshenko and Hauser (2019) compared random sampling with methods based on informativeness and semantic diversity. In a kitchen appliance case, each group reviewed 2,000 sentences. The informativeness and diversity group identified 97 distinct needs and the random group identified 84. This supports sampling informative comments across different topics to retain less frequent needs. [Marketing Science](https://doi.org/10.1287/mksc.2018.1123)
- **Linking pain points to product attributes and original comments.** Hu and Liu (2004) studied how to extract product features from reviews and summarize opinions by feature. Product deep dives use this approach to link concerns about materials, dimensions, and durability to comments reviewers can inspect. [ACM KDD](https://doi.org/10.1145/1014052.1014073)
- **Examining commerce and social signals by source.** Jia et al. (2023) matched Tmall reviews, Bilibili review videos, and monthly sales for 300 foundation products. Adding the number of Bilibili review videos increased the model's in-sample adjusted R² from 0.25 to 0.29. The project draws on the study's cross-platform matching approach and presents evidence by source. [Journal of Theoretical and Applied Electronic Commerce Research](https://doi.org/10.3390/jtaer18030064)
- **Interpreting word of mouth by platform, category, and metric.** Babić Rosario et al. (2016) synthesized 96 studies and found that the relationship between electronic word of mouth and sales varies with the platform, product, and metric. Category research retains measurement definitions by source so business users can decide how to weigh each signal. [Journal of Marketing Research](https://doi.org/10.1509/jmr.14.0380)

### Public Data Checks

- **Review sampling replay.** A prior experiment replayed different sampling allocations using 314 public reviews across five electronics products released by Hu and Liu. With a fixed budget of 30 samples, covering several product categories recovered more original attribute labels. Within a single category, splitting samples equally between two cameras gave a result between the two runs that sampled only one camera each. Sampling breadth and depth depend on the research target. [UIC public review data](https://www.cs.uic.edu/~liub/FBS/sentiment-analysis.html)
- **Time-based sales holdout.** A prior experiment used 3,904 SKUs with existing transaction history from UCI Online Retail II and held out the following six months, covering 23,424 SKU-months. The Spearman rank correlation between historical cumulative sales and subsequent cumulative sales was **0.6424**. Adding price to the same simple forecasting model changed the error by almost zero, with a 95% bootstrap interval spanning zero. [UCI Online Retail II](https://doi.org/10.24432/C5CG6D)

These results inform the design of review-based needs discovery, evidence comparison across sources, and a baseline using historical sales. Sales for new products, competitive intensity, and profitability require follow-up transaction, cost, and pilot sales data from the target market.

## Install and Run Locally

Use Python 3.12 or later. Create a virtual environment at the repository root.

```bash
python -m venv .venv
```

Activate it with `.\.venv\Scripts\Activate.ps1` in Windows PowerShell or `source .venv/bin/activate` on macOS and Linux. Then install the dependencies and start the server.

```bash
python -m pip install -r requirements-mvp.txt
python src/mvp_app.py
```

Open the research workspace in your browser. [Local workspace](http://127.0.0.1:8000/research)

Before using online collection or model Q&A, configure your DeepSeek or OpenAI-compatible model, TikHub, or Apify as applicable. API keys are managed on the server. [Provider settings](http://127.0.0.1:8000/settings/providers)

## Enterprise Integration

- **Bring your own data.** Upload product, comment, or video records through the task input API, or connect an authorized source through an enterprise collector.
- **Bring your own scoring.** Read the frozen input snapshot for the relevant research stage, submit scores that match its snapshot, candidate, and evidence IDs, and resume the task.
- **Run the research programmatically.** Use the REST API to create and start tasks and retrieve status and outputs. The bundled local Skill is also available. The optional DSH Agent requires its runtime and a supported DeepSeek model.
- **Verify and deploy.** Tests cover both independent research entry points and synthetic backtests. Live collection depends on the configured services, account permissions, platform coverage, and quotas.

See the integration guide for deployment settings, collection protocols, and scoring interfaces. [Enterprise integration and deployment guide (Chinese)](docs/integration.md) · [Local OpenAPI documentation](http://127.0.0.1:8000/docs)

## Development Checks

```bash
python -m pytest -q
```

To walk through both research workflows from scope confirmation to export, create two projects in the workspace and select synthetic backtesting for category research in one and a product deep dive in the other. Live platform collection requires your own configured service and account access.

## License and Contact

The original source and documentation are publicly available under a noncommercial license. Commercial use requires prior written permission from the author. Bundled third-party components and fonts follow their own licenses. [Project license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md) · [Integration and licensing contact](https://github.com/WuTaoYin)

---
name: market-sizing
description: >-
  Structured, visual, deterministic market sizing & TAM/SAM/SOM co-pilot skill for
  business decision-makers (PMs, strategy/business analysts, founders). Use whenever
  the user asks to estimate, size, validate, or revise a Chinese market size, industry
  scale, market capacity, or TAM/SAM/SOM (e.g. "测算市场规模", "市场空间有多大",
  "TAM/SAM/SOM", "行业规模测算", "重算/修订 market-sizing 模型"). Standardizes and
  visualizes the process, logic tree, data sources, and guardrails to assist humans
  in making and tuning market sizing models (never black-box mental math), generating
  model.yaml + report.md + offline dual-view dashboard.html.
---

# 市场规模测算 Skill（Market Sizing Co-pilot）

面向在职业务决策者（产品经理、战略/商业分析、市场分析、创业者）的**流程化、可视化、确定性**市场规模测算副驾驶。

> **核心定位（第一性原理）**：核心目的不是替人算出“唯一精准答案”，而是将市场规模测算的**过程、逻辑、数据、规则**流程化与可视化——**辅助人做测算，而非替代人做测算**。
> - **AI 负责**：锁清 6 维口径、搭好正交逻辑树、找准权威事实与出处、守住防错规则、零心算确定性算账；
> - **人负责**：审视逻辑拆解、结合行业体感调整关键假设、自主判断并拍板。

---

## 一、 全局不可违背红线（Always-On Guardrails）

1. **Gate 1 零预填硬门禁**：用户未确认全部 6 项硬口径（品类边界 / 地域边界 / 时间年份 / 量额口径 / 计算节点 / 目标层级）前，**严禁预填未提及维度的默认值，严禁检索任何市场规模数字，严禁建模或输出任何规模估算**（仅在品类未命中本地预置时，允许 1~2 次轻量分类标准定义核查 Taxonomy Lookup 并标出处）。
2. **框架先行，禁止看菜下饭**：Gate 1 通过后必须先走 S2 设计清晰的计算公式树与《待寻源指标清单》并经 Gate 2 确认，再进 S3 寻源找数。
3. **历史基线零估算，未来假设才留活**：
   - **历史基线年（`historical`）与所有预测路径的历史起跑基数**：必须直接采信权威公开实绩或用户本地一手资料，**单路径立基线，不做双路径交叉校验，且严禁拿拍脑袋估算（`placeholder`）拼凑历史实绩或历史起跑基数**；如果某条路径连核心历史起跑基数都查不到权威真数，应直接退回 S2 换一条有真实底座的路径（若细分交叉维度无官方历史实绩，则默认不设历史细分盘 `ACTUAL_SEGMENT`，仅在未来预测年展开 SAM/SOM）；
   - **未来预测年（`forecast`）**：构建相互独立的**主路径（路径 A）**与**校验路径（路径 B）**交叉印证，并在呈现时**拆卡独立展示**（严禁把两条路径拼成 `A ~ B` 误导为置信区间）。
4. **零 LLM 心算**：所有中间节点、总盘结果、同比增长/CAGR、偏差率、单因子 `±10%` 敏感性、差距归因与收敛反演、版本 Diff，**100% 交由 `scripts/calc.py` 与前端纯 JS 引擎确定性计算**，严禁大模型心算或手拼结果数字。
5. **事实找准，假设留活（三要素绑定 + 防编造红线）**：
   - 每个计算参数必须绑定 `公式 + 假设逻辑与依据 + 来源/参考`；严禁虚构报告/链接/页码，严禁将无出处自媒体或未核验原文的 AI 摘要直接入账，严禁绕过/破解登录墙、付费墙或验证码，严禁为凑绿灯私改假设（“射箭画靶”）；
   - 客观事实底座（历史实绩、宏观人口/保有量、财报）按 `BYOD 本地投喂 > A 级源 > B 级源` 严格溯源；未来预测假设找不到现成公开基准时，**不强求“唯一真相”**，坦诚写清假设逻辑、影响范围与复核建议，交由人在工作台自主调参。
6. **前后台解耦与克制呈现（v5 第一性原理规范）**：
   - 统一使用 **「主路径 / 校验路径（路径 A / 路径 B 直出方法名）」**，禁用“红蓝对抗 / 蓝军 / 红军”及旧 `T1~T4`；
   - **后台 `model.yaml`** 保留 `derivation_type`（`direct / proxy / analogy / placeholder`）、`source_tier`（`A / B / BYOD`）与 `range` 供静态防编造校验与黄/红灯归因计算；
   - **面向用户的前端工作台与常规交付刻意做减法**：顶部仅设 **`📊 表视图`** 与 **`🌳 逻辑树`** 双视图（多层级时自动浮现 `TAM | SAM | SOM` 切换）；左侧「🔒 已锁口径」仅展示 6 维硬口径（4 把尺子仅作为后台过程检核护栏，不展示在结果页）；输入端只分两类心智——**客观事实（只读溯源）**与**判断假设（可调参）**；左侧假设卡片**仅展示「假设指标 + 当前值（+ 已调）+ 归属」**，彻底隐藏 `代理推算 / 类比折算 / [待补研] / A级源` 彩色标签与单参数合理范围；点开任意假设时呈现完整三要素（**调参入口 + `±10%` 影响范围 + 假设逻辑与复核建议**）；**不替用户预写「多场景引用话术」**，由用户自主决定引用方式。
   - **真红灯（偏差 `>50%`）硬底线**：严禁对两条本质口径分歧的路径强行取均值；用户显式放行须写入 `red_flag_override: true` 与 `override_reason` 永久留痕。

---

## 二、 按需加载参考文档与执行工具（Progressive Disclosure）

仅在进入对应阶段时按需读取，避免一次塞满上下文：

| 阶段 / 用途 | 参考文件或脚本（相对本 Skill 目录） | 加载时机 |
| :--- | :--- | :--- |
| **S1 市场界定** | [references/scoping_template.md](./references/scoping_template.md) | 每次 `NEW` 模式进入 S1 时读取 |
| **S1 分类与节点配置** | [references/taxonomy_config.yaml](./references/taxonomy_config.yaml) | S1 检查行业预置、通用定标源与 7 大商业模式计算节点时读取 |
| **S2 框架与清单设计** | [references/framework_library.md](./references/framework_library.md) | 进入 S2 设计逻辑树与 Gate 2 确认卡时读取 |
| **S3 数据源路由表** | [references/sources_registry.yaml](./references/sources_registry.yaml) | 进入 S3 时**先只读顶部 `routing_index`**，再按命中的 4~8 个 ID 精读底部明细 |
| **S3 降级与防编造** | [references/fallback_and_anti_hallucination.md](./references/fallback_and_anti_hallucination.md) | S3 遇到缺失数据需子公式展开、设经验假设或核验防编造红线时读取 |
| **S3/S5 数据契约** | [references/model_schema.md](./references/model_schema.md) | 编写或修订 `model.yaml` 时读取 |
| **S4 校验与调参审视** | [references/triangulation_rules.md](./references/triangulation_rules.md) | 进入 S4 核验 4 把尺子、黄/红灯归因与 Gate 3 确认卡时读取 |
| **静态门禁校验** | [scripts/validate_model.py](./scripts/validate_model.py) | 写入/修改 `model.yaml` 后必跑 |
| **确定性计算与发布** | [scripts/calc.py](./scripts/calc.py) | S3/S4 跑 `--mode audit`，S5 定稿跑 `--mode publish` |
| **离线双视图工作台模板** | [assets/dashboard_template.html](./assets/dashboard_template.html) | 由 `calc.py --mode publish` 自动读取并编译为任务目录 `dashboard.html` |

> **跨平台运行 Python 提示**：Windows 环境若无 `python` 命令，使用 `py -3 <script>`；macOS/Linux 使用 `python3 <script>`。全部脚本仅依赖 Python 标准库（内置纯标准库 YAML 解析器，无需安装 PyYAML）。

---

## 三、 端到端六阶段主流程 SOP（轻量三门禁）

### S0：环境预检、模式分流与任务初始化
1. **Python 3 静默预检（已装零打扰，未装先引导，绝不跳过脚本改心算）**：
   - 首次触发本 Skill 时，静默探测本机可用 Python 3（依次尝试 `py -3 -c "import sys; print(sys.version_info[:2])"` → `python3 -c ...` → `python -c ...`，核验版本 `≥ 3.8` 且排除 Windows 微软商店空占位符）。检测到即记录对应命令，**直接进入下一步，不打扰用户**；
   - 若本机均未找到可用 Python 3：**立即暂停，严禁跳过校验/计算脚本改由大模型心算，也严禁未经用户同意私自安装**。简明告知用户本 Skill 仅依赖 Python 3 官方标准库（无需 `pip install` 任何第三方包），并提供二选一引导：
     - **方案 A（推荐 · 授权 AI 代装）**：经用户确认后执行系统官方安装命令（Windows：`winget install -e --id Python.Python.3.12`；macOS：`brew install python3`；装完提示新开会话或刷新 PATH 复检）；
     - **方案 B（手动官方安装）**：前往 `https://www.python.org/downloads/` 下载安装（Windows 务必提醒勾选安装界面底部的 **`Add python.exe to PATH`**），装完回复「装好了」立即复检并继续。
2. **判断运行模式**：
   - **`NEW`（新建测算）**：用户发起全新市场/品类测算，或工作区尚无对应 `model.yaml`。准备项目目录 `./market-sizing/<slug_YYYYMMDD>/`（含 `versions/` 子目录；Gate 1 锁定后再落盘文件；若用户已直接拖入文件或指定了本机资料文件夹，直接记录待 S2/S3 优先解析）。
   - **`REVISE`（人机协作迭代修订 — 核心高频流程）**：用户指向已有任务目录的 `model.yaml`，粘贴 HTML 工作台「复制变更给AI」或单假设 AI 复核内容，或新拖入/指定新的本地资料文件（或文件夹），或要求调整框架/口径：
     - **仅调假设参数 / 系数**：更新 `model.yaml` → 跑 `validate_model.py` + `calc.py --mode audit` → 直入 **S4（Gate 3）** 或按用户确认直接 `--mode publish` 输出新版与 Diff；
     - **新增/替换证据或复核某条假设**：切回 **S3** 靶向核查并入账重算 → **S4（Gate 3）**；
     - **更换路径框架或调整公式结构**：切回 **S2（Gate 2）**；
     - **变更 6 维硬口径**：切回 **S1（Gate 1）**。

### S1：市场界定与口径锁死 —【Gate 1 硬门禁】
> 先读取 [references/scoping_template.md](./references/scoping_template.md) 与 [references/taxonomy_config.yaml](./references/taxonomy_config.yaml)。

1. **提取而非猜测**：从用户原始描述中仅回填已明示的维度，未提及或含糊维度严格标 `[待补充]`。
2. **品类歧义扫描与轻量定标**：按 4 把歧义尺检查品类边界。优先查 `taxonomy_config.yaml` 的 `industry_presets` / `user_overrides`；未命中时允许按 `taxonomy_sources`（4 级权威阶梯）执行 **1~2 次轻量分类定义检索**（**严禁查规模数字**），最多下钻 1 层，每个选项旁注出处与统计代价。
3. **地域与年份-层级校核**：
   - 地域仅支持 **中国大陆全国（Tier 1）** 与 **31 省级行政区（Tier 2，提示透明降级）**；海外/全球与地级市/区县按规则诚实拦截并给出替代出口；前端不反问出口（后端默认需求消费维度守恒）。
   - 计算节点从 `archetype_nodes` 7 大商业模式原型翻译为行业行话（底层保持 `end_user_gross / provider_net / custom_node`）。
   - **单轨时间范式（面向未来空间，历史单路径作基线）**：默认聚焦**未来市场空间测算**（用户指定目标预测年，如 `2030`）；系统自动以最近已完结历史年（如 `2025A`）作为**单路径权威实绩起跑基线**（不做交叉校验），并顺带拉取前 3~4 年同源实绩构建连续驱动总表（缺数年份诚实留 `—`，严禁编造）。历史年标 **「实际总盘 / 细分实际盘（`ACTUAL` / `ACTUAL_SEGMENT`）」**，仅未来预测年展开 `TAM / SAM / SOM` 漏斗。
4. **跨 Agent 交互呈现**：若宿主支持结构化选择题工具（如 `ask_question` / `AskUserQuestion`），将离散选项优先以选项卡片呈现；纯文本环境降级为编号 Markdown 确认卡表格。
5. **硬阻断**：6 维硬口径全部补齐且获得用户明确确认后，方可进入 S2（新行业定标可询问是否沉淀至 `taxonomy_config.yaml` 的 `user_overrides`）。

### S2：计算框架设计与逻辑树确认 —【Gate 2 轻量门禁】
> 先读取 [references/framework_library.md](./references/framework_library.md)。

1. **先查用户本地资料**：检查用户是否已拖入文件、指定了本机资料文件夹（或任务目录下已有 `inputs/` 文件），优先设计可吸纳该一手数据的路径。
2. **构建透明公式树**：
   - **历史基线年（`historical`）**：仅设计 **1 条主路径**（基于权威协会/统计/招股书或用户本地一手实绩），不设冗余校验路径；
   - **未来预测年（`forecast`）**：从 **「供需 × 上下」2×2 主力库**（或从 0 到 1 无先例品类的 **`value_theory`**）选配两条相互独立的路径——**主路径（路径 A）**与**校验路径（路径 B）**；双边平台强制遵守 3 条专项适配规则；
   - 鼓励先把业务上最直觉、最易理解的逻辑树搭出来；对未来必然缺少公开直取数的因子，直接明确为可调假设（或显性展开为可计算子公式），不因“找不全未来标准数”卡住建模；
   - 多层级（如 `TAM + SAM`）优先钉死底座层 TAM，SAM/SOM 叠加显式过滤漏斗系数。
3. **简洁选型取舍**：预测期每条路径输出 ≤2 句（≤80 字）的 **「选型依据」** 与 **「为何暂未用 1 个常见替代法（及切换条件）」**（历史单路径基线仅写简明出处依据即可）。
4. **导出《待寻源指标清单》**：按 7 大 `metric_type` 区分「客观事实底座（需找权威源）」与「未来判断假设（可参考公开趋势或由业务方直接定值）」，高亮 1~2 个高敏感因子提醒用户若有内部研报/表格可直接拖进对话框或告知文件夹位置优先读取。
5. **轻量门禁**：输出 Gate 2 确认卡，用户确认放行后启动 S3；若用户调整公式结构或补充了本地资料则更新后再确认。

### S3：靶向寻源、假设入账与确定性初算（自动流转，精简播报）
> 按需读取 [references/sources_registry.yaml](./references/sources_registry.yaml)（先读顶部 `routing_index`）、[references/fallback_and_anti_hallucination.md](./references/fallback_and_anti_hallucination.md) 与 [references/model_schema.md](./references/model_schema.md)。

1. **第 0 顺位读用户本地资料（BYOD）**：优先解析用户拖入对话框的文件、指定的本机资料文件夹（以及已有 `inputs/` 文件）入账为 `source_tier: BYOD`。
2. **两级靶向寻源（事实找准）**：依据清单的 `metric_type` + `industry` 命中注册表 4~8 个有效源（A 级优先，B 级补位；若本地已装 `akshare` 可做确定性加速）。遇登录墙/付费墙/验证码**立即跳过不绕过**，提示用户可本地上传。
3. **口径核验与防坑**：执行研报 3 页速读法、AI 搜索仅作索引回溯原文、核验每个源的 `caliber_pitfalls`（如乘联分会 ≠ 中汽协、剥离出口与海外营收、禁止跨年硬除）。
4. **未来假设透明入账（假设留活）**：
   - 局部因子缺同年同口径直取数 → 能合理拆成可计算子公式的显性展开为 `proxy` / `analogy`（每个因子独立可调）；
   - 未来判断型因子暂无公开一手基准 → 坦诚给出透明初始值（可选填物理参考区间 `range` 供敏感性/收敛诊断）、写清 `rationale` 与 `research_hint`（后台标 `derivation_type: placeholder`, `needs_research: true`），交由人在工作台自主修改；
   - 整条主路径核心事实底座彻底无解 → 退回 **S2（Gate 2）** 调整框架，严禁硬编事实。
5. **落盘 `model.yaml`（`status: draft`）并执行确定性初算**：
   - 运行静态门禁校验：
     `py -3 <skill_dir>/scripts/validate_model.py --model <task_dir>/model.yaml`
     （若返回非 0，逐项修复全部 Error 直至通过；对所有 Warning——如起跑线核账、节点分层、交叉独立性、A 级源原文链接、历史实绩纯净度与标题层级同步——亦须逐项核查消除，确有充分理由保留的须在汇报中向用户显性说明）。
   - 运行确定性计算并编译 Gate 3 审视用草稿工作台 `<task_dir>/draft_dashboard.html`：
     `py -3 <skill_dir>/scripts/calc.py --model <task_dir>/model.yaml --mode audit`
   - 输出 1~2 句 S3 精简进度播报，直接进入 S4。

### S4：工作台审视、调参与分歧排查 —【Gate 3 轻量门禁】
> 先读取 [references/triangulation_rules.md](./references/triangulation_rules.md)。

1. **交付可交互草稿工作台**：第一时间将 `<task_dir>/draft_dashboard.html` 交给人去浏览 **表视图**、**逻辑树**、点击查看**核心假设的逻辑与影响**并直接拉滑块试算。
2. **4 把尺子仅作后台过程检核**：在 S3/S4 核验产业链环节、时间年份、地域守恒、统计方法与品类边界并写入 `triangulation.four_rulers_audit` 留底（发现硬错即时拦截修正），**不在最终结果工作台与报告中展示**。
3. **仅在预测期呈现双路径偏差（默认经验警示线 `20% / 50%`）**：
   - **🟢 绿灯（`≤20%`）**：分别列出主路径与校验路径独立结论、偏差率与 Top 3 高敏感假设，不刷冗余审计长表；
   - **🟡 黄灯（`20%~50%`） / 🔴 红灯（`>50%`）**：按「查口径 → 查参数（Top-3 差距归因与收敛反演）→ 查框架（4 项理论体检）→ 确认客观分歧」四层漏斗给出清晰诊断；真红灯若需放行必须满足 3 条硬约束（禁取均值 + 明确主次或双口径留痕 + `red_flag_override: true` 永久警示）。
4. **等待用户决定下一步**：① 直接按当前模型定稿进入 S5 / ② 在工作台调参后粘贴变更指令回写迭代 / ③ 针对某条假设做 AI 定向复核或回调 S2 调框架。

### S5：正式交付、版本快照与离线工作台编译
1. 将用户确认结果写入 `model.yaml`（更新 `status: confirmed`、`adoption_decision.confirmed_by_user: true`、递增 `version` 并追加 `changelog`）。
2. 再次执行 `validate_model.py` 确认 0 错误。
3. 运行发布命令（`v1` 不传 `--prev-version`；`v2+` 传入上一版本快照路径以生成 4 维 Diff）：
   ```powershell
   py -3 <skill_dir>/scripts/calc.py --model <task_dir>/model.yaml --mode publish --prev-version <task_dir>/versions/v{N-1}.yaml
   ```
   （若需输出标准只读 JSON 契约，追加 `--export-json <task_dir>/result.json`）。
4. 核验交付物齐备：
   - `<task_dir>/model.yaml`（SSOT）
   - `<task_dir>/versions/v{N}.yaml`（不可变快照）
   - `<task_dir>/report.md`（与工作台风格一致的极简清晰 Markdown 说明底稿）
   - `<task_dir>/dashboard.html`（单文件离线双视图工作台：表视图 + 逻辑树 + 实时滑块试算 + 回写指令闭环）
5. 向用户交付产物 clickable 链接，简要交代历史基线与预测期双路径独立结论，并提示后续随时可在工作台调参、点「复制变更给AI」回传触发 `v{N+1}` 迭代，或一键导出多 Sheet Excel 表格与保存测算数据。

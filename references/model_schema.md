# SSOT 数据契约与安全公式 DSL 规范（Model Schema v1.0）

> `model.yaml` 是整个市场规模测算任务的**唯一事实源（Single Source of Truth, SSOT）**。所有计算结果、说明文档 `report.md`、离线双视图工作台 `dashboard.html` 与只读 JSON 均由此文件确定性派生。
>
> **前后台解耦说明**：本契约同时服务于本地 Python 引擎（`validate_model.py` / `calc.py`）与纯前端 JS 引擎（`dashboard_template.html`），并预留面向 DeepSeek / 豆包等聊天 AI 的**轻量最小 JSON/YAML 字段集**（见第五节）。

---

## 一、 顶层字段总览

| 顶层字段 | 必填 | 说明 |
| :--- | :-: | :--- |
| `schema_version` | 是 | 固定 `"1.0"` |
| `project_id` | 是 | 项目唯一标识 slug（小写字母/数字/连字符，如 `"cn-nev-2025-2030"`） |
| `title` | 建议 | 简洁测算标题，统一格式 `"{品类}市场规模测算（{预测年}年{层级}预测）"`（如 `"中国新能源乘用车市场规模测算（2030年TAM/SAM预测）"`） |
| `version` | 是 | 整数版本号（初版定稿 `1`，每次 `REVISE` 定稿递增 `2, 3, ...`） |
| `status` | 是 | `"draft"`（审视调参中）或 `"confirmed"`（确认定稿） |
| `updated_at` | 建议 | ISO-8601 时间戳（如 `"2026-12-15T20:00:00+08:00"`） |
| `market_scope` | 是 | Gate 1 锁定的 6 维硬口径对象 |
| `evidences` | 是 | 原始事实数据源台账字典（`ev_01: {...}`），严禁录入 C 级受限源 |
| `assumptions` | 是 | 叶节点参数与假设字典（客观事实 + 可调判断假设） |
| `paths` | 是 | 计算路径字典（历史基线年 1 条权威主路径；预测年按 `(target_year, target_tier, measurement)` 自动配对主/校验双路径） |
| `historical_series` | 选填 | 历史前 3~4 年同源实绩趋势背景板（供 `report.md` 与工作台连续表视图展示） |
| `triangulation` | 是 | 预测期偏差阈值、4 把尺子校验结论与确认状态 |
| `formula_revisions` | 选填 | *(可选留痕)* S3 子公式展开记录 |
| `changelog` | 建议 | 版本演进日志数组（`version`, `date`, `summary`） |

---

## 二、 各区块详细字段规格

### 2.1 `market_scope`（6 维硬口径，缺一不可）
```yaml
market_scope:
  product_boundary: "中国新能源乘用车（BEV+PHEV+REEV），不含商用车、普通HEV与老头乐"
  taxonomy_basis: "工信部 GB/T 19596 + 乘联分会狭义乘用车口径"
  geography:
    scope: "中国大陆全国"        # 全国或具体省级行政区名称
    level: "national"            # national | provincial（MVP 拦截海外与地市）
    market_conservation: true    # 默认 true：需求/消费维度（含进口、剔出口）
  time_horizon:
    - year: 2025
      type: "historical"         # historical | current | forecast
    - year: 2030
      type: "forecast"
  measurement_type: "both"       # value | volume | both
  chain_node:
    type: "end_user_gross"       # end_user_gross | provider_net | custom_node
    domain_label: "国内终端零售额 / 上险实销口径（含税成交额，剔除出口）"
  year_tier_plan:
    2025: ["ACTUAL"]             # 历史年推荐 ACTUAL / ACTUAL_SEGMENT
    2030: ["TAM"]                # 未来年推荐 TAM / SAM / SOM
  sam_constraints: ""            # 若含 SAM 建议填写细分约束条件
  som_constraints: ""            # 若含 SOM 建议填写短期约束条件
```

### 2.2 `evidences`（原始事实数据源台账）
```yaml
evidences:
  ev_01:
    metric: "2025年中国狭义乘用车全年国内零售总销量"
    value: 2374.4
    unit: "万辆"
    stat_year: 2025
    chain_stage: "retail"        # factory | wholesale | retail | platform_net | survey_total | macro | policy
    geo_scope: "china_domestic_ex_export"
    source_name: "乘联分会（中国汽车流通协会汽车市场研究分会）"
    source_ref: "乘联分会《2025年12月全国乘用车市场分析》（cada.cn）"
    source_url: ""               # 可选：仅填已核验的真实可访问 URL 或 inputs/ 本地文件路径，严禁虚构
    source_tier: "A"             # 仅允许：A | B | BYOD（C 级严禁入账，校验器直接拦截）
    retrieved_at: "2026-12-15"   # 可选
```

### 2.3 `assumptions`（叶节点：客观事实底座 + 可调判断假设）
```yaml
assumptions:
  # 客观事实底座（前端只读展示并直连溯源）
  cn_pv_retail_vol_2025:
    label: "2025年国内狭义乘用车零售总销量"
    unit: "万辆"
    value: 2374.4
    range: null                  # 历史单一权威实绩置 null（前端识别为只读客观事实）
    rationale: "取乘联分会2025年全年国内零售统计真值（剔除出口）"
    evidence_ids: ["ev_01"]      # direct 必填至少 1 条有效 evidence_id
    derivation_type: "direct"    # direct | proxy | analogy | placeholder
    needs_research: false        # 可选，缺省由引擎按 derivation_type == "placeholder" 自动推断

  # 未来判断假设（前端纳入左侧「关键假设」，支持滑块调参）
  nev_asp_cagr_2025_2030:
    label: "2025–2030年新能源乘用车终端均价年化变动率"
    unit: "比例"
    value: 0.005
    range: [-0.015, 0.025]       # 可选参考范围（供滑块边界与黄/红灯收敛诊断使用；前端不单列为“合理范围”）
    slider_bounds: [-0.03, 0.04, 0.002] # 可选 [min, max, step]；缺省时前端自动由 value/range 推导
    rationale: "假设2025–2030年价格战放缓叠加中高端车型占比提升，终端均价维持年化约 +0.5% 微升。"
    evidence_ids: []             # 可引用参考事实证据；无公开一手基准时可为空 []
    derivation_type: "placeholder"
    needs_research: true
    research_hint: "可结合最新头部车企车型结构规划与终端折扣走势校准"
    baseline_ref: ""             # 可选（预测年结构率/渗透率类参数使用）：指向历史基线年对应参数/节点 ID，用于逐年平滑演进
    baseline_value: null         # 可选：若历史基线年无独立参数 ID，可直接填历史起始值
    cross_year_exempt_reason: "" # 可选：当结构性系数合理跨年复用时说明理由，避免误触尺子2拦截
```

### 2.4 `paths`（计算公式树与 DAG 节点）
> **v5 精简规范**：历史基线年（`historical`）仅需 1 条权威主路径（`why_not_alternative` 可省略）；未来预测年（`forecast`）配置相互独立的 `path_a`（主路径）与 `path_b`（校验路径）。节点 `label` 保持业务大白话简洁，不要硬拼接 `（路径A）`、`（代理推算）`、`（国际类比折算）` 等技术尾缀。

```yaml
paths:
  path_a_2025_actual_val:
    name: "路径 A：需求侧 · 自上而下（权威零售实绩基线）"
    role: "path_a"               # path_a | path_b（缺省按组内顺序或键名前缀推断）
    method_type: "demand_top_down" # 仅允许：demand_top_down | demand_bottom_up | supply_top_down | supply_bottom_up | value_theory
    selection_rationale: "2025为已完结历史年，直接采信乘联分会全年国内零售实绩作基线，不做双路径交叉校验。"
    target_year: 2025
    target_tier: "ACTUAL"        # 历史年：ACTUAL | ACTUAL_SEGMENT；未来年：TAM | SAM | SOM
    measurement: "value"         # value | volume（可选，缺省随 market_scope.measurement_type）
    nodes:
      - id: "pa_2025_nev_retail_vol"
        label: "2025年国内新能源乘用车零售销量"
        expr: "cn_pv_retail_vol_2025 * nev_retail_penetration_2025"
        unit: "万辆"
        formula_mode: "direct"   # 可选，默认 direct（direct | proxy | analogy）
      - id: "pa_2025_tam_val"
        label: "2025年中国新能源乘用车终端零售额"
        expr: "pa_2025_nev_retail_vol * nev_retail_asp_2025"
        unit: "亿元"
        is_output: true          # 可选；未指定时默认最后一条 node 为本路径最终输出
```
- **层级漏斗挂载**：同一年份、同一侧的 `SAM` / `SOM` 路径可直接引用其上游 `TAM` 输出节点 ID；同一年份、同层级、同一侧的金额路径也可直接引用对应物理量输出节点（`volume → value`）；但**同一 `(target_year, target_tier, measurement)` 或竞争侧的 `path_a` 与 `path_b` 严禁互相引用对方节点**（`validate_model.py` 自动拦截）。
- **节点分层 3 条通用原则（行业无关，不写死固定层数）**：
  1. **有独立业务名字与单位的中间结果，单独建一个 `node`**：如分品类/分区域小计、物理总量、单价/ARPU、期初/期末保有量等，不要把加减汇总与乘除明细硬塞进一条大长公式，否则工作台表视图与逻辑树会摊平失层；
  2. **`cagr_project(基数, 增速, 年数)` 必须独占一个 `node`**：严禁将其嵌套在 `+ - * /` 复合算式中，确保引擎逐年精确展开中间预测年；
  3. **分项起步外推须对平起跑线**：凡按子品类/子地区从历史基线年起步各自外推的预测路径，其增长 0 年时的各分项起步值加总应与历史基线年实际总盘对平（`validate_model.py` 自动触发起跑线核账告警）。

### 2.5 `historical_series`（选填：历史前 3~4 年同源实绩趋势底座）
> 本结构完全自包含于 `model.yaml` / `model.json`，前后端纯 JS 引擎均可直接读取并渲染连续多年驱动表视图。
```yaml
historical_series:
  years: [2021, 2022, 2023, 2024]
  source_note: "乘联分会 2021–2024 国内狭义乘用车零售与新能源渗透率实绩；2021–2022 无公开单独新能源均价留空"
  evidence_ids: ["ev_10"]
  metrics:
    pa_2025_tam_val: { 2023: 14234.2, 2024: 19620.0 }
    pa_2025_nev_retail_vol: { 2021: 298.9, 2022: 567.4, 2023: 773.6, 2024: 1090.0 }
    cn_pv_retail_vol_2025: { 2021: 2014.6, 2022: 2054.3, 2023: 2169.9, 2024: 2289.4 }
    nev_retail_penetration_2025: { 2021: 0.148, 2022: 0.276, 2023: 0.357, 2024: 0.480 }
    nev_retail_asp_2025: { 2023: 18.4, 2024: 18.0 }
```

### 2.6 `triangulation`（口径对齐校验与确认状态）
```yaml
triangulation:
  divergence_thresholds: [0.20, 0.50]   # 可选，默认 [0.20, 0.50]（经验警示线）
  four_rulers_audit:
    chain_stage: "均对齐终端零售含税价，无出厂/零售混用"
    time_alignment: "历史实绩锚定 2025A，预测期统一显式外推至 2030E，无跨年硬除"
    geo_entity: "均限定中国大陆国内消费口径，剔除出口"
    method_boundary: "均限定狭义乘用车 BEV+PHEV+REEV，剔除商用车与老头乐"
  adoption_decision:
    confirmed_by_user: true             # publish 定稿前须为 true；draft 态可选
    adoption_mode: "interval"           # 可选（默认 interval）；真红灯放行时须显式选 single_anchor 或 dual_caliber
    red_flag_override: false            # 真红灯（>50%）放行时必须为 true
    override_reason: ""                 # red_flag_override=true 时必填非空理由
    user_note: ""                       # 可选备注
```

---

## 三、 安全声明式公式 DSL 规范（Python AST + JS 双端 100% 一致）

- **允许字面量**：整数、浮点数、科学计数法（如 `1e-4`）。
- **允许标识符**：`[A-Za-z_][A-Za-z0-9_]*`，指向 `assumptions` 键或上游 `nodes` ID。
- **允许运算符**：`+`、`-`、`*`、`/`、一元 `+`/`-`、`()`（**禁止 `**` 幂运算符号，统一使用 `pow(a, b)`**）。
- **允许内置纯函数（严格白名单）**：
  - `pow(a, b)`：幂次 $a^b$；
  - `cagr_project(base, rate, years)`：复合增长外推 $\text{base} \times (1 + \text{rate})^{\text{years}}$；
  - `sum(a, b, ...)`：多参数求和；
  - `min(a, b, ...)`：多参数取最小；
  - `max(a, b, ...)`：多参数取最大。
- **单位换算透明原则**：单位换算系数（如万元转亿元 `1e-4`）必须显式写在公式中或定义成常量系数，严禁隐式暗箱换算。

---

## 四、 只读计算契约（`calc.py --export-json`）

运行 `py -3 scripts/calc.py --model model.yaml --export-json result.json` 生成标准化只读 JSON，供外部可视化、脚本扩展或自动化回归检验零改动复用内核，顶层字段包括：
`schema_version`, `meta`, `market_scope`, `evidences`, `assumptions`, `paths`, `comparisons`, `driver_matrix`, `four_rulers_audit`, `adoption_decision`, `version_diff`。

---

## 五、 附：轻量最小字段集（面向聊天 AI 协议预留）

为方便 DeepSeek / 豆包等对话 AI 稳定输出可被浏览器独立工作台直接渲染的模型 JSON/YAML，以下列出引擎运行所需的**最小核心骨架**（其余字段均可安全省略并由引擎自动补齐默认值）：

| 区块 | 最小核心必填字段 | 可省略的增强字段（引擎自动容错/推导） |
| :--- | :--- | :--- |
| **顶层** | `schema_version`, `project_id`, `title`, `version`, `status`, `market_scope`, `evidences`, `assumptions`, `paths`, `triangulation` | `updated_at`, `formula_revisions`, `historical_series`, `changelog` |
| **`evidences.*`** | `metric`, `value`, `unit`, `stat_year`, `chain_stage`, `geo_scope`, `source_name`, `source_ref`, `source_tier` | `source_url`, `retrieved_at` |
| **`assumptions.*`** | `label`, `unit`, `value`, `rationale`, `derivation_type`, `evidence_ids` | `range`, `slider_bounds`, `needs_research`, `metric_type`, `research_hint`, `baseline_ref`, `baseline_value` |
| **`paths.*`** | `name`, `method_type`, `target_year`, `target_tier`, `nodes` (`id`, `label`, `expr`, `unit`)；预测路径建议写 `selection_rationale` | `role`, `measurement`, `why_not_alternative`（历史年可省）, `nodes[].formula_mode`, `nodes[].is_output`, `nodes[].baseline_ref` |
| **`triangulation`** | `four_rulers_audit`（4 项简明核验句） | `divergence_formula`, `divergence_thresholds`, `adoption_decision`（草稿态可省；定稿仅需 `confirmed_by_user: true`） |

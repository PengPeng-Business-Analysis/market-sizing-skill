# 市场规模测算 Skill（Market Sizing Co-pilot）

面向产品经理、战略/商业分析、市场分析与创业者的**流程化、可视化、确定性**市场规模测算桌面智能体技能包（标准 `SKILL.md` 规范，**纯 Python 标准库零第三方依赖**）。

> **核心理念**：辅助人做测算，而非替代人做测算——将市场规模测算的**过程、逻辑树、客观事实、核心假设与校验规则**完全透明化、可视化，所有计算 100% 由确定性引擎执行（零 LLM 心算），把商业判断与调参决策权交给人。

---

## 核心特性

- **先锁口径再建模（Gate 1）**：强制先对齐 6 维硬口径（品类边界、地域、时间年份、量/额、计算节点、TAM/SAM/SOM 层级），内置 7 大商业模式计算节点映射与高频行业口径避坑卡。
- **双视角正交逻辑树（Gate 2）**：历史基线年采用单条权威实绩路径（自动拉取前 3~4 年同源实绩趋势）；未来预测年构建视角独立的主路径（A）+ 校验路径（B）交叉印证。
- **69 条国内公开有效源 + 本地投喂优先（BYOD）**：优先直读用户放入 `inputs/` 目录的券商 PDF、年报、招股书或内部表格；公开寻源严守防编造与不绕过付费墙红线。
- **零心算确定性引擎 & 离线双视图工作台**：自动运行 `validate_model.py`（硬规则自检）与 `calc.py`（确定性算账），产出结构化 `report.md`、不可变版本快照 `versions/vN.yaml` 与离线交互看板 `dashboard.html`：
  - 顶部极简双视图：**`📊 表视图`**（多年驱动总表、独立双路径结论卡）与 **`🌳 逻辑树`**（可折叠选型依据、节点公式溯源）
  - 支持 **`TAM潜在市场` | `SAM可服务市场` | `SOM可获得市场`** 多层级漏斗联动
  - 左侧 **关键假设实时拖滑块调参** + 一键复制变更指令触发 `REVISE` 模式自动产出 **`vN→vN+1` 四维 Diff**

---

## 安装与热更新指南（一套包通吃主流桌面智能体）

> **环境要求**：电脑具备任意 Python 3 即可，**无需 `pip install` 任何第三方依赖**。

### 1. 腾讯 WorkBuddy（推荐 · 一句话安装与更新）
- **首次安装**（在 WorkBuddy 对话框直接发送）：
  ```text
  请帮我从 https://github.com/PengPeng-Business-Analysis/market-sizing-skill 下载并安装为 WorkBuddy 全局技能（market-sizing）。
  ```
- **后续更新**（发新版后在 WorkBuddy 直接发送）：
  ```text
  请帮我把 market-sizing 技能更新到 https://github.com/PengPeng-Business-Analysis/market-sizing-skill 最新版本。
  ```
- **手动 ZIP 导入**：从本仓库 Releases 下载 `market-sizing.zip` → WorkBuddy 左侧 **「专家 · 技能 · 连接器」** → **「上传本地技能包」** → 启用即可。

### 2. DeepSeek Harness / TRAE Work / 千问办公 / Claude Code / Cursor
- 同样支持在对话框发送上述 GitHub 链接让智能体自动安装；
- 或手动下载本仓库内除 `README.md` 外的全部文件，放置到：
  - 全局目录：`~/.agents/skills/market-sizing/`（Windows：`C:\Users\<用户名>\.agents\skills\market-sizing\`）
  - 或单工作区目录：`<工作区根目录>/.agents/skills/market-sizing/`

### 3. Google Antigravity
- 放置到 `~/.gemini/config/skills/market-sizing/`（Windows：`C:\Users\<用户名>\.gemini\config\skills\market-sizing\`）。

---

## 快速使用（3 句话开跑）

1. **发起全新测算**：
   > `使用 market-sizing 技能，帮我测算 2030 年中国新能源乘用车市场规模（含 TAM 与 15-30 万新能源 SUV 的 SAM）`
2. **投喂本地一手资料（可选）**：
   将年报/招股书/券商研报 PDF 或内部调研表格放入项目目录下的 `inputs/` 文件夹，AI 会以最高优先级直读并标为「本地投喂」。
3. **调参 & 迭代修订（REVISE）**：
   在浏览器双击打开生成的 `dashboard.html`，拖动左侧假设滑块试算或审视逻辑树；点击右上角 **「📋 复制变更指令」** 或任意节点的 **「💬 复制 AI 复核/调整指令」** 发回对话，即可自动生成新版快照、`vN→vN+1 Diff` 并刷新看板。

---

## 仓库目录结构（11 个核心纯净文件 + README）

```text
market-sizing-skill/
├── README.md                                  # 项目说明与各桌面智能体一键安装指引
├── SKILL.md                                   # 核心技能规范与六阶段 SOP（轻量三门禁）
├── assets/
│   └── dashboard_template.html                # 离线双视图交互工作台模板（SSOT）
├── scripts/
│   ├── validate_model.py                      # 静态安全与防编造硬门禁校验（零第三方依赖）
│   └── calc.py                                # 确定性算账、四维 Diff、report.md 与看板编译引擎
└── references/
    ├── scoping_template.md                    # S1 市场界定与 6 维锁口径确认卡模板
    ├── taxonomy_config.yaml                   # 4 级权威定标源、7 大商业模式节点与行业预置卡
    ├── framework_library.md                   # S2 供需×上下逻辑树库与选型护栏
    ├── sources_registry.yaml                  # 69 条国内公开 A/B 级有效数据源两级路由注册表
    ├── fallback_and_anti_hallucination.md     # S3 缺失降级、经验假设与防编造红线
    ├── model_schema.md                        # model.yaml 完整数据契约与安全公式白名单
    └── triangulation_rules.md                 # S4 交叉校验、4 把尺子过程核验与收敛反演规则
```

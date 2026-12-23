<div align="center">

<img src="docs/assets/didwhat.svg" alt="DidWhat" width="72" />

# DidWhat

**把 AI 编程会话，变成按项目组织的工作记录。**

**原生 CLI · 原生 MCP** — 同一内核，四个入口：CLI、MCP、REST、Web。

汇集不同工具中的会话，回看做过的工作，核对原始证据，<br />
再生成清晰的日、周、月、季、年报告。

[原生 CLI](#cli) · [原生 MCP](#mcp) · [v7 亮点](#v7-亮点) · [内功心法](#两句内功心法) · [快速开始](#快速开始) · [文档](#文档)

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![CLI](https://img.shields.io/badge/CLI-native-111827)](#cli)
[![MCP](https://img.shields.io/badge/MCP-native-111827)](#mcp)
[![Local-first](https://img.shields.io/badge/Local--first-SQLite-0F766E)](#工作原理)
[![License](https://img.shields.io/badge/License-MITNC--1.0-111827)](LICENSE)

[English](README.md) · 简体中文

</div>

## 两句内功心法

> **让干过的人知道你干了很多**
>
> 写清具体模块、覆盖范围，以及“定位 → 修复 → 验证”的工程闭环。

> **让没干过的人知道你干的有多难**
>
> 讲清背景约束、排查难点，以及解决问题后的价值。

按项目组织，再把零散会话归并成几项核心工作，按重要性和交付价值排序。这两条原则内置于报告撰写流程。

![DidWhat 周报工作台：按项目成稿、查看证据、修改与复制](docs/assets/workbench.png)

<p align="center"><em>按项目查看、编辑和追溯报告。图中为演示数据。</em></p>

## 为什么需要 DidWhat？

同一个项目，你可能在 Codex 写代码，在 DSH 排查问题，在 Claude Code 做评审。工作是一条线，会话却散在不同工具里。

DidWhat 把它们整理成一份工作记录：选一天或一段日期，按项目查看做过的事，再用对应会话生成日报或周报。没有经过 AI 的评审、沟通和线下验证，也可以补充进去。

两条主线各司其职：**自我了解与复盘**，看清项目实际推进了什么；**对外汇报**，把工作范围、成果和难点表达清楚。

## 功能

- **CLI 和 MCP 原生内置。** 终端与 AI 助手直接调用共享引擎，完成同步、查询、取证和报告生成；使用同一份项目数据与业务规则。
- **跨工具，一份记录。** 自动发现本机会话、增量同步，归并有明确关联的跨源会话。
- **来源看得见，也由你控制。** 声明式注册表适配 9 个会话来源，检测到其余 15 种工具时以 `detected_unadapted` 明示；已适配来源可在 Web、CLI、REST 或 MCP 中随时启停。
- **按项目，而不是按聊天标签。** 识别仓库和 Git Worktree，用稳定项目 ID 归口；自定义规则适配自己的汇报口径。
- **日、周、月、季、年报告。** 按实际活跃日期提炼事实，再按项目归并、排序、成稿；首次年报不要求先做全套日周报。
- **报告格式清晰，分组灵活。** 报告使用编号任务列表（`1. 2. 3. 4.`），每条只写一件独立任务，不用分号拼接；分组默认按项目，也可切换为 `日期 → 项目 → 1. 2. 3. 4.` 的三级视图。
- **模型用量一眼可见。** 按工具、模型和项目查看 Token、缓存效率与趋势；DidWhat 自身的模型测试、报告调用和重试单独统计。
- **更快，也能只补缺口。** 事实、摘要和项目稿持久复用；相同规格再次生成无需模型，改口吻不重新提取，新增一天只更新相关依赖。
- **失败不白等。** 已写好的项目立即可看、复制、导出。暂停、取消或重启后明确继续，只补缺失或已失效步骤；部分结果不会被标成完整成功。
- **每个结论都有出处。** 从报告事项直接查看原始会话或已确认日快照。
- **草稿由你定稿。** 编辑 Markdown、调整项目顺序、补充离线工作，或只重写一个项目；复制纯文本或 Markdown。
- **当天核对，一周复用。** 确认日快照后，周报复用已核对工作，同时保留已完成、进行中、阻塞和计划状态。
- **Web 与 REST 随时接入。** 在浏览器中核对、编辑和定稿，通过 REST 接入自己的自动化流程。
- **增量同步，按需压缩。** 只重解析发生变化的会话，来源消息只存一份，原始工具输出不进入 FTS；需要时显式做存储诊断或压缩。
- **按需生成 Markdown 归档。** 把会话与已保存报告导出为确定性的本地 Markdown 目录，清单与索引随导出增量同步。
- **可选每日预生成。** 服务运行时，按设定时间同步并准备日报草稿。

### 支持的工具

**9 个已适配会话来源：** Codex（默认目录、`CODEX_HOME`、Cockpit 管理的多实例及配置的额外实例）、Claude Code、OpenCode、zCode、DSH、Pi、Antigravity CLI（`agy`）、Antigravity App（`agy:app`）和 Orca。

**15 个已检测但暂未适配的工具：** Kimi、Cursor、Windsurf、Cline、Roo Code、Gemini CLI、Aider、Zed、Kiro、CodeBuddy、Qoder、Trae、WorkBuddy、Grok CLI 和 GitHub Copilot CLI。只要磁盘上存在，就会以 `detected_unadapted` 和检测原因显示，不会被悄悄漏掉。

所有已适配来源默认启用，可随时禁用。各工具的数据路径和格式见[参考文档](docs/REFERENCE.md#sources)。

## v7 亮点

v7 聚焦四件事：来源控制、增量同步、存储占用和可携带的 Markdown 归档。下文基准均为本地合成数据测量，不调用模型。

### 自动发现与完整控制

- 声明式 harness 注册表参考 `cc-switch`、`cockpit-tools` 和 `vercel-labs/skills`，把来源布局、探测方式、默认值与不支持原因都变成数据描述。
- 上述 9 个已适配会话来源跨平台自动发现并默认启用；Codex 多实例覆盖 `CODEX_HOME`、Cockpit 管理实例和配置的额外目录。
- 15 个暂未适配工具只读探测，存在时以 `detected_unadapted` 和 `detected_reason` 显示；未适配来源不会让同步失败，也不会被静默丢弃。
- 无需手工改配置即可启停任一已适配来源：
  - **Web UI：** 来源与规则。
  - **CLI：** `didwhat sources enable <key>` / `didwhat sources disable <key>`。
  - **REST：** `PATCH /api/sources/{key}`，请求体 `{"enabled": true}` 或 `{"enabled": false}`。
  - **MCP：** `set_source_enabled`，传入 `source_key` 与 `enabled`。
- 开关状态持久化到 `config.toml` 的 `[sources] disabled`。未知 key 和未适配来源会被拒绝。

### O(Δ) 增量同步与全量等价

- **按会话的 Drizzle 聚合指纹。** OpenCode 与 zCode 共用只读适配器，用按会话分组的 message、part 和 tool_usage 聚合结果生成逐会话 revision（不做逐会话 N+1 查询），只解码发生变化的会话。软删除（`time_deleted`）和硬删除的游标对账都能得到与新全量同步一致的索引状态。
- **单遍 JSONL 解析。** 发生变化的 JSONL 会话记录每条只解析一次为对象；安装 `orjson` 时会走可选加速路径，不做二次解析。未变化文件按文件 revision 跳过，读取期间文件变化会明确报错。
- **安全的只追加 delta 原语。** delta 读取器校验 `dev/ino/size/prefix SHA-256` 与换行边界，只流式读取新增尾部；身份、截断、边界或前缀任何一项不匹配，就回退为整文件重读。
- **过期快照自动清理。** SQLite 工具数据库先复制到私有临时快照再读取，绝不原地打开；超过一小时的 `didwhat-source-*` 过期快照在同步开始时自动清理，也可由 `didwhat compact` 清理。
- **合成基准：** 300 个会话的 OpenCode 数据库追加一条消息时，跳过 299 个会话，墙钟耗时约快 6.3 倍，数据库写入 **26 ms vs 4,626 ms**。

### 更省空间的存储与磁盘清理（Schema v7）

- **消息只存一份。** `session_messages` 现在是 `source_messages` 上的兼容 VIEW，重复的消息表被移除，原有查询继续可用。
- **精简且稳定的 FTS5。** `sessions_fts_map` 为每个会话 UID 分配稳定的 FTS 文档 ID。搜索索引只收录有长度上限的可读文本（user、assistant、event 消息与 friction highlights，每个会话最多 200,000 字符），排除原始的多 MB 工具 stdout 输出和 system 消息。
- **合成存储基准：** 50 个会话 × 5 条工具输出 × 每条 4 MiB，数据库体积缩小 **3.19 倍**，FTS 数据从 **184.6 MB 降到 5.9 KB**。
- **只读诊断。** `didwhat doctor` 报告数据库与 WAL 体积、空闲页、表行数、最大消息、迁移备份、过期快照、归档体积与建议。对已是最新 schema 的索引，它只读运行，不迁移、不 checkpoint、不修改用户内容；通过 `didwhat` CLI 打开旧 schema 索引时会先自动迁移，并生成 `.pre-v7.bak` 备份。
- **显式压缩。** `didwhat compact` 默认清理过期来源快照，执行 FTS `optimize`，checkpoint/截断 WAL，并可选执行 SQLite `VACUUM`；`--no-clean-temp` 或 `--no-vacuum` 可分别跳过。

### 统一的 Markdown 会话归档

**汇总好的文档都在哪？** 默认在 `<data_dir>/archive/`，也可通过 `config.toml` 的 `[archive] dir` 或 `--out` 指定：

```text
<data_dir>/archive/
├── INDEX.md
├── manifest.json
├── sessions/<project>/<date>_<uid>.md
└── reports/*.md
```

- `didwhat export` 写入归档；`didwhat archive` 查看当前状态、来源、数量和体积。Web UI 与 MCP（`export_archive` / `get_archive_info`）提供同一套流程。
- `INDEX.md` 按项目和日期链接每个会话与已保存报告；`manifest.json` 记录格式版本、选择签名、来源纳入/排除、内容哈希和稳定导出键。
- 会话文档带 frontmatter（UID、项目、来源、日期、模型、工作目录、原始引用和 `restore_cmd`），超长工具输出默认折叠到 2,000 字符，并附截断说明与 `didwhat show <uid>` 指针。
- 导出严格增量且原子：未变化文件按内容哈希校验后跳过，移动或删除的文件会对账清理，无变化时不写任何文件。连续增量变更后的导出 Markdown 与全新 `--full` 导出逐字节一致。

## 快速开始

### 原生 CLI / MCP：Python 即可

准备 **Python 3.11+**，在仓库根目录执行：

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
didwhat sources
didwhat sync
didwhat projects --date today --json
```

<details>
<summary><strong>Windows / PowerShell</strong></summary>

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\didwhat.exe sources
.\.venv\Scripts\didwhat.exe sync
.\.venv\Scripts\didwhat.exe projects --date today --json
```

</details>

CLI 可独立运行；MCP 用 `didwhat mcp` 直接连接核心服务。两者都不依赖浏览器、前端构建或 Web 服务。

### 打开 Web 工作台

需要图形界面时，再准备 **Node.js / npm** 并构建前端：

```bash
cd web
npm ci
npm run build
cd ..
didwhat serve --no-sync
```

<details>
<summary><strong>Windows / PowerShell</strong></summary>

```powershell
cd web
npm ci
npm run build
cd ..
.\.venv\Scripts\didwhat.exe serve --no-sync
```

</details>

打开 **[http://127.0.0.1:3890](http://127.0.0.1:3890)**：

1. 进 **设置与映射**，连接报告模型。
2. 选日期，核对纳入的会话，再进 **汇报工作台**。
3. 选项目、补充离线工作，生成草稿。

上面的 `didwhat sync` 已导入会话；后续点右上角 **增量同步**，更新工作记录，或运行 `didwhat export` 生成 Markdown 归档。

更完整的启动、同步、成稿与关闭步骤见[操作手册](docs/USER_GUIDE.zh-CN.md)。

## 从一天的工作，到一周的报告

### 连接模型

在 **设置与映射 → 模型与自动预生成** 中，选择 **OpenAI 兼容 Chat Completions** 或 **Anthropic Messages**，填写 API Base URL、提取模型和撰写模型；两个阶段可以共用一个模型。

凭据可使用环境变量引用，也可直接使用 DSH 现有的本地凭据存储。开启证据发送，保存并测试连接。本地索引留在本机，生成时将选中报告素材发送给配置的供应商。

纯 CLI 使用 `didwhat report-config --file provider.json` 保存模型设置，再用 `didwhat report-config --test` 测试连接。配置示例见[参考文档](docs/REFERENCE.md#configuration)。

模型请求沿用启动环境的代理和证书设置，CLI、MCP 和 Web 都兼容 `NO_PROXY` 中的 `::1` 与 `[::1]`。

### 看模型用量

打开 **模型用量**，按日期、工具、模型和项目查看 Token、缓存读取与排行；**DidWhat 调用** 单独展示模型测试、报告生成、局部重写和重试。首次可点 **补齐历史用量** 读取已有日志，之后沿用增量同步。

原生 CLI：`didwhat usage --preset week --timezone Asia/Shanghai --json`。原生 MCP：`get_model_usage`。按日用量与缺日期的累计分开保留，统计不调用模型。

### 生成、核对、确认

选 **今天、昨天或自定义日期**，在汇报工作台勾选项目，补充评审、沟通、手动验证等离线工作。

生成后展开参考证据，核对结论，再编辑措辞。需要调整某个项目时，点 **重写这个项目**；发微信或邮件用 **复制纯文本**，写文档用 **复制 Markdown**。默认输出简洁中文，可选标准均衡、技术负责人或管理层汇报口吻。

报告使用编号任务列表（`1. 2. 3. 4.`），每条只写一件独立任务，不用分号拼接；分组默认按项目，也可切换为 `日期 → 项目 → 1. 2. 3. 4.` 的三级视图。

缺日期或来源同步缺口显示在工作台，有日期的有效工作继续成稿。遗漏的工作可补项目备注；素材变化后，历史草稿仍可阅读、编辑和导出。

日报核对完成后，点 **确认并保存日快照**。随后选择一周或日期范围生成周报，系统复用新鲜的已确认快照，并读取其余日期的会话证据。确认过的人工改稿也会按核对后的文字沿用。

报告示例：

```markdown
# 工作日报 · 2026-12-10

## 一、DidWhat

1. 完成跨工具会话归并与日报/周报生成，工作事项可追溯到原始会话。
2. 修复日快照状态与完整分页，周报复用已确认记录并保留未完成事项。

## 二、Atlas API

1. 完成接口联调与回归验证，统一错误码和分页响应。
2. 【进行中】补充异常场景的边界测试，安排下一轮复验。
```

### 每天自动准备草稿

在设置中启用 **每日预生成**，选择时间、时区和口吻。`didwhat serve` 运行时，每天增量同步并准备一份日报草稿，再由你核对、确认。

### 长周期报告与失败恢复

选 **本月 / 上月 / 本季 / 上季 / 今年 / 去年**，或保留自定义起止日期并显式选择月、季、年报。当前自然周期截止报告时区的今天；上一周期取完整周期。只复用符合本次项目、来源、会话和日期范围的事实与摘要，保留跨期阻塞、回滚及已确认人工改稿。

预算耗尽时，先复制或导出 **部分成果**，核对缺失项目；在设置中明确调整预算，再点 **继续缺失项目**，查看历史消耗、本次上限和发送去向后确认。读稿失败用 **重新读取草稿**，不重新生成。**准备本期素材** 只提取事实和建立结构化摘要，不发布报告、不确认快照。设置中的同步后、空闲、周期摘要及历史补齐发送开关各自默认关闭；启用前须限定项目、来源、日期、时段及每日预算。详细流程见[操作手册](docs/USER_GUIDE.zh-CN.md#4-生成周报复用日快照再补剩余素材)。

## 报告引擎 V2

报告引擎 V2 是默认生成引擎（`engine_v2 = true`）。它只规划实际活跃的项目日，固定所选范围、来源版本和快照版本，提取带范围的 facts 与结构化摘要，并在选择与供应商不变时直接复用。改口吻或撰写模型可复用提取结果；新增一天只让相关摘要与项目稿失效。

已完成的项目结果独立持久化，明确继续时只补缺失或失效步骤。发布前重新核验输入版本、租约归属和快照清单；失败或部分结果不会被发布成完整报告。引用、人工改稿和显式快照确认沿用原契约。

迁移、备份与回退步骤见[已有索引](docs/REFERENCE.md#existing-indexes)。恢复时先停止所有使用该索引的 DidWhat 工作进程，保留升级后的数据库及其 WAL/SHM 文件，再用 SQLite backup API 把升级前备份恢复到新路径，并让旧版本代码指向该库。

## CLI

**原生 CLI，适合终端和自动化。** `didwhat` 直接调用核心引擎，提供来源发现与控制、日期与项目筛选、增量同步、证据查询、报告生成、单项目重写、任务与快照、归档导出和存储维护；`--json` 输出机器可读结果。

激活环境后使用 `didwhat`；Windows 源码安装也可直接使用 `.\.venv\Scripts\didwhat.exe`。

```bash
# 查看、启用或禁用发现的来源
didwhat sources
didwhat sources enable claude
didwhat sources disable opencode

# 发现并同步本机 AI 工具
didwhat sync

# 按项目查看今天的工作
didwhat projects --date today

# 查看本周模型用量
didwhat usage --preset week --timezone Asia/Shanghai --json

# 搜索近期会话
didwhat list --preset 7d --search "migration" --json

# 生成日报
didwhat report --date today --timezone Asia/Shanghai

# 生成上周周报
didwhat report --preset last_week --type weekly --timezone Asia/Shanghai

# 预检本月，再生成月报
didwhat report --preset month --preflight --timezone Asia/Shanghai --json
didwhat report --preset month --type monthly --timezone Asia/Shanghai

# 查看失败任务的部分成果，核对成本后只补缺失
didwhat report-job JOB_ID --partial
didwhat report-job JOB_ID --resume-preview --json
didwhat report-job JOB_ID --retry

# 归档与存储用法
didwhat export [--full] [--out DIR] [--source S] [--all-sessions]
didwhat archive [--out DIR]
didwhat doctor [--out DIR]
didwhat compact [--no-clean-temp] [--no-vacuum]
```

用 `--json` 接脚本，`--project-id` 选项目，`--exclude-project-id` 排除项目，`--note` 补离线工作，`--style balanced`（默认）、`--style tech` 或 `--style exec` 调整表达重点。`--source` 在 `sync` 和 `export` 上可重复传入。更多命令见 [CLI 参考](docs/REFERENCE.md#cli)。

## MCP

**原生 MCP，面向 AI 助手。** 内置 MCP 服务器通过 stdio 直接调用核心服务，以带 schema 的工具提供来源控制、查询、取证、模型用量、生成、编辑、重写、快照、归档导出与存储维护。CLI、MCP、REST、Web 使用同一套项目身份、报告任务、引用数据、来源开关和存储状态。

服务器启动命令是 `didwhat mcp`。使用 JSON MCP 配置的客户端可按下例添加：

```json
{
  "mcpServers": {
    "didwhat": {
      "command": "didwhat",
      "args": ["mcp"]
    }
  }
}
```

`command` 使用完整路径：macOS/Linux 用 `command -v didwhat`，Windows 用 PowerShell `(Resolve-Path .\.venv\Scripts\didwhat.exe).Path` 查找。

然后直接对助手说：

> “按项目查看昨天的工作，再生成一份带原文引用的日报。”
>
> “复用已确认的日快照，生成本周周报。”

工具覆盖会话查询、日期取证、报告生成与编辑、单项目重写、草稿与任务的分页历史、快照确认，以及模型用量（`get_model_usage`）。

v7 新增工具：`set_source_enabled`（持久化来源开关）、`get_archive_info` 与 `export_archive`（查看或更新 Markdown 归档）、`storage_doctor`（只读存储诊断），以及 `compact_storage`（清理过期快照、优化 FTS、checkpoint WAL，并可执行 VACUUM）。

生成默认返回持久任务；查询任务后读取报告，或用 `wait: true` 等待成稿。

REST 同样提供这些新入口：`GET /api/sources`、`PATCH /api/sources/{key}`、`GET /api/archive`、`POST /api/archive/export`、`GET /api/storage/doctor` 和 `POST /api/storage/compact`。

工具和路由见 [MCP / REST 参考](docs/REFERENCE.md#mcp-and-rest)。REST 交互文档在 **[http://127.0.0.1:3890/docs](http://127.0.0.1:3890/docs)**。

## Web 工作台

Web 工作台是同一套本地服务与数据的图形界面：

- **来源与规则：** 查看所有已发现来源（含 `detected_unadapted`），启停已适配来源，管理项目映射规则。
- **工作复盘与汇报工作台：** 选日期、纳入或排除会话、补充离线工作、生成或重写项目稿、查看证据，并复制 Markdown 或纯文本。
- **模型用量：** 按日期查看 Token 与缓存读取，单独查看 DidWhat 调用；需要时补齐历史用量。
- **归档与存储：** 查看或导出 Markdown 归档，执行只读存储诊断，并在你确认后压缩存储。
- **设置：** 配置模型供应商与凭据、每日预生成及可选的后台预处理。

Web、REST、MCP 与 CLI 共享项目身份、报告任务、引用数据、来源开关和存储状态。

## 工作原理

![从本地 AI 会话到统一工作记录，再到按项目组织的报告](docs/assets/workflow.svg)

适配器读取本地 JSONL 日志和 SQLite 快照。Schema v7 把来源消息只存一份在 `source_messages`（`session_messages` 保留为兼容 VIEW），并通过 `sessions_fts_map` 维护有长度上限的 FTS5 索引。共享引擎识别项目、归并关联会话，在 SQLite 中保留来源证据并建立全文搜索索引。

核心引擎独立于交互界面。原生 CLI 和原生 MCP 直接调用同一个 Python 服务；Web 与 REST 在这套服务上提供界面和 HTTP 入口。

报告先固定范围、来源版本及快照清单，只读取缺口原文；校验通过的提取包、事实、结构化摘要和项目稿立即保存。发布完整草稿前再核验输入、租约和快照；引用、人工修订和明确快照确认沿用原契约。

证据跨读取页连续打包，充分使用模型输入预算。通用默认值为输入 100,000 字符、输出 16,384 tokens、调用上限 2,000 次、响应等待 180 秒；大上下文本地模型可配置更大的分包。见[供应商配置](docs/REFERENCE.md#configuration)。

工作复盘展示会话全程，报告取证只统计所选日期、时区和纳入范围。草稿、快照、设置及可选的 Markdown 归档与索引一起保存在本地。

## 隐私与本地优先

- **只读访问来源。** 适配器不会写入 Codex、Claude Code、OpenCode、zCode、DSH、Pi、Antigravity 或 Orca 的数据。SQLite 来源先复制到私有临时快照再读取，WAL 恢复和 SHM 创建不触碰原文件；过期快照会自动清理。
- **索引与归档都在本地。** 会话、项目、报告、快照、设置和 Markdown 归档保存在你的机器上；DidWhat 没有托管服务，也没有遥测。
- **只有你主动发起时才联网。** 只有配置供应商后的连接测试、报告生成/重写，或显式开启的预处理会调用模型，并且只把选中的证据发送给你配置的供应商。本地导出、诊断、压缩、搜索与归档操作不调用网络或模型。
- **凭据只保存引用。** 供应商凭据可使用环境变量引用或 DSH 本地凭据存储；DidWhat 自己的只写凭据库在列表中只显示掩码。非回环 HTTP 绑定要求设置 `DIDWHAT_HTTP_TOKEN`，并拒绝不受信任的 Host/Origin 请求头。

## 文档

- [Windows 操作手册](docs/USER_GUIDE.zh-CN.md)：从启动、同步、成稿到确认和关闭。
- [参考文档](docs/REFERENCE.md)：来源、CLI、MCP/REST、配置和已有索引。
- [已有索引](docs/REFERENCE.md#existing-indexes)：schema v7 迁移、`.pre-v7.bak` 备份与回退步骤。
- [English README](README.md)。
- `didwhat --help` / `didwhat <command> --help`：查看命令选项。

## 参与贡献

欢迎新增适配器、改进报告流程、反馈问题或完善文档。

- **核心引擎与适配器：**[`src/didwhat`](src/didwhat)。
- **Web 工作台：**[`web/src`](web/src)。
- **后端回归：**[`tests`](tests)。
- **前端回归：**[`web/tests`](web/tests)。

运行后端与前端检查：

```bash
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest
cd web
npm test
npm run build
```

Windows 将 `.venv/bin/python` 换为 `.\.venv\Scripts\python.exe`。

反馈问题时，附工具名称、操作、预期结果和相关报错。提交改动时，补充针对性回归，并保持四个入口的行为一致。

## 许可证

DidWhat 采用 **MIT + NO CLAUDE License (MITNC-1.0)**（`LicenseRef-MITNC-1.0`），全文见 [LICENSE](LICENSE)。

该许可证向除 Anthropic, PBC 及其关联方与自动化工具之外的所有人授予标准 MIT 式许可；由于排除 Anthropic 及其工具，本项目属于源码可见（source-available），而非 OSI 认可的开源许可证。

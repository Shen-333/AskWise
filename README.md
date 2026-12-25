# AskWise · 知问课堂

一间可以随时追问、暂停续学、测验后回看原讲段的多智能体课堂。由我独立开发，当前示范课是面向初学者的 **《Python 列表与字典入门》**，共五讲。

给定 `items = ["苹果", "梨"]`，为什么 `items[1]` 取到的是梨？学生可以点开讲师引用的教材，追问“那我想在第二个位置插入桃呢？”，再做一份只覆盖已讲内容的测验。交卷后点错题旁的「回看对应讲段」，就能回到原来的代码示例。

[模拟体验](#demo) · [系统架构](#architecture) · [真实课堂部署](#live) · [运行测试](#tests) · [实测结果](#results) · [排查问题](#faq) · [演示脚本](docs/演示脚本.md)

<a id="demo"></a>

## 先试一节课

以下命令使用 Windows PowerShell。首次下载仓库需要 Git，模拟网页只需 Node.js 和 npm。已在仓库根目录时跳过克隆。

```powershell
git clone https://github.com/Shen-333/AskWise.git
Set-Location AskWise
```

**模拟网页**使用固定教学脚本，进度保存在浏览器标签页内。无需 PostgreSQL、后端或云端密钥。

```powershell
Set-Location frontend
npm.cmd ci
$env:VITE_MODE = 'mock'
npm.cmd run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

打开 [模拟课堂](http://127.0.0.1:5173/login)，使用页面预填的演示账号登录。选择「开始新课堂」，读完第一讲，点引用查原文，返回后试一次快捷追问。点「继续讲解」，再点「开始测验」。两讲后的模拟卷有四题，故意答错一题即可体验回顾和定位。点「返回课堂」可以继续学第三讲。

在终端按 Ctrl+C 停止开发服务器。下文各组命令默认在**新的仓库根目录终端**执行。切换到真实模式前先停止模拟服务器，避免同一 Vite 项目的开发锁冲突。

**命令行模拟**只需 Python 和 uv。在仓库根目录执行以下命令，安装依赖后不调用模型。

```powershell
$env:PYTHONUTF8 = '1'
uv sync --locked --python 3.12
uv run --locked python scripts/run_mock_classroom.py --store memory
uv run --locked python scripts/run_mock_classroom.py --v2-quiz 2
```

第一条课堂脚本用固定三题验证状态流，预期答对 2/3 并进入回顾，退出即丢弃内存进度。第二条仅预览 v2 两讲后的四道公开题面。模拟网页与命令行演示都不能用于验证真实账号隔离。

<a id="architecture"></a>

## 一次提问如何变成一份测验

```mermaid
flowchart TD
    UI["React + TypeScript 课堂"] -->|"登录、动作、草稿、交卷"| API["FastAPI · 会话鉴权"]
    API -->|"SSE 增量、快照、阶段"| UI
    API --> G["LangGraph · 课堂状态与暂停点"]
    G --> L["讲师 · 分讲示例与练习反馈"]
    G --> A["助教 · 结合上下文答疑"]
    G --> E["出题官 · 按进度组卷"]
    L --> R["按课程版本与知识点检索"]
    A --> R
    E --> R
    R --> V["百炼 Embedding + 本地 Chroma"]
    L --> M["DeepSeek · 生成文本或结构化试卷"]
    A --> M
    E --> M
    E --> C["范围、题型、引用校验"]
    C --> Q["公开题面 · 等待交卷"]
    Q --> S["本地规则判分与错题回顾"]
    G --> DB[("PostgreSQL · 业务数据与检查点")]
    C --> DB
    S --> DB
```

- **讲师**按讲段给出代码、解释、预期输出和引用。思考题可跳过、重答、请求提示或查看讲解，不计入测验成绩。**助教**使用当前讲义、近期对话、摘要和检索结果回答追问，不推进讲次。
- **出题官**接收实际讲义和对应教材。v2 正常卷在第 1～5 讲后分别出 3、4、5、5、5 题，包含单选、判断和单空填空。生成或校验连续失败时可以切换到已讲范围内的预置短卷，页面会提示来源。
- **后端判分**。交卷前只返回公开题面。填空按字符串去除首尾空白，保留前导零，因此 `002` 和 `2` 不同。系统不执行学生输入的代码。
- **恢复与隔离**。课堂归属、历史、草稿和成绩保存在 PostgreSQL。LangGraph 检查点用于续课，重复提交通过请求标识及数据库约束去重。当前 SSE 事件总线在进程内，后端使用单 worker。

[状态图](backend/app/classroom/graph.py) · [检索](backend/app/rag/retriever.py) · [组卷校验](backend/app/classroom/quiz_validation.py) · [判分](backend/app/classroom/grading.py) · [前端课堂](frontend/src/Classroom.tsx)

<a id="live"></a>

## 从空库启动真实课堂

本地联调环境为 Windows、Python 3.12.8、uv 0.12.17、Node.js 24.21.0、npm 11.19.0、PostgreSQL 17.12 和 Microsoft Edge 159。项目声明 Python ≥ 3.12，以下使用 3.12。全量浏览器测试使用已安装的 Edge。

真实模式需要可访问的 PostgreSQL 17 实例、DeepSeek 和阿里云百炼服务。**入库会发送教材分块，授课会发送检索问题、教材片段和相关对话，可能产生费用。** 建议先使用演示数据。以下只绑定本机地址。

### 1. 安装并检查教材

```powershell
$env:PYTHONUTF8 = '1'
uv sync --locked --python 3.12
npm.cmd --prefix frontend ci
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
uv run --locked python scripts/ingest_course.py courses/python-list-dict-v2 --check
```

预期看到 v2、五个知识点、每个知识点两个分块。`--check` 只校验本地文件，尚未写入数据库。若之前已安装前端依赖且锁文件未变，可跳过本节的 npm 安装命令。

### 2. 建库并配置根目录 .env

以有建库权限的账号登录本机 PostgreSQL，在 `postgres` 库中依次单独执行下面两条 SQL。可用 pgAdmin 查询工具或 `psql -h 127.0.0.1 -p 5432 -U postgres -d postgres`。不要在事务中执行建库命令。已有同名库时先确认用途，必要时改用新库名。

```sql
CREATE DATABASE askwise ENCODING 'UTF8' TEMPLATE template0;
CREATE DATABASE askwise_test ENCODING 'UTF8' TEMPLATE template0;
```

在本机编辑 [环境变量模板](.env.example) 的副本 `.env`。应用连接账号需要能在对应库中建表，测试账号还需要创建临时 schema 的权限。使用专用本地库，**两个库名必须不同**。

| 配置项 | 如何填写 |
| --- | --- |
| `DATABASE_URL` | 沿用模板中的 `postgresql+psycopg` 格式，填本机账号、密码、主机和端口，库名为 `askwise`。密码中的特殊字符需做 URL 编码 |
| `TEST_DATABASE_URL` | 指向 `askwise_test`。若 PostgreSQL 在容器中，两个 URL 都填宿主机映射端口 |
| `SITE_ORIGIN` | 本文使用 `http://127.0.0.1:5174`，请修改模板默认值。不要附加 `/login` |
| `DEEPSEEK_API_KEY`、`CHAT_MODEL` | 填可用密钥和模型名，验收使用 `deepseek-flash` |
| `DASHSCOPE_API_KEY`、`DASHSCOPE_WORKSPACE_ID` | 填百炼密钥；使用特定业务空间时填写对应 ID |
| `EMBEDDING_MODEL`、`DATA_DIR` | 验收使用 `qwen3.7-text-embedding-flash`，向量维度 1024。默认目录 `data` 相对仓库根目录解析 |

**按需朗读**　在真实课堂的讲师消息旁点击「播放讲解」。后端需要北京地域的 `DASHSCOPE_WORKSPACE_ID` 和有相应权限的 `DASHSCOPE_API_KEY`。模型 `TTS_MODEL=qwen-audio-3.0-tts-flash`，`TTS_VOICE` 留空默认使用 `longanfengyue`。只发送清洗后的讲师正文，跳过代码块和思考题。打开课堂、阅读文字及模拟模式均不请求语音。

首次合成按[百炼价格](https://help.aliyun.com/zh/model-studio/qwen-audio-3-0-tts-flash)计费，北京地域验收时每万计费字符 1 元，以实际账单为准。MP3 缓存在 `DATA_DIR/audio/`。缓存丢失或模型、音色、正文变化后再次点击会重新合成。合成或播放失败可重试，正文照常显示。旧版升级请在 backend 目录对原业务库执行 `uv run --locked python -m alembic upgrade head` 并重启后端，无需重新入库。

密钥只放在后端配置，勿写进 `VITE_` 变量或提交到 Git。终端已有的同名环境变量会覆盖文件配置，切换环境时请核对。首次部署无需 `data/day4.env`。

### 3. 初始化业务表、检查点和账号

```powershell
$env:PYTHONUTF8 = '1'
Push-Location backend
try {
    uv run --locked python -m alembic upgrade head
    if ($LASTEXITCODE) { throw '业务表迁移失败' }
    uv run --locked python -m alembic current
} finally { Pop-Location }
uv run --locked python scripts/run_mock_classroom.py --store postgres --init-db
if ($LASTEXITCODE) { throw '检查点初始化失败' }
uv run --locked python scripts/seed_users.py
```

1. Alembic 负责业务表。当前版本应显示 `f453b34a0d03 (head)`。
2. `--init-db` 单独创建 LangGraph 检查点，看到「检查点表已创建或已存在」即可。这个命令不会开课。
3. 在**交互式终端**依次为 `student1`、`student2` 设置密码。输入时不会显示字符。首次应新增 2 个账号，重复运行保留原密码。`STUDENT1_PASSWORD` 是联调脚本的配置项名，登录页要输入自己刚设置的密码。

### 4. 正式入库

```powershell
uv run --locked python scripts/ingest_course.py courses/python-list-dict-v2
```

确认输出「已核对 PostgreSQL 和 Chroma 的 10 个分块、正文和元数据」。新课堂入口只展示 v2。向量索引在 `DATA_DIR/chroma`，启动后端时保持同一数据目录和向量模型。重复导入会再次请求向量服务。

### 5. 在两个终端启动

**终端 A** 从仓库根目录进入后端，保留进程运行。Windows 上 psycopg 异步连接使用 Selector 事件循环。

```powershell
Set-Location backend
uv run --locked python -m uvicorn app.main:create_app --factory --loop asyncio:SelectorEventLoop --workers 1 --host 127.0.0.1 --port 8000
```

**终端 B** 从仓库根目录进入前端。Vite 将 `/api` 转发到本机 8000 端口。

```powershell
Set-Location frontend
$env:VITE_MODE = 'live'
npm.cmd run dev -- --host 127.0.0.1 --port 5174 --strictPort
```

打开 [真实课堂](http://127.0.0.1:5174/login)，登录 `student1`。登录框应为空，页面没有模拟账号提示。

### 6. 核对课堂闭环

1. 登录后选择「开始新课堂」，等第一讲结束，点击引用编号看教材，再返回课堂。
2. 追问“为什么取到的是第二个元素？”，确认进度仍是 1/5。点「继续讲解」，进入第二讲。
3. 开始测验，等草稿显示「已保存」后刷新。检查题目及作答仍在，再交卷。
4. 核对成绩和解析，点错题旁的「回看对应讲段」。从回顾页返回课堂继续上课，或结束课堂。未结束的课堂可从课程入口点「继续课堂」。
5. 如需核查调用，按课堂地址中的 ID 在 `DATA_DIR/logs/events.jsonl` 查找 `model_call`、`fallback`、`operation_end`。记录模型卷或预置卷来源，不要公开原始日志。

<a id="tests"></a>

## 运行测试

### 持续集成

每次推送和拉取请求都会触发 [AskWise CI](.github/workflows/ci.yml)。可在 [GitHub Actions](https://github.com/Shen-333/AskWise/actions/workflows/ci.yml) 查看各次运行。无需配置云服务密钥。

- 后端在 Ubuntu 上启动临时 PostgreSQL 17，健康检查通过后迁移测试库并运行 pytest。只提供模型占位值，不读取开发机的配置或数据。
- 前端用 Node 24 执行锁定安装、lint、live 构建和 Chromium 模拟课堂。构建不启动真实课堂，不运行付费验收。
- 两个任务均检查 JUnit 报告。没有测试、出现跳过或失败时，CI 会报错。报告保留在运行器临时目录，不上传。

### 后端

先完成上面的依赖安装、双库创建和 `.env` 配置。下面的测试不需要正式入库或调用付费模型。Alembic 默认读取 `DATABASE_URL`，因此先在独立 Python 进程里把迁移目标切到测试库，退出后开发库配置不变。

```powershell
Set-Location backend
$env:PYTHONUTF8 = '1'
@'
from app.config import settings
from sqlalchemy.engine import make_url
from alembic.config import Config
from alembic import command

if make_url(settings.database_url).database == make_url(settings.test_database_url).database:
    raise SystemExit("Use a separate test database.")
settings.database_url = settings.test_database_url
command.upgrade(Config("alembic.ini"), "head")
'@ | uv run --locked python -
if ($LASTEXITCODE) { throw '测试库迁移失败' }
$env:ASKWISE_TEST_DB = '1'
uv run --locked python -m pytest -q -rs
```

检查测试摘要中的跳过数。未设置 `ASKWISE_TEST_DB=1` 时，数据库用例可能跳过。恢复测试在临时 schema 内初始化检查点。不要把测试库指向需要保留的数据。

### 前端

已安装前端依赖后，在仓库根目录执行。浏览器测试使用 Edge 和空闲的 5193、5194 端口。

```powershell
Set-Location frontend
npm.cmd run lint
$env:VITE_MODE = 'live'
npm.cmd run build
$env:VITE_MODE = 'mock'
npm.cmd test
```

真实浏览器验收使用独立配置，会调用云端服务并重启测试后端。按[隔离联调说明](frontend/README.md)准备专用演示环境。上面的模拟测试不会运行真实用例。

<a id="results"></a>

## 实测结果与限制

[验收报告](evaluations/acceptance-report.md) · [逐项验收记录](evaluations/acceptance.md)

截至 2026-12-25，已启用的 17 项中有 16 项通过。AC-11 已[从空目录完成同机隔离复现](evaluations/reproduction.md)，另机验证待做。语音 AC-12 已通过。以下各行样本不同。

| 评估 | 结果 | 样本与解释 |
| --- | --- | --- |
| 回归测试 | 后端 285 项、Edge 16 项通过 | 后端零跳过。另做真实浏览器联调 |
| 5.8.1 独立十轮复测 | 流程完成 10/10，全模型无降级 10/10 | [复测记录](evaluations/closed-loop-retest.json)。平均 7.551 秒，出题首次成功 7/10，另 3 次范围校验失败后重试成功 |
| 5.8 十轮基线 | 流程完成 10/10，全模型无降级 1/10 | [逐轮记录](evaluations/closed-loop.json)。固定两讲和一次追问，平均 8.215 秒，九轮因出题校验失败使用预置卷 |
| 连续追问 | 两轮均 5/5 | [五讲复测](evaluations/followups-b4b235e5071c472bb7ca03639ad47f93.json)，另测范围外问题 |
| 讲授范围与引用 | 范围内 20/20，完整引用支持 19/20 | [五轮两讲抽检](evaluations/day5-2/sampling-v2.md)。答案绑定原文支持另计 19/20 |
| 浏览器耗时 | 首讲首字 2.459 秒，五步累计 10.015 秒 | [单节两讲基线](evaluations/baseline.md)，从开课到成绩回顾 11.553 秒 |
| 模型费用 | 约 0.00981～0.01775 元/节 | 同一节课，含一次提示、一次追问和四题测验。对话输入 4052、输出 1204、向量输入 98 Token |
| 一次性教材入库 | 约 0.000239 元 | v2 共 10 块、1914 Token，复用索引时不重复计算 |

费用按采样日目录价估算，缓存命中明细未知。未计免费额度、服务器或运维成本。两讲单样本不能直接代表完整五讲或反复追问的成本。

### 为什么保留多 Agent

[六轮对照](evaluations/comparison.md)中，单 Agent 和多 Agent 各运行三轮，五问分别命中 15/15 和 14/15。多 Agent 的一次漏答发生在检索代理故障时，另有一轮出题失败后使用预置卷。样本不足以说明哪种编排教学效果更好。保留角色分工的工程理由是讲解、答疑和组卷可以分别调整提示、校验与故障恢复策略，判分仍由同一套规则完成。

已知限制包括外部服务延迟、出题重试和引用不完全支持。课堂单次异步检索等待上限为 10 秒，向量请求配置为 8 秒，超时后可能进入降级。Day 5 实测既有三讲五题模型卷，也有三讲三题预置卷。5.8 和 5.8.1 使用温度 0 的内存课堂，网页使用模型默认温度。修复后填空题由后端拼接唯一空位，仍需跟踪出题范围。可在根目录执行 `uv run --locked python evaluations/run_closed_loop.py --batch retest --report` 离线复算。

<a id="faq"></a>

## 常见问题

| 现象 | 先检查 |
| --- | --- |
| 登录页预填了模拟账号 | 在运行 Vite 的终端设置 `VITE_MODE=live` 并重启。若使用构建产物，需重新构建 |
| 登录提示账号或密码错误 | 用创建账号时输入的密码。确认建号脚本与后端连接同一个开发库，重跑脚本不会重置已有密码 |
| 请求返回 403 或 502 | 核对浏览器地址与 `SITE_ORIGIN` 的协议、主机和端口。不要混用 localhost 和 127.0.0.1。再检查后端是否启动及 Vite 代理目标 |
| 端口已占用 | 换前端端口时同步修改 `SITE_ORIGIN` 并重启后端。换 API 端口时同时改 Uvicorn 的 `--port` 和前端终端的 `ASKWISE_API_PORT` |
| 没有课程或检索不到教材 | 确认已正式导入 v2，检查数据库、`DATA_DIR`、向量模型和百炼权限。只跑 `--check` 不会创建课程 |
| 开课报 checkpoints 不存在 | 在根目录重新执行第 3 步的 `--store postgres --init-db`，核对数据库和 schema |
| Windows 出现 ProactorEventLoop 错误 | 使用上面的 Uvicorn 启动命令，保留 `--loop asyncio:SelectorEventLoop` |

## 仓库导航

[产品需求](docs/知问课堂-PRD.md) · [技术设计](docs/知问课堂-TRD-技术设计文档.md) · [开发手册](docs/知问课堂-5天开发执行手册.md) · [前端说明](frontend/README.md) · [示范课教材](courses/python-list-dict-v2/materials.md) · [评估目录](evaluations/)

真实课堂演示已录制，时长 1 分 55 秒，待审阅后发布。可先查看[分镜、旁白和实际作答](docs/演示脚本.md)。

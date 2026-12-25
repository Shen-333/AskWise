# AC-11 · 从空目录复现文本课堂

2026-12-25，按 [5.3 发布的 README](https://github.com/Shen-333/AskWise/blob/01bbc582127dd65a1ccb47e1749ed3f11a5d2928/README.md) 实测。**同机隔离复现通过**。新克隆没有改动跟踪文件，未补充项目启动步骤。[PRD 10.1](../docs/知问课堂-PRD.md) 指定的新电脑尚未验证。

## 环境与执行记录

Windows，Python 3.12.8、uv 0.12.17、Node.js 24.21.0、PostgreSQL 17.12、Edge 159，1280 × 800。沿用本机工具链、包缓存和已授权的模型服务，数据库容器、依赖目录、索引、账号与浏览器上下文均为新建。下表命令默认从新仓库根目录执行，配置值和密码省略。

| 步骤与命令 | 预期 | 实测 |
| --- | --- | --- |
| `git clone https://github.com/Shen-333/AskWise.git D:/AskWise-AC11`，`git rev-parse HEAD` | 与远端 main 一致 | 01bbc582127dd65a1ccb47e1749ed3f11a5d2928 |
| `uv sync --locked --python 3.12`、`npm.cmd --prefix frontend ci` | 依锁文件安装 | 新 .venv 安装 125 包，前端安装 116 包 |
| `Copy-Item .env.example .env`，`uv run --locked python scripts/ingest_course.py courses/python-list-dict-v2 --check` | 本地教材可读 | v2 五个知识点各两块。另跑 `uv run --locked python scripts/run_mock_classroom.py --store memory`，模拟卷 2/3 |
| 新 PostgreSQL 容器映射到 127.0.0.1 的 55456，按 README 建库并配置 .env | 两个 UTF8 空库，独立数据目录 | askwise、askwise_test 均创建成功，DATA_DIR 指向新仓库的 data |
| 在 backend 执行 `uv run --locked python -m alembic upgrade head` 和 `uv run --locked python -m alembic current` | 到达最新迁移 | f452b34a0d02 (head) |
| `uv run --locked python scripts/run_mock_classroom.py --store postgres --init-db`，`uv run --locked python scripts/seed_users.py` | 初始化检查点和账号 | 检查点表就绪，交互创建两个演示账号 |
| `uv run --locked python scripts/ingest_course.py courses/python-list-dict-v2` | 重新生成向量并核对 | 版本 2dceed87，PostgreSQL 与 Chroma 的 10 块正文及元数据一致 |
| 按 README 启动两个终端，见下方端口配置 | 前端通过代理访问后端 | 新浏览器登录成功，完成下述真实课堂 |

原有端口占用，按 README 故障排查设置 `SITE_ORIGIN=http://127.0.0.1:5256`，两个终端分别执行以下命令。

```powershell
Set-Location backend
uv run --locked python -m uvicorn app.main:create_app --factory --loop asyncio:SelectorEventLoop --workers 1 --host 127.0.0.1 --port 8056
```

```powershell
Set-Location frontend
$env:VITE_MODE = 'live'
$env:ASKWISE_API_PORT = '8056'
npm.cmd run dev -- --host 127.0.0.1 --port 5256 --strictPort
```

## 一节真实课的证据

Edge 通过 Playwright 操作页面，课堂编号前缀 `436734d5`。本次验证两讲后开测的路径。

1. 新账号登录、开课，打开首讲引用并返回。选择“为什么 items[1] 取到第二个水果？”，收到助教答复。续讲后已讲范围为 kp1、kp2。
2. 出题官生成 4 题。逐题等待“已保存”，交卷前详情中有 4 份作答，未发现 answer 或 explanation 字段。刷新后重新打开题面，课堂详情与刷新前深度比较一致。
3. 交卷得到 2/4。打开错题原文，返回并回看对应讲段，确认对应标题进入视口。结束后出现“返回课程入口”。数据库核对到一份 model 卷、一条 2/4 提交和一节已结束课堂。
4. 新目录 events.jsonl 中 start、ask、continue、quiz、四次 draft、submit、end 均为 completed。下表按 model_call 统计，含入库。全部首次成功，无 fallback。仅此一节，不能推算十轮成功率。

| 模型 | 分项次数 | 请求数 / 授权上限 |
| --- | --- | --- |
| deepseek-flash | 讲师 2、助教 1、摘要 1、出题官 1 | 5 / 32 |
| qwen3.7-text-embedding-flash | 入库 1、讲解检索 2、追问检索 1、出题检索 1 | 5 / 20 |

## 异常与回归

- 克隆前额外执行的 `git ls-remote` 首次连接 443 超时。随后直接克隆成功。uv 硬链接不可用时自动复制。README 规定的启动与课堂步骤无失败，无需改码复测。
- 按 README 测试章节单独迁移 askwise_test，`uv run --locked python -m pytest -q -rs` 通过 260 项，耗时 46.18 秒。前端 `npm.cmd run lint`、live 构建通过，`npm.cmd test` 的 Edge 模拟回归通过 14 项，耗时 2.2 分钟。
- 验收后新克隆 `git status -sb` 无文件变化。已停止本次前后端和数据库容器，移除临时配置里的云服务密钥副本。保留本机复现目录和停止的容器，未提交配置、原始日志或学生作答。

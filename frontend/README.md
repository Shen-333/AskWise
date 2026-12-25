# 知问课堂前端

在仓库的 frontend 目录使用 Node 24 和 npm。保留同级 courses 目录，模拟课堂从课程 Markdown 读取原文。

```powershell
npm ci
npm run dev
```

默认访问 [本地课堂](http://localhost:5173/login)。无需启动后端。演示账号 lin 或 yu，密码 demo。请勿输入真实密码或个人资料。

## 模拟课堂

按[演示脚本](../docs/演示脚本.md)登录，开课，点引用查原文，向助教提问，再继续到第二讲。v2 两讲卷依次选 B、错误、C，最后填 1，得 3/4。第二题可回看 append 示例。第 1～5 讲后开测分别有 3、4、5、5、5 题，每份含一道代码填空。旧课堂保留原版本，请新开课堂体验 v2。顶栏演示选项可模拟操作、原文、草稿失败或预置短卷。

登录态保存在 sessionStorage，每个演示账号的最近课堂保存在 localStorage。退出后可续课，结束课堂后可新开。刷新只恢复已保存的内容。讲解和回复采用固定脚本，评卷依据在浏览器模拟模块中，不能据此确认真实答案隔离。

## 真实模式与测试

本机可同时保留 5173 模拟预览和 [5174 真实课堂](http://127.0.0.1:5174/login)。在两个独立 PowerShell 终端分别启动。下列设置仅在对应终端生效。开发库和演示账号见 [4.1](../docs/每日开发阶段手册/day04/任务4.1-完成课堂接口.md)，勿把密码放进 VITE_ 变量。真实讲解、答疑、出题和随堂练习反馈会消耗云端额度。升级到 4.5.2 请先在 backend 运行 `uv run --locked --env-file ../data/day4.env python -m alembic upgrade head` 并重启后端。

```powershell
# backend
$env:SITE_ORIGIN='http://127.0.0.1:5174'
uv run --locked --env-file ../data/day4.env uvicorn app.main:create_app --factory --loop asyncio:SelectorEventLoop --workers 1 --host 127.0.0.1 --port 8000
```

```powershell
# frontend
$env:VITE_MODE='live'
npm run dev -- --host 127.0.0.1 --port 5174 --strictPort --bypass-lock
```

Vite 将 /api 转发至 127.0.0.1:8000。保持浏览器地址与 SITE_ORIGIN 一致。生产构建也要在运行 npm run build 前设置 VITE_MODE=live。真实模式不使用模拟凭据，不在服务失败时切换到模拟课堂。

- `npm run test:live` 使用单独的 Playwright 配置。保持 5174 真实前端运行并留出 8000，测试自行启动和重启后端，使用 data/day4.env 中的开发库和 student1、student2 演示账号。请先确保 student1 没有需要保留的进行中课堂，测试会继续并结束演示课。明确允许真实调用后在 frontend 终端设置 `$env:ASKWISE_LIVE_TEST='1'`。截图在 test-results/live，先保留证据再运行默认离线测试。
- `npm run lint` 运行静态检查。
- `npm run build` 检查类型并构建至 dist。
- `npm test` 默认使用已安装的 Microsoft Edge 和独立的 5193、5194 端口。前者运行模拟课堂，后者用拦截的 API 与本地 WAV 测试真实界面的朗读控件，均不请求云服务。真实课堂仅在点击讲师旁的「播放讲解」后按需合成，密钥仅在后端配置。设置 `CI=true` 后改用 Playwright Chromium，首次运行前执行 `npx playwright install chromium`。设置环境变量 CAPTURE=1 可在 test-results 中保留走查截图。

## Day 5 隔离联调

在本机 PostgreSQL 已可连接、v2 向量索引已就绪且 data/day4.env 已配置演示库和两个测试账号密码时，可用下面的路径独立启动前后端。仅用于本地测试，准备脚本直接创建业务表和 LangGraph 检查点，不验证 Alembic 迁移。不会复用进行中的课堂。

从仓库根目录打开单独的 PowerShell 终端。准备步骤不计费，最后一条命令使用真实模型，运行前确认本次调用授权。请使用空闲端口。

```powershell
$schema = uv run --locked python scripts/prepare_live_schema.py
if ($LASTEXITCODE -ne 0 -or $schema -notmatch '^aw_day52_[a-f0-9]{12}$') { throw '隔离环境初始化失败' }
$env:ASKWISE_LIVE_SCHEMA = $schema
$env:ASKWISE_API_PORT = '8052'
$env:ASKWISE_WEB_PORT = '5252'
$env:ASKWISE_LIVE_TEST = '1'
Set-Location frontend
npm.cmd run test:live
```

Playwright 自动启动并关闭本次 Vite 和后端。保留生成的 schema 名可在失败后续接同一演示课堂。数据留在本机供核查，脚本不会自动删除 schema。不要将测试环境变量用于日常开发。

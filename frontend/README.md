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

在 frontend/.env.local 设置 `VITE_MODE=live` 并重启开发服务。Vite 将 /api 转发到 http://127.0.0.1:8000。使用与后端 SITE_ORIGIN 相同的页面地址和已初始化的账号。HTTP 及事件入口见 src/api.ts。真实课堂路由和 SSE 重连在 Day 4 联调，连接失败时显示错误。删除该设置并重启可回到模拟模式。

- `npm run lint` 运行静态检查。
- `npm run build` 检查类型并构建至 dist。
- `npm test` 使用已安装的 Microsoft Edge 和独立的 5193 端口运行模拟课堂测试。设置环境变量 CAPTURE=1 可在 test-results 中保留走查截图。

# 任务 2.3 · 模型调用验证

2026-12-16 使用 deepseek-flash 完成两次真实请求。耗时为客户端观测的单次完整耗时，不能代表长期平均延迟。

| 用途 | 尝试 | 耗时 | 输入 Token | 输出 Token | 验证 |
| --- | --- | --- | --- | --- | --- |
| 讲师短讲解 | 1 | 760.35 ms | 29 | 50 | 收到 50 个非空正文片段，拼接后说明索引从 0 开始，items[1] 为梨 |
| 互动摘要 | 1 | 426.94 ms | 118 | 33 | summary 为中文字符串，confusion 为空数组，通过 Pydantic 校验 |

在仓库根目录运行 `uv run --locked python evaluations/check_model.py` 可复测，会调用付费服务。离线测试见 [test_llm_client.py](../backend/tests/test_llm_client.py)。

## 接入约定

- 在入口创建 new_llm()，用 ModelClient 包装后注入 build_graph。讲师和助教使用 astream，输出上限分别为 600 和 400 Token。摘要使用 ainvoke，指定摘要模型和 200 Token 上限。
- 出题使用 schema=QuizOutput 和 900 Token 上限。客户端要求服务返回 questions 对象，校验后还原成节点需要的顶层数组。此路径已用离线响应测试，真实出题留到任务 3.3。
- 客户端控制重试，每次 30 秒，最多两次尝试。节点捕获最终错误后直接降级。流式重试遇到不同前缀时抛出 StreamMismatch，后续事件层需清除未完成的临时消息。
- app.llm.client 的 model_call 日志通过 extra 提供节点、模型、尝试序号、耗时、状态和用量。缺失用量为 null。任务 2.8 统一输出为 JSON。

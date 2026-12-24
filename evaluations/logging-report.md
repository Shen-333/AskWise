# 任务 2.8 · 调用与检索日志验收

## 使用方式

真实课堂、课程入库、模型验证与五问评估的入口在运行时调用 configure_logging。默认追加到 DATA_DIR 下的 `logs/events.jsonl`，每行一个 JSON 对象，时间为 UTC。命令行的教学内容和错误提示独立于文件。已有五问评估报告仍会单独保存问题、回答、原文，不能把完整报告当成脱敏日志分享。

在仓库根目录查看最近一次动作。首次运行真实课堂后才会产生对应日志。

```powershell
$events = Get-Content data/logs/events.jsonl -Encoding utf8 | ForEach-Object { $_ | ConvertFrom-Json }
$last = $events | Where-Object { $_.trace_id } | Select-Object -Last 1
$events | Where-Object { $_.trace_id -eq $last.trace_id } |
    Select-Object event, node, purpose, status, duration_ms, tokens_in, tokens_out, hit_count, max_score
```

- session_id 对应课堂，trace_id 对应单次推进。一次追问可以有多次检索或重试。没有业务操作时 operation_id 为空，Day 4 可通过 log_context 传入。
- scope 区分课堂、入库、评估和历史回放。model_call 的 purpose 区分 lecturer、assistant、summary、query_embedding、ingest_embedding。每次尝试只记一条。向量服务报告的总 Token 作为输入用量，输出用量为空。未知值不能按零费用处理。
- retrieval 耗时已经包含查询向量生成。统计整轮耗时时避免再加一次向量耗时。空命中的 max_score 为 null。fallback 和 summary_failed 仅表示结果或失败原因，不重复统计费用。
- 只输出允许的字段。异常仅写类别和可用的定位信息，忽略异常全文、请求体、鉴权字段和师生消息。

## 离线核验

用本地模拟模型与临时向量响应运行真实状态图，检查并发隔离、正常问答、空检索、超时、摘要损坏、向量服务失败和字段排除。未重新连接付费服务。

将 [2.7 复测记录](followups-822eace43ef24131983a5b5b96b57053.json) 中的调用指标通过本次格式化器生成 [29 行脱敏样例](logging-replay.jsonl)。其中 12 次检索、15 次聊天模型调用、2 次降级。可用 replay-Q1 查看第一次提问的检索、回答与摘要。ts 表示回放时间，trace_id 由步骤编号生成。历史文件未记录向量调用明细和完整查询范围，样例未补造这些数据，不计入新一轮费用。

| 用途 | 调用次数 | 输入 Token | 输出 Token |
| --- | ---: | ---: | ---: |
| 讲解 | 5 | 2289 | 888 |
| 答疑 | 5 | 8064 | 468 |
| 摘要 | 5 | 1624 | 235 |
| 合计 | 15 | 11977 | 1591 |

后续真实运行时再核对百炼实际返回的用量字段。任务 4.6 负责补齐操作开始、结束、阶段与写入日志。

# 任务 2.5 · 助教联调记录

## 复现

在仓库根目录运行以下 PowerShell 命令。默认只讲第一讲，重复 --ask 在同一课堂按顺序追问。该脚本调用百炼与 DeepSeek，课堂状态仅在本次运行期间保留。

```powershell
uv run --locked python scripts/run_real_classroom.py --ask '刚才那个例子里，为什么 items[1] 取到的是第二个元素而不是第一个？' --ask '今天天气怎么样'
```

## 本次真实调用

教材 python-list-dict v1。讲师用 items = ["苹果", "梨"] 展示取值。以下为一次实测，实际生成文字可能变化。

| 问题 | 观察结果 | 课堂状态 |
| --- | --- | --- |
| 为什么 items[1] 是第二个元素 | 助教指出列表索引从 0 开始，苹果的索引为 0，梨的索引为 1。引用第一讲原文，摘要保留变量、例子和疑问 | question_seq=1，next_segment=2 |
| 今天天气怎么样 | 检索无命中，返回依据不足及讲义入口，摘要与困惑列表不变 | question_seq=2，next_segment=2 |

两次回答后均为 AWAITING_ACTION。引用对应分块 14638a8d-f871-5d26-8aa9-36c59a5d62b9。天气回复中的编号仅用于返回讲义。

另一次向量对照中，拼接标题后，第一讲内的最近距离分别约为 0.337 和 0.534。沿用距离上限 0.5。该结果只覆盖当前教材和这组问题。

## 交接

- 回答和摘要分别使用 400、200 Token 上限。摘要失败时保留上一轮 summary 与 confusion，不重放回答。
- 讲师和助教共用 citations.py。回放以 msg_end 的 citations 和最终正文为准，若收到 snapshot，替换本条消息已经显示的增量。
- 在 backend 下用 `uv run --locked python -m pytest tests/test_assistant.py tests/test_citations.py -q` 离线复查。
- 本次验证只覆盖第一讲真实答疑。任务 2.7 仍需在相应讲段执行完整五问并逐项人工核对。

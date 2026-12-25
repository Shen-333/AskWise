# 知问课堂 · 技术设计文档（TRD）

| 项目 | 内容 |
| --- | --- |
| 文档版本 | v1.0（2026-12-09） |
| 依据文档 | 《知问课堂-项目设计大纲》同日版本、《知问课堂-PRD》v1.0 |
| 读者 | 开发者本人 |
| 目标 | 把大纲中的架构和 PRD 中的功能落实到可以直接照着写代码的程度 |

本文中的代码片段用于说明接口用法，以第 1 天锁定版本的官方文档为准。

## 1. 技术选型与依赖

| 层级 | 选型 | 说明 |
| --- | --- | --- |
| 语言 | Python 3.12 及以上 | 前端使用 Node.js 的长期支持版本 |
| Web 框架 | FastAPI、Uvicorn、Pydantic v2 | Uvicorn 只开 1 个 worker，原因见 6.1 |
| 模型接入 | `langchain-core`、`langchain-deepseek` | 三个角色共用 `ChatDeepSeek` |
| 编排 | `langgraph`、`langgraph-checkpoint-postgres` | 状态图、中断恢复、检查点 |
| 数据库 | PostgreSQL 16 及以上、SQLAlchemy 2.x（异步）、Alembic、psycopg 3 | 业务数据和检查点保存在同一个数据库，业务表的结构由 Alembic 管理 |
| 向量检索 | `chromadb` | 持久化到本地目录 |
| Embedding | `dashscope`、LangChain 的 `DashScopeEmbeddings` | 模型 `qwen3.7-text-embedding-flash`，1024 维 |
| 前端 | React、Vite、TypeScript、`react-markdown` | 开发时用 Vite 代理 `/api`，保持同源 |
| 测试 | `pytest`、`pytest-asyncio`、`httpx` | 测试使用模拟模型，不需要密钥 |
| 配置 | `python-dotenv` | 密钥只放在后端 `.env` |

依赖管理：项目使用 uv 管理依赖。依赖声明在仓库根目录的 `pyproject.toml`，锁文件为同目录下的 `uv.lock`，两者都提交到仓库。添加依赖使用 `uv add 库名`，在新环境中安装使用 `uv sync`。运行命令时使用项目虚拟环境里的解释器，即 `.venv` 目录下的 `python`，不要使用系统里其他的 Python。

## 2. 目录结构

```text
知问课堂/
├── README.md
├── .env.example
├── .gitignore
├── pyproject.toml                 # 依赖声明
├── uv.lock                       # 依赖锁文件
├── backend/
│   ├── alembic.ini                # 数据库迁移配置
│   ├── alembic/                   # 业务表的迁移脚本
│   ├── app/
│   │   ├── main.py               # FastAPI 入口
│   │   ├── config.py             # 读取 .env
│   │   ├── api/                  # 路由：auth、courses、sessions、audio
│   │   ├── core/                 # security、errors、logging
│   │   ├── db/                   # models、repository
│   │   ├── classroom/            # LangGraph：state、graph、nodes、prompts、schemas、runner
│   │   ├── rag/                  # ingest、splitter、retriever
│   │   ├── llm/                  # 模型客户端封装
│   │   └── tts.py                # 语音合成（P1）
│   └── tests/
├── frontend/                     # React + Vite
├── scripts/
│   ├── ingest_course.py          # 资料入库与建立向量索引
│   ├── seed_users.py             # 创建预置账号
│   └── smoke_api.py              # 第 1 天的云端接口冒烟测试
├── courses/python-list-dict/
│   ├── course.yaml               # 课程信息、知识点、讲段
│   ├── materials.md               # 课程资料
│   └── preset.yaml               # 预置题与预置讲义
├── docs/                         # 大纲、PRD、本文件
├── evaluations/                  # 固定追问脚本、抽检表、对照实验结果
└── data/                         # 运行时生成，不提交：chroma/、audio/
```

## 3. 课堂状态

课堂状态是 LangGraph 在检查点中保存的内容。检查点是课堂进度的唯一来源，数据库不重复保存阶段。

| 字段 | 类型 | 写入节点 | 说明 |
| --- | --- | --- | --- |
| `session_id` | 字符串 | 初始化 | 同时作为 `thread_id` |
| `course_id`、`version_id` | 字符串 | 初始化 | 开课时确定，之后不变 |
| `stage` | 字符串 | 多个节点 | `AWAITING_ACTION`、`QUIZZING`、`REVIEW` 三种，只在中断点变化 |
| `next_segment` | 整数 | 讲师 | 下一个要讲的讲段序号，从 1 开始 |
| `total_segments` | 整数 | 初始化 | 讲段总数 |
| `taught_kps` | 字符串列表 | 讲师 | 已讲知识点 ID，由代码按讲段追加 |
| `current_lecture` | 字符串 | 讲师 | 当前讲段正文，供助教读取 |
| `question_seq` | 整数 | 助教 | 已回答的追问序号，用于生成幂等键 |
| `recent_messages` | 消息列表 | 各角色节点 | 最近 6 条原始消息，每次整体覆盖 |
| `summary` | 字符串 | 助教 | 互动摘要 |
| `confusion` | 字符串列表 | 助教 | 学生可能没掌握的知识点 ID |
| `action` | 对象 | 等待学生动作、等待交卷 | 校验后的学生动作 |
| `quiz_op_id`、`quiz_draft` | 字符串、对象 | 出题官 | 出题操作 ID 和通过校验的题目 |
| `quiz_id` | 字符串 | 保存题目 | 已写入数据库的测验 ID |
| `submission_request_id`、`submitted_answers` | 字符串、对象 | 等待交卷 | 交卷请求 ID 和作答 |
| `submission_id` | 字符串 | 保存提交 | 已写入数据库的提交 ID |

状态定义示意：

```python
from typing import Annotated, TypedDict
from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

class ClassroomState(TypedDict, total=False):
    session_id: str
    stage: str
    next_segment: int
    taught_kps: list[str]
    current_lecture: str
    question_seq: int
    summary: str
    confusion: list[str]
    action: dict
    quiz_op_id: str
    quiz_id: str
    submission_request_id: str
    submission_id: str
    recent_messages: Annotated[list[AnyMessage], add_messages]
```

「讲师讲解中」「助教回答中」这类处理中的名称不写入检查点，由正在运行的操作推导，见 6.3。

## 4. 状态图设计

### 4.1 节点与边

```mermaid
flowchart TD
    S([开始]) --> L[lecture 讲师讲解]
    L --> A[await_action 等待学生动作]
    A -- 提问 --> N[answer 助教答疑]
    N --> A
    A -- 继续讲解 --> L
    A -- 开始测验 --> G[generate_quiz 出题与校验]
    G --> SQ[save_quiz 保存题目]
    SQ --> W[await_submission 等待交卷]
    W --> R[grade 判分]
    R --> SS[save_submission 保存提交]
    SS --> E([结束])
```

| 节点 | 调用模型 | 写数据库 | 说明 |
| --- | --- | --- | --- |
| `lecture` | 是，流式 | 是，保存讲师消息 | 输出一个讲段 |
| `await_action` | 否 | 否 | 调用 `interrupt()`，等待学生动作 |
| `answer` | 是，回答流式，摘要不流式 | 是，保存助教消息 | 回答一次追问并更新摘要 |
| `generate_quiz` | 是，不流式 | 否 | 生成并校验题目，结果只写入状态 |
| `save_quiz` | 否 | 是，保存测验和题目 | 按出题操作 ID 幂等写入 |
| `await_submission` | 否 | 否 | 调用 `interrupt()`，等待交卷 |
| `grade` | 否 | 否 | 纯计算，不产生副作用 |
| `save_submission` | 否 | 是，保存提交 | 按交卷请求 ID 幂等写入 |

图的两个中断节点里，`interrupt()` 必须是节点的第一步，之前不能有写数据库或调用模型的代码，因为恢复时节点会从头执行。

### 4.2 节点细节

**`lecture`**

1. 读取 `next_segment` 对应的知识点和讲解要点。
2. 调用检索工具，只在该知识点的分块中检索，取前 3 条。
3. 流式调用讲师模型，每收到一段文字就向页面发送增量事件。
4. 输出结束后解析引用标记，把正文写入 `classroom_messages`。
5. 更新状态：`next_segment` 加 1，`taught_kps` 追加当前知识点，`current_lecture` 替换为本次正文，`stage` 设为 `AWAITING_ACTION`。
6. 模型超时或报错时重试一次，仍失败则改用该知识点的预置讲义，并标记来源为预置。

**`await_action`**

```python
from langgraph.types import interrupt

def await_action(state: ClassroomState) -> dict:
    payload = interrupt({"stage": "AWAITING_ACTION",
                         "segment": state["next_segment"] - 1,
                         "taught_kps": state["taught_kps"]})
    action = ActionPayload.model_validate(payload)   # 非法内容在这里被拒绝
    return {"action": action.model_dump()}
```

条件边根据 `action.type` 选择下一个节点：`ask` 到 `answer`，`continue` 到 `lecture`，`quiz` 到 `generate_quiz`。

**`answer`**

1. 用「学生问题 + 当前讲段标题」检索，取前 4 条。结果全部低于相似度阈值时，不调用模型，直接返回固定的「依据不足」回复和相关讲义的引用。
2. 流式调用助教模型，输出结束后解析引用，把回答写入 `classroom_messages`。
3. 再用一次不流式的调用更新 `summary` 和 `confusion`，返回 JSON，由 Pydantic 校验。这一步失败时保留原有摘要，不影响已显示的回答。
4. `question_seq` 加 1，`stage` 设为 `AWAITING_ACTION`。

**`generate_quiz`**

1. 在已讲知识点的分块中检索，取前 6 条。
2. 调用出题模型，要求 JSON 输出，用 Pydantic 模型解析。
3. 按大纲的 5 条规则校验。题量规则：题目数在 3 到 5 之间，已讲知识点不足 3 个时以预置题的实际数量为准。
4. 校验失败时重试一次，仍失败则从已讲知识点的预置题中取题，并标记来源为预置。
5. 生成出题操作 ID，把题目和操作 ID 写入状态。

**`save_quiz`**

1. 按出题操作 ID 查询，已存在则直接使用已有测验。
2. 不存在时，在一个事务里写入 `quizzes` 和 `questions`。
3. 把 `quiz_id` 写入状态，`stage` 设为 `QUIZZING`。

**`await_submission`**

与 `await_action` 相同的结构，等待的载荷包含 `stage`、`quiz_id`。恢复值是交卷动作，包含请求 ID 和作答。作答中的题目 ID 或选项 ID 不合法时拒绝。

**`grade`**

从数据库读取标准答案，与学生作答逐题比较，得到答对题数和错题对应的知识点。

**`save_submission`**

1. 按交卷请求 ID 查询，已存在则直接使用。
2. 不存在时写入 `submissions`。该表的 `quiz_id` 有唯一约束，作为第二重保护。
3. 把 `submission_id` 写入状态，`stage` 设为 `REVIEW`。

### 4.3 编译与恢复

```python
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import StateGraph, START, END
from langgraph.types import Command

# 连接地址使用 psycopg 驱动的写法，例如 postgresql://用户:密码@localhost:5432/askwise
checkpointer = AsyncPostgresSaver.from_conn_string(checkpoint_db_url)
await checkpointer.setup()   # 只在数据库初始化时执行，创建检查点相关的表
graph = builder.compile(checkpointer=checkpointer)
config = {"configurable": {"thread_id": session_id}}

# 恢复：有未完成的中断时传入学生的动作，否则传 None 让未完成的节点继续执行
graph_input = Command(resume=payload) if has_pending_interrupt else None
async for chunk in graph.astream(graph_input, config, stream_mode=["custom", "updates"]):
    ...
```

检查点保存器的创建方式（直接创建，还是配合 `async with` 使用）以锁定版本的官方文档为准。

判断是否有未完成的中断：读取 `graph.get_state(config)`，查看待执行任务上是否带有中断信息。

## 5. 角色提示词契约

三个角色使用同一个模型，区别在提示词和输入。提示词模板放在 `classroom/prompts/`，用占位符注入结构化输入，不把整段历史直接拼进去。

| 项目 | 讲师 | 助教 | 出题官 |
| --- | --- | --- | --- |
| 输入 | 本讲段的知识点、讲解要点、资料片段 | 当前讲段正文、学生问题、互动摘要、最近 6 条消息、资料片段 | 已讲知识点、学生困惑、资料片段、题量 |
| 输出 | Markdown：正文、一个代码块、至少一个引用标记 | Markdown 回答，可带引用标记 | JSON：题目数组 |
| 调用方式 | 流式 | 回答流式；摘要更新不流式 | 不流式，JSON 输出 |
| 输出上限 | 600 Token | 回答 400 Token；摘要 200 Token | 1800 Token |

共同的约束：

- 只能引用输入中给出的资料片段，标记写成 `[1]`、`[2]`，对应片段的序号。超出范围的标记由后端删除。
- 不得引入资料以外的事实。
- 使用简体中文。

引用的后处理：后端把 `[n]` 映射为分块 ID，写入 `message_citations`，页面点击时按分块 ID 查询原文。

出题官通过 JSON 对象的 `questions` 数组返回试卷。仅填空题可将 `stem` 分成 `before`、`after` 两个字符串，服务端在两段之间插入唯一的 `___`。原有字符串仍需满足单空约束。下表描述组装后的内部结构，存储和前端题面继续使用字符串。

结构校验失败时，模型调用日志的 `validation_issues` 最多记录八条白名单字段路径和错误码，下标从 0 开始。第二次生成附上纠错提示，不回传失败的模型输出。两次都失败时继续使用原有降级策略。

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `type` | 字符串 | `single_choice`、`true_false` 或 `fill_blank` |
| `stem` | 字符串 | 题干，不为空 |
| `options` | 数组 | 填空题空数组，单选题 4 项，判断题固定为「正确」「错误」两项，每项有 ID 和文本 |
| `answer` | 字符串 | 有选项时必须是选项 ID，填空题是 1～64 字符的单行短值，保留前导零 |
| `explanation` | 字符串 | 解析 |
| `kp_id` | 字符串 | 知识点 ID |
| `source_ref` | 整数 | 依据的资料片段序号 |

## 6. 运行与事件推送

### 6.1 一次操作的流程

学生每做一个动作，后端按下面的顺序处理：

1. 校验登录状态和课堂归属。
2. 按「课堂 ID + 请求 ID」查询操作记录，已存在则直接返回已有结果。
3. 校验当前阶段是否允许该动作，以及该课堂是否有操作正在进行。
4. 写入一条操作记录，在后台启动一次图的执行，立即返回 202 和操作 ID。
5. 后台执行图，执行过程中通过事件总线把内容推给页面。
6. 执行结束后更新操作记录。

同一个课堂串行执行，靠内存中「每个课堂一把锁」保证。因此服务只能开一个 worker。

### 6.2 动作与阶段的对应

| 动作 `type` | 允许的阶段 | 恢复载荷 |
| --- | --- | --- |
| `ask` | `AWAITING_ACTION` | 问题文本，不超过 200 字 |
| `continue` | `AWAITING_ACTION`，且还有未讲的讲段 | 空 |
| `quiz` | `AWAITING_ACTION`，且至少讲完 1 个讲段 | 空 |
| `submit` | `QUIZZING` | 请求 ID、作答 |

开课时后端自动启动一次执行，从 `lecture` 开始，不需要学生动作。

### 6.3 事件格式

页面通过 `GET /api/sessions/{id}/events` 接收事件。每个事件有 `event`（类型）和 `data`（JSON）两部分。

| 事件类型 | 数据 | 发送时机 |
| --- | --- | --- |
| `snapshot` | 当前正在生成的消息 ID 和已生成的文字 | 连接建立时，如果有消息正在生成 |
| `op_started` | 操作 ID、动作类型 | 操作开始 |
| `msg_start` | 消息 ID、角色 | 一条消息开始生成 |
| `msg_delta` | 消息 ID、增量文字 | 每生成一段文字 |
| `msg_end` | 消息 ID、角色、引用、知识点 | 一条消息生成完毕 |
| `quiz_ready` | 测验 ID、题面列表（不含答案） | 题目保存成功 |
| `stage` | 最新阶段、操作状态（完成或失败） | 操作结束，之后服务端关闭连接 |
| `notice` | 提示代码、提示文字 | 降级或出错时 |
| `ping` | 空 | 每 15 秒一次，保持连接 |

页面显示的阶段由「检查点中的阶段」和「正在运行的操作」共同决定。例如阶段是 `AWAITING_ACTION`、正在运行的动作是 `ask`，页面显示「助教回答中」。

### 6.4 事件总线

- 每个课堂维护一组订阅者队列，新连接加入一个队列。
- 页面断开后，后台任务继续执行到下一个中断点。页面重新进入时先读取完整状态，再连接事件。
- 执行中出现未预期的异常时，发送带失败状态的 `stage` 事件和 `notice`，课堂停在原阶段。

## 7. 检索设计

### 7.1 资料入库

由 `scripts/ingest_course.py` 完成，顺序如下：

1. 读取 `course.yaml`，写入课程、知识点和资料版本。
2. 读取 `materials.md`，按二级标题切分。每个二级标题对应一个知识点。
3. 同一标题下按空行分段，再把短段落合并，每个分块不超过 400 字，不重叠。
4. 每个分块写入 `document_chunks`，字段包括所属知识点、标题路径、序号和正文。
5. 分块批量生成向量，每批不超过 20 条，写入 Chroma。

重复执行入库脚本时，先删除该资料版本的分块和向量再写入。

### 7.2 向量索引

| 项目 | 取值 |
| --- | --- |
| 集合名 | `course_chunks` |
| 分块 ID | `资料版本 ID:分块序号` |
| 距离度量 | 余弦相似度 |
| 元数据 | `course_id`、`version_id`、`kp_id`、`seq`、`heading_path` |

### 7.3 查询

```python
col.query(
    query_embeddings=[vector],
    where={"$and": [
        {"course_id": {"$eq": course_id}},
        {"version_id": {"$eq": version_id}},
        {"kp_id": {"$in": kp_ids}},
    ]},
    n_results=4,
    include=["metadatas", "distances"],
)
```

- 每次查询都带课程和资料版本过滤，保证只检索当前课堂绑定的资料。
- 余弦距离大于 0.5 的结果视为不相关，丢弃。这个阈值是初始值，按抽检结果调整。
- 检索由节点在调用模型之前确定性地执行，每次调用模型前检索一次，不交给模型决定是否检索。这样可以控制延迟和费用。

## 8. 数据库设计

### 8.1 表清单

| 表 | 关键字段 | 约束与索引 |
| --- | --- | --- |
| `users` | `id`、`username`、`password_hash`、`role` | `username` 唯一 |
| `login_sessions` | `id`、`user_id`、`expires_at`、`created_at` | 按 `expires_at` 建索引 |
| `courses` | `id`、`title`、`description`、`goal`、`estimated_minutes` | |
| `knowledge_points` | `id`、`course_id`、`seq`、`name`、`teaching_points` | 同一课程内 `seq` 唯一 |
| `course_versions` | `id`、`course_id`、`version_no`、`source_path`、`created_at` | 同一课程内 `version_no` 唯一 |
| `document_chunks` | `id`、`version_id`、`kp_id`、`seq`、`heading_path`、`content` | 按 `version_id` 和 `kp_id` 建索引 |
| `classroom_sessions` | `id`、`user_id`、`course_id`、`version_id`、`status`、`draft_answers`、`ended_at`、`created_at` | 每个学生每门课只能有一个未结束的课堂，见 8.2 |
| `classroom_messages` | `id`、`session_id`、`seq`、`role`、`message_key`、`content`、`origin`、`created_at` | 同一课堂内 `seq` 唯一、`message_key` 唯一 |
| `message_citations` | `message_id`、`marker`、`chunk_id` | 同一消息内 `marker` 唯一 |
| `quizzes` | `id`、`session_id`、`op_id`、`origin`、`created_at`、`returned_at` | `op_id` 唯一，按 `session_id` 对 `returned_at IS NULL` 建部分唯一索引，保留历次试卷 |
| `questions` | `id`、`quiz_id`、`seq`、`type`、`stem`、`options`、`answer`、`explanation`、`kp_id`、`chunk_id`、`origin` | 同一测验内 `seq` 唯一 |
| `submissions` | `id`、`quiz_id`、`session_id`、`user_id`、`op_id`、`answers`、`score`、`total`、`result`、`created_at` | `op_id` 唯一，`quiz_id` 唯一 |
| `classroom_operations` | `id`、`session_id`、`request_id`、`action`、`status`、`created_at` | 同一课堂内 `request_id` 唯一 |
| `preset_questions`、`preset_notes` | 知识点 ID、题目内容或讲义内容 | 入库脚本写入 |

### 8.2 幂等与唯一约束

业务数据库是题目、提交和成绩的权威来源。所有写入数据库的节点都按固定的键去重：

| 写入 | 去重键 | 键的来源 |
| --- | --- | --- |
| 讲师消息 | `message_key` 为 `lecture:讲段序号` | 状态中的 `next_segment` |
| 助教消息 | `message_key` 为 `answer:追问序号` | 状态中的 `question_seq` |
| 测验和题目 | `quizzes.op_id` | 出题节点生成并写入状态 |
| 提交 | `submissions.op_id`，另有 `quiz_id` 唯一 | 页面提交的请求 ID |

PostgreSQL 支持带条件的唯一索引，用它实现「每个学生每门课只有一个未结束的课堂」：

```sql
CREATE UNIQUE INDEX one_active_session_per_course
ON classroom_sessions (user_id, course_id)
WHERE status = 'active';
```

### 8.3 写入顺序与恢复

1. 业务数据和检查点保存在同一个 PostgreSQL 数据库中。检查点相关的表由 LangGraph 的 `setup()` 创建，表名以 `checkpoint` 开头；业务表由 Alembic 管理。Alembic 生成迁移脚本时，要排除 `checkpoint` 开头的表。
2. 节点先提交业务事务，再由 LangGraph 写检查点。
3. 如果业务事务已提交、检查点还没有推进，下一次执行会从上一个检查点重新运行该节点。因为节点按 8.2 的键去重，重新运行不会产生重复数据。
4. 恢复时，题目和成绩以数据库为准。

### 8.4 数据库初始化

1. 安装 PostgreSQL 并启动服务，版本为 16 或更高。
2. 创建一个数据库，例如 `askwise`。
3. 在 `.env` 中配置数据库连接地址。
4. 执行 `alembic upgrade head`，创建业务表。
5. 首次启动后端时调用检查点保存器的 `setup()`，创建检查点表。
6. 运行入库脚本，写入课程资料。

重置演示数据时，删除业务表和检查点表中的数据即可，两者要一起清空。

字段类型约定：ID 使用 `uuid` 类型，由应用程序生成；时间使用带时区的 `timestamptz`；题目选项、作答、判分结果和草稿使用 `jsonb`。

### 8.5 教学版组卷

v2 用一道单空题替换一道单选。题干用三个下划线标记一个空。答案和草稿均为题号到字符串的映射，单空限 64 字符单行，交卷比较时仅去首尾空白。前导零、大小写和内部字符保持原样。交卷前不读取或返回标准答案及解析。

v2 正常卷按已讲数取 3、4、5、5、5 题，其中判断题依次为 1、1、2、2、2 道。讲段顺序来自课程，最新讲段必考。生成和校验共用 paper_types，题干代码仅做静态检查。预置降级和已保存旧卷保留原题量。公开题面按 9.1 白名单输出。

## 9. 接口设计

所有接口以 `/api` 开头，返回 JSON。出错时返回统一格式：

```json
{"error": {"code": "stage_not_allowed", "message": "当前阶段不能执行该操作"}}
```

| 方法与路径 | 作用 | 成功返回 | 主要错误码 |
| --- | --- | --- | --- |
| `POST /api/auth/login` | 登录，设置 Cookie | 204 | `invalid_credentials` |
| `POST /api/auth/logout` | 退出登录 | 204 | |
| `GET /api/auth/me` | 当前登录用户 | 用户信息 | `unauthenticated` |
| `GET /api/courses` | 课程列表 | 课程卡片信息 | |
| `POST /api/courses/{course_id}/sessions` | 开课并启动第一讲段 | 201，课堂 ID | `active_session_exists` |
| `GET /api/courses/{course_id}/sessions/current` | 未结束的课堂 | 课堂 ID，或空 | |
| `GET /api/sessions/{id}` | 课堂完整状态 | 见 9.1 | `forbidden` |
| `POST /api/sessions/{id}/actions` | 提交动作 | 202，操作 ID | `stage_not_allowed`、`operation_in_progress` |
| `GET /api/sessions/{id}/events` | 事件流 | `text/event-stream` | `forbidden` |
| `POST /api/sessions/{id}/lectures/{message_id}/practice` | 本人课堂随堂练习，返回该讲全部记录 | 200 | `stage_not_allowed`、`practice_failed` |
| `PUT /api/sessions/{id}/draft` | 保存未提交的作答 | 204 | `stage_not_allowed` |
| `POST /api/sessions/{id}/end` | 结束课堂 | 204 | `stage_not_allowed` |
| `GET /api/chunks/{chunk_id}` | 引用的原文 | 资料名称、位置、正文 | `forbidden` |
| `POST /api/sessions/{id}/lectures/{message_id}/audio` | 按需生成或复用 | 200 | `forbidden`、`audio_failed` |
| `GET /api/sessions/{id}/lectures/{message_id}/audio` | 读取 MP3 | 200 / 206 | `forbidden`、`audio_missing` |

### 9.1 课堂完整状态

`GET /api/sessions/{id}` 是页面刷新后恢复内容的依据。

```json
{
  "session": {"id": "s1", "course_title": "Python 列表与字典入门",
              "version_id": "v1", "display_stage": "答题中", "status": "active"},
  "operation": {"id": "op7", "action": "submit", "status": "running"},
  "messages": [{"id": "m3", "seq": 3, "role": "examiner", "content": "测验已生成",
                "origin": "model", "citations": []}],
  "progress": {"next_segment": 2, "total_segments": 5, "taught_kps": ["kp1"]},
  "quiz": {"id": "qz1", "origin": "model",
           "questions": [{"id": "qq1", "seq": 1, "type": "single_choice", "stem": "…",
                          "options": [{"id": "A", "text": "…"}], "kp_id": "kp1"}]},
  "submission": null,
  "draft_answers": {"qq1": "A"}
}
```

`display_stage` 的取值与 PRD 的阶段名称一一对应。`quiz.questions` 只在 `submission` 不为空时附带 `answer` 和 `explanation`。

### 9.2 提交动作

请求体：

```json
{"action": "ask", "text": "为什么下标从 0 开始？", "request_id": "c0f1…"}
```

同一个请求重复发送时返回同样的结果，不会重复执行。

### 9.3 保存草稿与结束课堂

- 草稿接口只在 `QUIZZING` 阶段可用，把作答写入 `classroom_sessions.draft_answers`，用于刷新后恢复已选答案。判分以交卷请求里的作答为准。
- 4.5.2 将讲义正文和末尾思考题分开展示，原文保持不变。仅在 AWAITING_ACTION 暂停点接受 answer、hint、explain，按讲义和 request_id 去重。服务端使用所属讲义生成讲师提示词，仅作答传 text，最多 1500 字符。代码仅按文本处理。
- 迁移 f452b34a0d02 新增 classroom_messages.practice 可空 JSONB，存储已完成的请求与反馈。单 worker 在课堂锁内等待讲师，模型调用期间释放数据库连接。异常返回 503，原请求可重试。该接口不发送 SSE，不改变检查点、对话摘要或测验数据。
- POST /api/sessions/{id}/quizzes/{quiz_id}/return 校验课堂归属、空闲状态及本人提交。通过 aupdate_state 沿 lecture 的出边恢复 await_action，不调用讲师，清除本轮判分字段，保留 returned_quiz_id。记录 returned_at 后释放当前卷位置。已返回的旧卷请求不影响新卷。
- 详情 history 按交卷顺序提供分数与试卷 ID。GET /api/sessions/{id}/quizzes/{quiz_id} 只读取该课堂本人已交卷的题面和判分。当前卷与历史分离。草稿与交卷携带 quiz_id，第一轮兼容旧客户端，后续轮次强制核对。
- 有成绩后可在 REVIEW 或返回后的等待动作阶段结束。不得在新卷答题中结束。写入 ended 和结束时间，不推进状态图。

## 10. 身份与权限

| 项目 | 做法 |
| --- | --- |
| 密码存储 | `hashlib.pbkdf2_hmac`，SHA-256，迭代 10 万次以上，每个账号独立的盐 |
| 登录会话 | 32 字节随机串作为会话 ID，保存在 `login_sessions`，有效期 24 小时 |
| Cookie | 名称为 `askwise_session`，设置 `HttpOnly`、`SameSite=Lax`、`Path=/`；HTTPS 部署时加 `Secure` |
| 权限校验 | FastAPI 依赖项读取 Cookie，查出用户；再按课堂记录的 `user_id` 校验归属 |
| 写接口防护 | 校验请求头中的 `Origin` 与配置的站点地址一致 |
| `thread_id` | 等于课堂 ID，只由服务端从已授权的课堂记录中取得，不接受页面传入 |
| 检索范围 | `course_id` 和 `version_id` 从课堂记录读取，不由页面传入 |
| 引用查询 | 先校验该分块属于该课堂绑定的资料版本，再返回原文 |
| 答案保密 | 组装返回数据时，未交卷的题目不读取 `answer` 和 `explanation` 字段 |

## 11. 模型调用

```python
from langchain_deepseek import ChatDeepSeek

llm = ChatDeepSeek(
    model="deepseek-flash",
    api_key=settings.deepseek_api_key,
    request_timeout=30,
    max_retries=1,
    extra_body={"thinking": {"type": "disabled"}},
)
```

| 项目 | 取值 |
| --- | --- |
| 思考模式 | 关闭。无效参数不会报错，所以冒烟测试要检查返回内容里没有思考内容 |
| 出题调用 | 设置 JSON 输出格式，提示词中必须出现「json」字样 |
| 超时 | 30 秒 |
| 重试 | 1 次 |
| 用量记录 | 每次调用结束后读取返回消息中的用量信息，写入日志 |

流式输出的发送方式：在节点中取得事件写入器，把增量文字作为自定义事件发出。

```python
from langgraph.config import get_stream_writer

writer = get_stream_writer()
writer({"event": "msg_delta", "message_id": "...", "text": "…"})
```

## 12. 降级与错误处理

| 故障 | 检测方式 | 处理 | 学生看到 |
| --- | --- | --- | --- |
| 模型超时 | 请求超过 30 秒 | 重试一次，仍失败则降级 | 讲师用预置讲义，助教提示稍后再试，出题用预置题 |
| 模型返回格式错误 | Pydantic 校验失败 | 重试一次，仍失败则降级 | 同上 |
| 引用标记越界 | 序号大于片段数量 | 删除该标记 | 无感知 |
| 检索无结果 | 距离阈值内没有分块 | 助教返回「依据不足」的固定回复和相关讲义引用 | 依据不足提示 |
| 知识点不属于已讲范围 | 校验规则 2 | 该批题目视为不合格 | 无感知，进入重试或降级 |
| 未预期的异常 | 执行图时抛出 | 记录日志，操作标记为失败，课堂停在原阶段 | 「操作失败，请重试」 |
| 重复的动作请求 | 操作记录已存在 | 返回已有结果 | 无感知 |

错误码统一放在 `core/errors.py`，每个错误码对应一个 HTTP 状态码和一句中文提示。

## 13. 配置项

`.env.example` 包含以下配置项，不含真实密钥：

| 配置项 | 说明 |
| --- | --- |
| `DEEPSEEK_API_KEY` | 聊天模型密钥 |
| `DASHSCOPE_API_KEY` | Embedding 和语音合成密钥 |
| `DASHSCOPE_WORKSPACE_ID` | 阿里云业务空间 ID，用于拼接接口地址 |
| `DATABASE_URL` | PostgreSQL 连接地址。SQLAlchemy 使用 `postgresql+psycopg://` 开头的写法，检查点保存器使用同一地址去掉 `+psycopg` 后的写法 |
| `CHAT_MODEL` | 默认 `deepseek-flash` |
| `EMBEDDING_MODEL` | 默认 `qwen3.7-text-embedding-flash` |
| `TTS_MODEL` | 默认 `qwen-audio-3.0-tts-flash` |
| `TTS_VOICE` | 默认 `longanfengyue`（龙安风悦），留空使用默认值 |
| `SITE_ORIGIN` | 站点地址，用于写接口的同源校验 |
| `SESSION_TTL_HOURS` | 登录状态有效期，默认 24 |
| `DATA_DIR` | 数据目录，默认 `data`，存放向量索引和音频 |
| `TEST_DATABASE_URL` | 测试使用的数据库地址，与正式数据分开 |

## 14. 日志

使用标准库的日志模块，每条日志输出一行 JSON。

| 字段 | 说明 |
| --- | --- |
| `ts`、`level`、`event` | 时间、级别、事件名称 |
| `session_id`、`operation_id`、`node` | 定位到具体课堂、操作和节点 |
| `duration_ms` | 耗时 |
| `tokens_in`、`tokens_out` | 模型用量 |
| `tool`、`hit_count`、`max_score` | 检索工具的调用情况 |
| `error_code`、`error_message` | 失败原因 |

服务启动时向 data/logs/events.jsonl 追加 UTF-8 JSON，每行一个事件。只输出白名单字段，error_message 使用固定文案。原始问题、材料、答案、SQL、连接参数、Cookie 和异常原文均不写入。

| 事件 | 记录口径 |
| --- | --- |
| operation_accepted、operation_start、operation_end | 后台受理、实际执行、终态。重复请求命中 idempotent_hit，沿用原操作 ID。重启时为残留 running 补记 server_restart，耗时未知。 |
| stage_change | from_stage 与 to_stage 记录持久阶段变化。同阶段追问、续讲使用 action 区分。 |
| db_write | 业务 Session 按 DML 记录表、动作、影响行数和语句耗时，提交后确认，回滚标记失败。检查点按保存器调用记录，批量写入只记一次。 |
| model_call、retrieval | 每次尝试独立记用量和耗时。流式 first_token_ms 从该次调用开始计到首个非空文本块。 |
| fallback、summary_failed | role、error_code、fallback_to 和 retry_count 区分模型降级、检索不足与沿用旧摘要。 |

课堂操作按 session_id、operation_id 关联。随堂练习、草稿、返回和结束按请求分配服务端跟踪 ID。认证、启动批处理可无课堂 ID。操作用时与浏览器可见用时分别统计，见[4.6 验收记录](每日开发阶段手册/day04/任务4.6-补全日志.md)。

## 15. 测试方案

测试不依赖云端密钥，模型用模拟实现，检索用固定的分块。测试连接单独的 PostgreSQL 测试数据库，每个测试开始前清空业务表和检查点表，不使用正式数据的数据库。

| 层级 | 内容 | 对应验收用例 |
| --- | --- | --- |
| 单元测试 | 出题校验的 5 条规则、引用标记解析、判分计算、密码散列 | AC-03、AC-09 |
| 状态图测试 | 用模拟模型依次驱动提问、继续讲解、出题、交卷 | AC-01 |
| 恢复测试 | 在两个中断点重新加载检查点后续课 | AC-05、AC-06 |
| 幂等测试 | 重复执行保存题目和保存提交节点，数据库中只有一条记录 | AC-07 |
| 接口测试 | 跨账号访问被拒绝、交卷前返回内容不含答案、草稿只在答题阶段可用 | AC-08、AC-09 |
| 降级测试 | 模拟超时、检索无结果、格式错误 | AC-10 |
| 语音测试（P1） | 语音失败时正文接口正常 | AC-12 |

模拟模型的做法：继承 LangChain 的聊天模型基类，按预设脚本返回内容，可以指定在某一次调用时超时或返回错误格式。

持续集成在每次提交时启动一个 PostgreSQL 服务，执行 `uv sync` 安装锁文件中的依赖并运行全部测试，不需要任何密钥。

## 16. 前端设计

| 页面 | 路由 | 调用的接口 |
| --- | --- | --- |
| 登录页 | `/login` | 登录 |
| 课堂入口页 | `/` | 课程列表、开课、查询未结束的课堂 |
| 课堂页 | `/sessions/:id` | 课堂完整状态、提交动作、事件流、草稿、结束课堂、引用原文 |

课堂页的处理逻辑：

1. 进入页面时读取课堂完整状态并渲染。
2. 有正在运行的操作时连接事件流。
3. 学生点击按钮后先提交动作，收到 202 后连接事件流。
4. 收到 `msg_delta` 时追加文字；收到 `stage` 且操作状态为完成时关闭连接并重新读取完整状态。
5. 收到 `stage` 且操作状态为失败时显示重试按钮，重试时使用新的请求 ID。
6. 连接断开时重新读取完整状态；如果仍有操作在运行，重新连接事件流。

开发环境在 Vite 中配置代理，把 `/api` 转发到后端，这样页面和接口同源。

## 17. 语音合成（P1）

在核心验收通过后接入。

1. 点击播放才 POST，准备好后 GET。两者都校验登录、课堂归属和讲师消息，不接收待朗读文本。POST 另校验 Origin。
2. 后端从数据库取讲义，去掉思考题、代码块和引用编号，保留行内变量及下标，调用百炼的非实时语音合成接口，模型为 `qwen-audio-3.0-tts-flash`，格式为 `mp3`。
3. 请求参数包括 `model` 和 `input`，`input` 中包含 `text`、`voice`、`format`。接口地址由业务空间 ID 拼接，鉴权使用 `Bearer` 加密钥。按[百炼 HTTP 接口](https://help.aliyun.com/zh/model-studio/qwen-audio-tts-http-api)请求北京业务空间。下载仅接受北京 OSS 主机，强制 HTTPS、禁重定向且不转发密钥。
4. 单 worker 按消息合并并发请求。按消息 ID、正文、模型与音色缓存，原子写入 `DATA_DIR/audio/`。迁移 f453b34a0d03 为 `classroom_messages` 新增 `audio_status` 字段，取值为 `none`、`pending`、`ready`、`failed`。
5. 合成与下载限时 45 秒，失败记为 failed。播放失败仅提示重试，保留服务端缓存。正文和课堂进度独立。
6. tts 事件记录输入长度、返回的计费字符数、耗时和状态，失败仅保留错误类型及固定文案。禁止记录正文、密钥和签名链接。

## 18. 与开发计划的对应

| 工作日 | 本文对应内容 |
| --- | --- |
| 第 1 天 | 目录结构、配置项、数据库初始化、第 3 节状态、第 4 节状态图，用模拟模型跑通 |
| 第 2 天 | 第 7 节检索、第 5 节讲师和助教的提示词、第 11 节模型调用 |
| 第 3 天 | 出题校验、保存题目、保存提交、第 8 节数据库、第 10 节权限 |
| 第 4 天 | 第 9 节接口、第 6 节事件推送、第 16 节前端、第 14 节日志 |
| 第 5 天 | 第 15 节测试、持续集成、演示材料；之后做第 17 节语音 |

## 19. 与 PRD 的对应关系

| PRD 验收用例 | 实现位置 | 测试 |
| --- | --- | --- |
| AC-01 课堂闭环 | 第 4 节状态图 | 状态图测试 |
| AC-02 答疑质量 | 助教提示词、检索过滤 | 固定追问评估脚本 |
| AC-03 出题质量 | 出题校验规则、检索限定已讲知识点 | 单元测试加抽检 |
| AC-04 引用质量 | 引用标记解析、`message_citations` | 抽检表 |
| AC-05、AC-06 续课 | 检查点、草稿接口 | 恢复测试 |
| AC-07 幂等 | 保存提交节点、`submissions` 唯一约束 | 幂等测试 |
| AC-08 隔离 | 课堂归属校验 | 接口测试 |
| AC-09 答案保密 | 课堂完整状态的组装逻辑 | 接口测试 |
| AC-10 异常路径 | 第 12 节降级 | 降级测试 |
| AC-11 可复现 | 入库脚本、锁文件、启动说明 | 手动验证 |
| AC-12 语音 | 第 17 节 | 语音测试 |

## 20. 待确认事项

以下做法是大纲和 PRD 没有明确规定、本文做出的选择，开发前请确认。

| 事项 | 本文的做法 | 影响 |
| --- | --- | --- |
| 检索由谁发起 | 由节点在调用模型前固定检索一次，不交给模型决定 | 延迟和费用可预测；模型自主调用工具的能力留到后续迭代 |
| 助教的摘要更新 | 回答之后追加一次不流式的小调用 | 回答显示后多等约 2 秒才能继续操作 |
| 处理中的阶段 | 不写入检查点，由运行中的操作推导 | 检查点只在中断点变化，逻辑简单 |
| 业务表与检查点表 | 保存在同一个 PostgreSQL 数据库，各自管理表结构 | 只需要维护一个数据库；重置演示数据时两者一起清空 |
| 数据库驱动 | 业务表和检查点都使用 psycopg | 只需要安装一种驱动 |
| 草稿作答 | 新增草稿接口 | PRD 没有写这个接口，它是 AC-06「已选答案保留」的实现方式 |
| 结束课堂 | 走普通接口，不经过状态图 | 结束后状态图不再被调用 |
| 生成中断时的表现 | 页面断开后，后端继续生成到下一个中断点 | PRD 中「继续生成」按钮只在操作失败时出现 |
| 语音参数 | 音色和接口地址以百炼文档为准 | 见[系统音色](https://help.aliyun.com/zh/model-studio/qwen-audio-tts-voice-list) |

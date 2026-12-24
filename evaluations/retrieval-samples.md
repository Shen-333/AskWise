# 任务 2.2 · 示范课检索实测

2026-12-16 使用课程 python-list-dict 的 v1 资料，Chroma 集合 course_chunks 共 10 个分块。四条文本一次批量生成 1024 维百炼向量，重复问题复用同一个向量。每次最多取 4 条，保留余弦距离 ≤ 0.5 的结果。下表列出数据库分块 UUID 前八位和距离。

| 问题 | 允许范围 | 命中结果（由近到远） |
| --- | --- | --- |
| 索引从几开始 | 全部 | kp1 · 14638a8d · 0.48108 |
| 索引从几开始 | kp3、kp4 | 无 |
| 今天天气怎么样 | 全部 | 无，最近候选距离 0.61980 |
| 列表的创建与索引 | kp1 | 14638a8d · 0.45830，c00b132c · 0.46905 |
| 怎样把元素放在第二个位置 | 全部 | kp2 · 6ffb76ef · 0.35891，kp1 · c00b132c · 0.43621，kp1 · 14638a8d · 0.44196，kp2 · a876f4ec · 0.44845 |

## 本地复查

从 backend 目录运行以下 Python 片段会调用已配置的百炼向量服务。离线验证用 `uv run --locked python -m pytest tests/test_retriever.py -q`。

```python
from pathlib import Path
from app.rag.ingest import load_course
from app.rag.retriever import retrieve

data = load_course(Path("../courses/python-list-dict"))
scope = [p.id for p in data.course.knowledge_points]
for hit in retrieve("索引从几开始", data.course_id, data.version_id, scope):
    print(hit.chunk_id, hit.heading_path, hit.distance, hit.content)
```

## 后续接入

讲师调用 await aretrieve，限定当前知识点并传 top_k=3。助教传 top_k=4。输入知识点可用教材编码或数据库 UUID，返回的 kp_id 和 chunk_id 为数据库 UUID 字符串。按返回顺序编号引用。空结果与服务异常分开处理。天气问题本次只测试原始问句，任务 2.5 拼接讲段标题后需复测。

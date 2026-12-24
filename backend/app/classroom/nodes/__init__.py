"""课堂状态图的八个节点。"""

from app.classroom.nodes.quiz import (
    grade,
    make_generate_quiz_node,
    save_quiz,
    save_submission,
)
from app.classroom.nodes.teaching import make_answer_node, make_lecture_node
from app.classroom.nodes.waiting import await_action, await_submission

__all__ = [
    "await_action",
    "await_submission",
    "grade",
    "make_answer_node",
    "make_generate_quiz_node",
    "make_lecture_node",
    "save_quiz",
    "save_submission",
]

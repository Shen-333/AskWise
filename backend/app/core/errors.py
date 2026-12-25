"""API 错误码与公开提示。"""

from fastapi.responses import JSONResponse

ERRORS = {
    "audio_failed": (503, "语音生成失败，请重试"),
    "audio_missing": (404, "音频尚未就绪，请重试"),
    "practice_failed": (503, "讲师暂时无法反馈，请稍后重试"),
    "stage_not_allowed": (409, "当前阶段不允许此操作"),
    "operation_in_progress": (409, "课堂正在处理中，请稍后再试"),
    "course_not_found": (404, "课程不存在或尚未发布"),
    "active_session_exists": (409, "已有未结束的课堂，请继续学习"),
    "invalid_credentials": (401, "账号或密码错误"),
    "unauthenticated": (401, "请先登录"),
    "forbidden": (403, "无权访问该课堂"),
    "invalid_origin": (403, "请求来源不可信"),
    "invalid_request": (422, "请求参数有误"),
}


class ApiError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def error_response(code: str) -> JSONResponse:
    status, message = ERRORS[code]
    return JSONResponse(
        {"error": {"code": code, "message": message}}, status_code=status
    )

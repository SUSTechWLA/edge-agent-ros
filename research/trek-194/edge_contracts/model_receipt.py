"""SDD-116 / SDD-158. Non-streaming Ollama receipt checks, independent of routing."""

VERSION = "1.1.0"
# The Adapter received a terminal upstream response. Retrying is not a network repair.
RECEIPT_CODES = frozenset({
    "ollama_invalid", "ollama_error", "ollama_incomplete", "ollama_model_mismatch",
    "llamacpp_model_mismatch", "llamacpp_incomplete", "llamacpp_reply_invalid",
    "llamacpp_empty_reply", "llamacpp_reply_too_large", "llamacpp_schema_mismatch",
})
CORRELATION_HEADERS = (
    ("task_id", "X-Edge-Task-Id"),
    ("trace_id", "X-Edge-Trace-Id"),
    ("operation_id", "X-Edge-Operation-Id"),
    ("request_id", "X-Edge-Request-Id"),
    ("call_id", "X-Edge-Call-Id"),
    ("parent_event_id", "X-Edge-Parent-Event-Id"),
    ("attempt_id", "X-Edge-Attempt-Id"),
)


class ModelReceiptError(ValueError):
    """A stable reason and a safe message, never the upstream error or model output."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _tag(name: str) -> str:
    # Registry ports and namespaces are part of the identity. Add only the default leaf tag.
    leaf = name.rsplit("/", 1)[-1]
    return name if ":" in leaf or "@" in leaf else name + ":latest"


def validate_ollama_receipt(reply, requested_model: str, *, require_done=False, require_model=False,
                            require_stop=False) -> None:
    """Validate against the name sent on this hop. Missing legacy fields are opt-in strict."""
    if not isinstance(reply, dict):
        raise ModelReceiptError("planner.ollama_invalid", "模型服务回执格式无效。")
    if reply.get("error") not in (None, ""):
        raise ModelReceiptError("planner.ollama_error", "模型服务报告错误，未采纳本次提案。")
    if ((require_done or "done" in reply) and reply.get("done") is not True
            or (require_stop or "done_reason" in reply) and reply.get("done_reason") != "stop"):
        raise ModelReceiptError("planner.ollama_incomplete", "模型未完整生成提案，请检查输出预算。")
    if require_model or "model" in reply:
        actual = reply.get("model")
        if (not isinstance(actual, str) or not actual.strip()
                or not isinstance(requested_model, str) or not requested_model.strip()
                or _tag(actual) != _tag(requested_model)):
            raise ModelReceiptError("planner.ollama_model_mismatch", "回执中的模型与本次请求不符，请检查模型路由。")


def ollama_chat_content(reply, requested_model: str, *, require_done=False, require_model=False,
                        require_stop=False) -> str:
    """Return the assistant text. The consumer still owns role, schema and authority checks."""
    validate_ollama_receipt(reply, requested_model, require_done=require_done, require_model=require_model,
                            require_stop=require_stop)
    message = reply.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise ModelReceiptError("planner.ollama_invalid", "模型回执缺少文本正文。")
    return message["content"]

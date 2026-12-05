"""可向用户解释的业务错误，避免把密钥或底层堆栈返回浏览器。"""


class AppError(Exception):
    def __init__(self, message: str, code: str = "invalid_request", status: int = 400):
        super().__init__(message)
        self.message, self.code, self.status = message, code, status


class ModelRequestUncertain(AppError):
    """本机缺少明确结果，重新发送前由用户核对厂商用量。"""

    message = "上次模型请求结果未确认。核对厂商用量后，可使用重新分析再次发起。"
    code = "model_request_uncertain"

    def __init__(self):
        super().__init__(self.message, self.code, 409)


class ModelInvalidOutput(AppError):
    """厂商已返回响应，但内容未通过结构校验，可受控地请求纠正。"""

    def __init__(self, detail: str):
        super().__init__(f"模型输出未通过结构校验（{detail}）。", "invalid_output", 502)


class ModelOutputTruncated(AppError):
    """厂商已明确返回长度上限，可用新修订或更小的原文重新分析。"""

    message = "模型输出达到长度上限。可拆分原文或调高默认模型的输出上限，再重新分析。"
    code = "model_output_truncated"

    def __init__(self):
        super().__init__(self.message, self.code, 502)


class RetryableModelError(AppError):
    """厂商已拒绝或确定未送达的请求，可以有限重试。"""

    def __init__(self, message: str):
        super().__init__(message, "model_error", 502)


class ConfigurationRequired(AppError):
    def __init__(self, message: str):
        super().__init__(message, "configuration_required", 409)


class BudgetExceeded(AppError):
    def __init__(self, message: str = "今日 Token 额度不足，原始资料和已完成结果已保留。"):
        super().__init__(message, "budget_exceeded", 409)

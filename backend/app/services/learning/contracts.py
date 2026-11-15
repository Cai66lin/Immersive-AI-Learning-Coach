"""现用模型、能力及凭据共享的固定错误，不承载课程流程或累计预算。"""

REASONS = {'invalid_input': '输入格式或课程范围无效', 'save_failed': '尚未确认保存，请保留输入后重试', 'scope_denied': '请求的课程不在当前学习范围', 'model_failed': '模型请求未完成，已提交作答保留', 'invalid_output': '教学内容格式异常，请查看详情', 'consent_required': '请确认模型供应商及资料发送范围后开始', 'credential_required': '请填写此地址的密钥，或确认复用已有密钥', 'credential_target_confirmation': '地址已变化，请确认是否向新地址复用密钥', 'credential_unavailable': 'Windows加密服务不可用，请检查运行环境', 'credential_unreadable': '密钥读取失败，请检查本机加密存储', 'credential_save_failed': '密钥保存失败，请重试', 'model_connection': '模型连接失败，请检查网络和接口地址', 'model_timeout': '模型请求超时，结果待确认；再次提交可能重复计费', 'model_authentication': '模型服务拒绝身份验证（HTTP 401）；请核对目标与凭据', 'model_permission': '模型服务拒绝访问（HTTP 403），请检查权限与额度', 'model_not_found': '接口或模型不存在（HTTP 404），请核对地址和模型名', 'model_request_rejected': '请求被拒绝（HTTP 400／422），请核对模型与请求参数', 'model_rate_limited': '模型服务限流或额度不足（HTTP 429），请检查后重试', 'model_provider': '模型服务异常（HTTP 5xx），请查看当前请求状态', 'model_http': '模型服务拒绝请求，请查看HTTP状态', 'model_response': '模型响应格式异常，请检查模型设置', 'model_client': '模型响应处理失败，请查看诊断详情', 'capability_required': '请在模型设置中核对上下文、输出和等待参数'}


class LearningError(ValueError):
    def __init__(self, reason="invalid_input"):
        self.reason = reason if reason in REASONS else "invalid_input"
        super().__init__(REASONS[self.reason])

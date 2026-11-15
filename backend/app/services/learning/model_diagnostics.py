"""固定失败分类，不转发SDK原文、请求头或供应商响应。"""

from .contracts import LearningError


class ModelRequestError(LearningError):
    def __init__(self, reason, http_status=None):
        super().__init__(reason)
        self.http_status = http_status if type(http_status) is int and 100 <= http_status <= 599 else None


def classify(error):
    if isinstance(error, LearningError):
        return error
    try:
        import httpx
        from openai import APIConnectionError, APIResponseValidationError, APIStatusError, APITimeoutError
        if isinstance(error, (APITimeoutError, httpx.TimeoutException)):
            return ModelRequestError('model_timeout')
        if isinstance(error, (APIConnectionError, httpx.TransportError)):
            return ModelRequestError('model_connection')
        if isinstance(error, APIStatusError):
            status = error.status_code
            reason = {401: 'model_authentication', 403: 'model_permission', 404: 'model_not_found',
                      400: 'model_request_rejected', 422: 'model_request_rejected', 429: 'model_rate_limited'}.get(status)
            return ModelRequestError(reason or ('model_provider' if 500 <= status <= 599 else 'model_http'), status)
        if isinstance(error, APIResponseValidationError):
            return ModelRequestError('model_response')
    except ImportError:
        return ModelRequestError('model_client')
    if isinstance(error, (ImportError, TypeError, AttributeError, ValueError)):
        return ModelRequestError('model_client')
    return ModelRequestError('model_failed')

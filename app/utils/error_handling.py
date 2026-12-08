import json
import random
import asyncio
import logging
import re
import httpx
import requests
from fastapi import HTTPException
from app.utils.logging import log
from app.utils.stats import api_stats_manager

logger = logging.getLogger("my_logger")


def sanitize_string(text: str) -> str:
    """
    清洗字符串，对其中可能包含的Gemini API密钥进行打码。
    它会查找所有符合Gemini API密钥格式的字符串，并将其替换为
    保留前4位和后6位的格式，例如 'AIza.....abcdef'。
    """
    # 正则表达式匹配以 "AIza" 开头，后跟35个字母、数字、下划线或短横线的字符串
    api_key_pattern = re.compile(r"(AIza[A-Za-z0-9\-_]{35})")

    def redact_key(match):
        key = match.group(1)
        # 保留前4位和后6位
        return f"{key[:4]}.....{key[-6:]}"

    return api_key_pattern.sub(redact_key, text)


def _extract_gemini_error_reason(response) -> str:
    """轻量提取 Gemini 错误详情中的 status/reason 提示，方便排查配额或地区限制。"""
    if response is None:
        return ""
    try:
        if getattr(response, "is_stream_consumed", True) is False and getattr(response, "_content", None) is None:
            return ""
        payload = response.json()
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            err = payload["error"]
            status_str = str(err.get("status") or "").strip()
            msg_str = sanitize_string(str(err.get("message") or "").strip())
            parts = [p for p in [status_str, msg_str[:160]] if p]
            return " | ".join(parts)
    except Exception:
        pass
    return ""


def handle_gemini_error(error, current_api_key) -> str:
    """
    统一处理来自Gemini的错误，并返回一个对用户友好的、清洗过的错误信息。
    """
    # 清洗完整的错误字符串
    sanitized_full_error_str = sanitize_string(str(error))
    key_for_log = f"{current_api_key[:4]}.....{current_api_key[-6:]}"

    # 同时检查 requests 和 httpx 的 HTTPError
    if isinstance(error, (requests.exceptions.HTTPError, httpx.HTTPStatusError)):
        status_code = error.response.status_code
        api_stats_manager.record_error(current_api_key, status_code)
        reason_detail = _extract_gemini_error_reason(getattr(error, "response", None))
        log_extra = {
            "key": key_for_log,
            "status_code": status_code,
            "error_message": reason_detail or sanitized_full_error_str[:160],
        }
        error_message = ""  # 初始化 error_message

        if status_code == 400:
            try:
                error_data = error.response.json()
                if "error" in error_data:
                    err_obj = error_data["error"]
                    err_code = err_obj.get("code")
                    err_status = err_obj.get("status", "")
                    if err_code == "invalid_argument" and "key" in str(err_obj.get("message", "")).lower():
                        error_message = "无效的 API 密钥"
                        log(
                            "ERROR",
                            f"{key_for_log} → 无效，可能已过期或被删除",
                            extra=log_extra,
                        )
                        return error_message

                    detail_message = sanitize_string(
                        err_obj.get("message", "Bad Request")
                    )
                    prefix = f"[{err_status}] " if err_status else ""
                    error_message = f"400 错误请求: {prefix}{detail_message}"
                    log("WARNING", error_message, extra=log_extra)
                    return error_message
                error_message = "400 错误请求：响应格式不符合预期"
                log("WARNING", error_message, extra=log_extra)
                return error_message
            except (ValueError, json.JSONDecodeError):
                error_message = "400 错误请求：响应不是有效的JSON格式"
                log("WARNING", error_message, extra=log_extra)
                return error_message

        elif status_code == 403:
            hint = f" ({reason_detail})" if reason_detail else ""
            error_message = f"权限被拒绝或地区受限{hint}"
            log(
                "ERROR",
                f"{key_for_log} → {error_message}",
                extra=log_extra,
            )
            return error_message

        elif status_code == 429:
            hint = f" ({reason_detail})" if reason_detail else ""
            error_message = f"API 密钥配额已用尽或触发速率限制{hint}"
            log("WARNING", f"{key_for_log} → {error_message}", extra=log_extra)
            return error_message

        elif status_code in (500, 502, 503, 504):
            hint = f" ({reason_detail})" if reason_detail else ""
            error_message = f"Gemini 上游临时错误({status_code}){hint}"
            log("WARNING", f"{key_for_log} → {error_message}", extra=log_extra)
            return error_message

        else:
            error_message = f"未知HTTP错误: {status_code}"
            log(
                "WARNING",
                f"{error_message} - {sanitized_full_error_str}",
                extra=log_extra,
            )
            return error_message

    elif isinstance(error, (httpx.TimeoutException, requests.exceptions.Timeout)):
        error_message = "请求超时"
        log(
            "WARNING",
            f"{error_message}: {sanitized_full_error_str}",
            extra={"key": key_for_log},
        )
        return error_message

    elif isinstance(error, (httpx.ConnectError, requests.exceptions.ConnectionError)):
        error_message = "连接错误"
        log(
            "WARNING",
            f"{error_message}: {sanitized_full_error_str}",
            extra={"key": key_for_log},
        )
        return error_message

    else:
        # 处理所有其他未知异常
        error_message = f"发生未知错误: {sanitized_full_error_str}"
        log("ERROR", error_message, extra={"key": key_for_log})
        return error_message


def translate_error(message: str) -> str:
    if "quota exceeded" in message.lower():
        return "API 密钥配额已用尽"
    if "invalid argument" in message.lower():
        return "无效参数"
    if "internal server error" in message.lower():
        return "服务器内部错误"
    if "service unavailable" in message.lower():
        return "服务不可用"
    return message


async def handle_api_error(
    e: Exception,
    api_key: str,
    key_manager,
    request_type: str,
    model: str,
    retry_count: int = 0,
):
    """统一处理API错误"""

    # 同时检查 requests 和 httpx 的 HTTPError
    if isinstance(e, (requests.exceptions.HTTPError, httpx.HTTPStatusError)):
        status_code = e.response.status_code
        # 对 500/502/503/504 临时上游错误实现带抖动退避重试，最多重试 3 次
        if retry_count < 3 and status_code in (500, 502, 503, 504):
            error_detail = handle_gemini_error(e, api_key)
            jitter = random.uniform(1.0, 5.0)
            wait_time = round(min(0.5 * (2**retry_count), 8.0) + jitter, 2)
            log(
                "warning",
                f"{error_detail}，附加抖动 {jitter:.2f}s，共等待 {wait_time:.2f}s 后重试 ({retry_count + 1}/3)",
                extra={
                    "key": api_key[:8],
                    "request_type": request_type,
                    "model": model,
                    "status_code": int(status_code),
                    "error_message": error_detail,
                },
            )
            await asyncio.sleep(wait_time)
            return {"remove_cache": False, "error": error_detail}

        elif status_code == 429:
            error_detail = handle_gemini_error(e, api_key)
            if key_manager and hasattr(key_manager, "cooldown_key"):
                key_manager.cooldown_key(api_key, duration=45.0, reason="429_quota_or_rate")
            return {
                "remove_cache": False,
                "error": error_detail,
                "should_switch_key": True,
            }

        elif status_code == 403:
            error_detail = handle_gemini_error(e, api_key)
            if key_manager and hasattr(key_manager, "cooldown_key"):
                key_manager.cooldown_key(api_key, duration=120.0, reason="403_permission_or_region")
            return {
                "remove_cache": True,
                "error": error_detail,
                "should_switch_key": True,
            }

        else:
            error_detail = handle_gemini_error(e, api_key)
            raise HTTPException(
                status_code=int(status_code),
                detail=f"Gemini API 错误({status_code}): {error_detail}",
            )

    # 对于其他错误，返回切换密钥的信号，并输出错误信息到日志中
    error_detail = handle_gemini_error(e, api_key)
    return {"should_switch_key": True, "error": error_detail, "remove_cache": True}

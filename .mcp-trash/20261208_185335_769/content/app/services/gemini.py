import json
import os
import threading
import time
from collections import OrderedDict
from app.models.schemas import ChatCompletionRequest
from dataclasses import dataclass
from typing import Optional, Dict, Any, List, Union
import httpx
import secrets
import string
import app.config.settings as settings

from app.utils.error_handling import sanitize_string
from app.utils.logging import log

_THOUGHT_SIGNATURE_CACHE: "OrderedDict[str, str]" = OrderedDict()
_THOUGHT_SIGNATURE_CACHE_MAX = 1000
_THOUGHT_SIGNATURE_LOCK = threading.Lock()
_DUMMY_THOUGHT_SIGNATURE = "skip_thought_signature_validator"


def _normalize_args_key(args: Any) -> str:
    if isinstance(args, dict):
        return json.dumps(args, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if isinstance(args, str):
        try:
            parsed = json.loads(args) if args.strip() else {}
            if isinstance(parsed, dict):
                return json.dumps(parsed, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        except (json.JSONDecodeError, TypeError):
            pass
        return args.strip()
    if args is None:
        return "{}"
    return json.dumps(args, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def cache_thought_signature(
    tool_call_id: Optional[str],
    function_name: Optional[str],
    args: Any,
    signature: Optional[str],
) -> None:
    """使用 OrderedDict (上限1000) 轻量缓存 tool_call 对应的 thoughtSignature。"""
    if not signature:
        return
    keys = []
    if tool_call_id:
        keys.append(f"id:{tool_call_id}")
    if function_name:
        keys.append(f"fn:{function_name}:{_normalize_args_key(args)}")
    if not keys:
        return
    with _THOUGHT_SIGNATURE_LOCK:
        for k in keys:
            _THOUGHT_SIGNATURE_CACHE[k] = signature
            _THOUGHT_SIGNATURE_CACHE.move_to_end(k)
        while len(_THOUGHT_SIGNATURE_CACHE) > _THOUGHT_SIGNATURE_CACHE_MAX:
            _THOUGHT_SIGNATURE_CACHE.popitem(last=False)


def get_cached_thought_signature(
    tool_call_id: Optional[str],
    function_name: Optional[str],
    args: Any,
) -> Optional[str]:
    """按 tool_call.id 或 (function_name, 标准化参数) 从内存缓存查询 thoughtSignature。"""
    candidates = []
    if tool_call_id:
        candidates.append(f"id:{tool_call_id}")
    if function_name:
        candidates.append(f"fn:{function_name}:{_normalize_args_key(args)}")
    if not candidates:
        return None
    with _THOUGHT_SIGNATURE_LOCK:
        for k in candidates:
            if k in _THOUGHT_SIGNATURE_CACHE:
                _THOUGHT_SIGNATURE_CACHE.move_to_end(k)
                return _THOUGHT_SIGNATURE_CACHE[k]
    return None


def generate_secure_random_string(length):
    all_characters = string.ascii_letters + string.digits
    secure_random_string = "".join(
        secrets.choice(all_characters) for _ in range(length)
    )
    return secure_random_string


@dataclass
class GeneratedText:
    text: str
    finish_reason: Optional[str] = None


class GeminiResponseWrapper:
    def __init__(self, data: Dict[Any, Any]):
        self._data = data
        self._text = self._extract_text()
        self._finish_reason = self._extract_finish_reason()
        self._prompt_token_count = self._extract_prompt_token_count()
        self._candidates_token_count = self._extract_candidates_token_count()
        self._total_token_count = self._extract_total_token_count()
        self._thoughts = self._extract_thoughts()
        self._function_call = self._extract_function_call()
        self._json_dumps = json.dumps(self._data, indent=4, ensure_ascii=False)
        self._model = "gemini"

    def _extract_thoughts(self) -> Optional[str]:
        try:
            thoughts = []
            for part in self._data["candidates"][0]["content"]["parts"]:
                if part.get("thought"):
                    thoughts.append(part.get("text", ""))
            return "".join(thoughts) if thoughts else None
        except (KeyError, IndexError):
            return None

    def _extract_text(self) -> str:
        try:
            text = ""
            for part in self._data["candidates"][0]["content"]["parts"]:
                if not part.get("thought") and "text" in part:
                    text += part["text"]
            return text
        except (KeyError, IndexError):
            return ""

    def _extract_function_call(self) -> Optional[List[Dict[str, Any]]]:
        try:
            parts = (
                self._data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [])
            )
            # 提取所有包含 'functionCall' 的 part，并保留同级的 thoughtSignature
            function_calls = []
            for part in parts:
                if isinstance(part, dict) and "functionCall" in part and isinstance(part["functionCall"], dict):
                    fc = dict(part["functionCall"])
                    thought_sig = part.get("thoughtSignature") or part.get("thought_signature")
                    if thought_sig:
                        fc["_thought_signature"] = thought_sig
                    function_calls.append(fc)
            # 如果列表不为空，则返回列表；否则返回 None
            return function_calls if function_calls else None
        except (KeyError, IndexError, TypeError):
            return None

    def _extract_finish_reason(self) -> Optional[str]:
        try:
            return self._data["candidates"][0].get("finishReason")
        except (KeyError, IndexError):
            return None

    def _extract_prompt_token_count(self) -> Optional[int]:
        try:
            return self._data["usageMetadata"].get("promptTokenCount")
        except KeyError:
            return None

    def _extract_candidates_token_count(self) -> Optional[int]:
        try:
            return self._data["usageMetadata"].get("candidatesTokenCount")
        except KeyError:
            return None

    def _extract_total_token_count(self) -> Optional[int]:
        try:
            return self._data["usageMetadata"].get("totalTokenCount")
        except KeyError:
            return None

    def set_model(self, model) -> Optional[str]:
        self._model = model

    @property
    def data(self) -> Dict[Any, Any]:
        return self._data

    @property
    def text(self) -> str:
        return self._text

    @property
    def finish_reason(self) -> Optional[str]:
        return self._finish_reason

    @property
    def prompt_token_count(self) -> Optional[int]:
        return self._prompt_token_count

    @property
    def candidates_token_count(self) -> Optional[int]:
        return self._candidates_token_count

    @property
    def total_token_count(self) -> Optional[int]:
        return self._total_token_count

    @property
    def thoughts(self) -> Optional[str]:
        return self._thoughts

    @property
    def json_dumps(self) -> str:
        return self._json_dumps

    @property
    def model(self) -> str:
        return self._model

    @property
    def function_call(self) -> Optional[List[Dict[str, Any]]]:
        return self._function_call


class GeminiClient:
    AVAILABLE_MODELS = []
    extra_models_str = os.environ.get("EXTRA_MODELS", "")
    EXTRA_MODELS = [
        model.strip() for model in extra_models_str.split(",") if model.strip()
    ]

    def __init__(self, api_key: str):
        self.api_key = api_key

    # 判断是否为支持思考模式的模型（基于可配置的前缀/包含/排除规则）
    @staticmethod
    def _is_thinking_model(model: str) -> bool:
        m = (model or "").strip().lower()
        if not m:
            return False

        rules = getattr(settings, "THINKING_MODEL_RULES", None) or {}
        exclude_terms = [
            str(x).strip().lower()
            for x in rules.get("exclude", [])
            if str(x).strip()
        ]
        if any(term in m for term in exclude_terms):
            return False

        prefixes = [
            str(x).strip().lower()
            for x in rules.get("prefixes", [])
            if str(x).strip()
        ]
        if any(m.startswith(prefix) for prefix in prefixes):
            return True

        contains_terms = [
            str(x).strip().lower()
            for x in rules.get("contains", [])
            if str(x).strip()
        ]
        return any(term in m for term in contains_terms)

    # 请求参数处理
    def _convert_request_data(
        self, request, contents, safety_settings, system_instruction
    ):
        model = request.model
        format_type = getattr(request, "format_type", None)
        if format_type and (format_type == "gemini"):
            api_version = "v1alpha" if "thinking-exp" in model else "v1beta"
            if request.payload:
                # 将 Pydantic 模型转换为字典, 假设 Pydantic V2+
                data = request.payload.model_dump(exclude_none=True)
                model_lower = (model or "").strip().lower()
                if "flash-lite" in model_lower and "gemini-3" in model_lower:
                    gen_cfg = data.get("generationConfig")
                    if isinstance(gen_cfg, dict):
                        gen_cfg = dict(gen_cfg)
                        gen_cfg.pop("thinkingConfig", None)
                        max_out = gen_cfg.get("maxOutputTokens")
                        if isinstance(max_out, int) and max_out > 8192:
                            gen_cfg["maxOutputTokens"] = 8192
                        data["generationConfig"] = gen_cfg
        else:
            api_version, data = self._convert_openAI_request(
                request, contents, safety_settings, system_instruction
            )

        # 联网模式
        if settings.search["search_mode"] and model.endswith("-search"):
            log(
                "INFO",
                "开启联网搜索模式",
                extra={"key": self.api_key[:8], "model": model},
            )

            data.setdefault("tools", []).append({"google_search": {}})
            model = model.removesuffix("-search")

        return api_version, model, data

    def _convert_openAI_request(
        self,
        request: ChatCompletionRequest,
        contents,
        safety_settings,
        system_instruction,
    ):
        max_tokens = (
            request.max_completion_tokens
            if getattr(request, "max_completion_tokens", None) is not None
            else request.max_tokens
        )
        config_params = {
            "temperature": request.temperature,
            "maxOutputTokens": max_tokens,
            "topP": request.top_p,
            "topK": request.top_k,
            "stopSequences": request.stop
            if isinstance(request.stop, list)
            else [request.stop]
            if request.stop is not None
            else None,
            "candidateCount": request.n,
        }

        # 兼容 OpenAI response_format (json_object / json_schema)
        response_format = getattr(request, "response_format", None)
        if isinstance(response_format, dict):
            fmt_type = response_format.get("type")
            if fmt_type == "json_object":
                config_params["responseMimeType"] = "application/json"
            elif fmt_type == "json_schema":
                config_params["responseMimeType"] = "application/json"
                schema = response_format.get("json_schema", {}).get("schema")
                if isinstance(schema, dict):
                    config_params["responseSchema"] = schema

        # 智能构建 thinkingConfig：仅对思考模型或显式请求思考参数时生效，避免非思考模型报 400
        thinking_config = {}
        model_lower = (request.model or "").strip().lower()
        is_lite_flash_model = "flash-lite" in model_lower and "gemini-3" in model_lower
        is_thinking_model = self._is_thinking_model(request.model) and not is_lite_flash_model
        reasoning_effort = getattr(request, "reasoning_effort", None)
        raw_effort_map = getattr(settings, "REASONING_EFFORT_BUDGET_MAP", None) or {}
        effort_budget_map = {
            str(k).strip().lower(): v
            for k, v in raw_effort_map.items()
            if str(k).strip()
        }

        if settings.ENABLE_THINKING and (
            is_thinking_model
            or request.thinking_budget is not None
            or reasoning_effort is not None
        ):
            if reasoning_effort is not None:
                effort_key = str(reasoning_effort).lower()
                if effort_key in effort_budget_map:
                    thinking_config["thinkingBudget"] = effort_budget_map[effort_key]
            elif request.thinking_budget is not None:
                thinking_config["thinkingBudget"] = request.thinking_budget

            # 当思考未显式关闭且预算不为 0 时，开启思考内容返回
            if (
                not is_lite_flash_model
                and getattr(request, "enable_thinking", True)
                and thinking_config.get("thinkingBudget") != 0
            ):
                thinking_config["includeThoughts"] = True

        if thinking_config:
            config_params["thinkingConfig"] = thinking_config

        generationConfig = {k: v for k, v in config_params.items() if v is not None}

        api_version = "v1alpha" if "thinking-exp" in request.model else "v1beta"

        data = {
            "contents": contents,
            "generationConfig": generationConfig,
            "safetySettings": safety_settings,
        }

        # --- 函数调用处理 ---
        # 1. 添加 tools (函数声明)
        function_declarations = []
        if request.tools:
            # 显式提取 Gemini API 所需的字段，避免包含 'id' 等无效字段
            function_declarations = []
            for tool in request.tools:
                if tool.get("type") == "function":
                    func_def = tool.get("function")
                    if func_def:
                        # 只包含 Gemini API 接受的字段
                        declaration = {
                            "name": func_def.get("name"),
                            "description": func_def.get("description"),
                        }
                        # 获取 parameters 并移除可能存在的 $schema 字段
                        parameters = func_def.get("parameters")
                        if isinstance(parameters, dict) and "$schema" in parameters:
                            parameters = parameters.copy()
                            del parameters["$schema"]
                        if parameters is not None:
                            declaration["parameters"] = parameters

                        # 移除值为 None 的键，以保持 payload 清洁
                        declaration = {
                            k: v for k, v in declaration.items() if v is not None
                        }
                        if declaration.get("name"):  # 确保 name 存在
                            function_declarations.append(declaration)

        if function_declarations:
            data["tools"] = [{"function_declarations": function_declarations}]

        # 2. 添加 tool_config (基于 tool_choice)
        tool_config = None
        if request.tool_choice:
            choice = request.tool_choice
            mode = None
            allowed_functions = None
            if isinstance(choice, str):
                if choice == "none":
                    mode = "NONE"
                elif choice == "auto":
                    mode = "AUTO"
            elif isinstance(choice, dict) and choice.get("type") == "function":
                func_name = choice.get("function", {}).get("name")
                if func_name:
                    mode = "ANY"  # 'ANY' 模式用于强制调用特定函数
                    allowed_functions = [func_name]

            # 如果成功解析出有效的 mode，构建 tool_config
            if mode:
                config: Dict[str, Union[str, List[str]]] = {"mode": mode}
                if allowed_functions:
                    config["allowed_function_names"] = allowed_functions
                tool_config = {"function_calling_config": config}

        # 3. 添加 tool_config 到 data
        if tool_config and function_declarations:
            data["tool_config"] = tool_config

        if system_instruction:
            data["system_instruction"] = system_instruction

        return api_version, data

    # 流式请求
    async def stream_chat(self, request, contents, safety_settings, system_instruction):
        # 真流式请求处理逻辑
        extra_log = {
            "key": self.api_key[:8],
            "request_type": "stream",
            "model": request.model,
        }
        log("INFO", "流式请求开始", extra=extra_log)

        api_version, model, data = self._convert_request_data(
            request, contents, safety_settings, system_instruction
        )
        #log("INFO", f"Request body to Google: {json.dumps(data, ensure_ascii=False)}")

        url = f"https://generativelanguage.googleapis.com/{api_version}/models/{model}:streamGenerateContent?key={self.api_key}&alt=sse"
        headers = {
            "Content-Type": "application/json",
        }

        async with httpx.AsyncClient() as client:
            async with client.stream(
                "POST", url, headers=headers, json=data, timeout=600
            ) as response:
                try:
                    # 检查响应状态码，如果不是成功，则先消费响应体再抛出异常
                    if response.status_code != 200:
                        await response.aread()
                        if response.status_code >= 400:
                            raw_err = sanitize_string(response.text)
                            short_err = raw_err[:240] + ("..." if len(raw_err) > 240 else "")
                            log(
                                "WARNING",
                                f"GOOGLE_RAW_ERR: {response.status_code} | {short_err}",
                                extra={
                                    "key": f"{self.api_key[:4]}.....{self.api_key[-6:]}",
                                    "request_type": "stream",
                                    "model": model,
                                    "status_code": response.status_code,
                                },
                            )
                        response.raise_for_status()

                    buffer = b""  # 用于累积可能不完整的 JSON 数据
                    async for line in response.aiter_lines():
                        if not line.strip():  # 跳过空行 (SSE 消息分隔符)
                            continue
                        if line.startswith("data: "):
                            line = line[len("data: ") :].strip()  # 去除 "data: " 前缀

                        # 检查是否是结束标志，如果是，结束循环
                        if line == "[DONE]":
                            break

                        buffer += line.encode("utf-8")
                        try:
                            # 尝试解析整个缓冲区
                            data = json.loads(buffer.decode("utf-8"))
                            # 解析成功，清空缓冲区
                            buffer = b""
                            yield GeminiResponseWrapper(data)

                        except json.JSONDecodeError:
                            # JSON 不完整，继续累积到 buffer
                            continue

                except Exception as e:
                    # 在重新抛出异常之前，确保响应体被完全读取
                    if not response.is_closed:
                        await response.aread()
                    raise e
                finally:
                    log("info", "流式请求结束")

    # 非流式处理
    async def complete_chat(
        self, request, contents, safety_settings, system_instruction
    ):
        api_version, model, data = self._convert_request_data(
            request, contents, safety_settings, system_instruction
        )
        #log("INFO", f"Request body to Google: {json.dumps(data, ensure_ascii=False)}")

        url = f"https://generativelanguage.googleapis.com/{api_version}/models/{model}:generateContent?key={self.api_key}"
        headers = {
            "Content-Type": "application/json",
        }

        try:
            t_start = time.monotonic()
            async with httpx.AsyncClient() as client:
                async with client.stream(
                    "POST", url, headers=headers, json=data, timeout=600
                ) as response:
                    t_headers = time.monotonic()
                    if response.status_code != 200 and not response.is_closed:
                        await response.aread()
                    if response.status_code >= 400:
                        raw_err = sanitize_string(response.text)
                        short_err = raw_err[:240] + ("..." if len(raw_err) > 240 else "")
                        gen_cfg_summary = ""
                        if isinstance(data, dict):
                            gen_cfg_summary = json.dumps(
                                {
                                    "keys": list(data.keys()),
                                    "generationConfig": data.get("generationConfig"),
                                    "contents_len": len(data.get("contents") or []),
                                },
                                ensure_ascii=False,
                            )[:300]
                        log(
                            "WARNING",
                            f"GOOGLE_RAW_ERR: {response.status_code} | {short_err} | meta={gen_cfg_summary}",
                            extra={
                                "key": f"{self.api_key[:4]}.....{self.api_key[-6:]}",
                                "request_type": "non-stream",
                                "model": model,
                                "status_code": response.status_code,
                            },
                        )
                    response.raise_for_status()  # 检查 HTTP 错误状态
                    raw_bytes = await response.aread()
                    t_body = time.monotonic()

            header_sec = t_headers - t_start
            body_sec = t_body - t_headers
            total_sec = t_body - t_start
            if total_sec >= 5.0:
                log(
                    "INFO",
                    f"非流式耗时明细：等响应头 {header_sec:.1f}s，收完整内容 {body_sec:.1f}s，合计 {total_sec:.1f}s",
                    extra={"model": model},
                )

            return GeminiResponseWrapper(json.loads(raw_bytes.decode("utf-8")))
        except Exception:
            raise

    # OpenAI 格式请求转换为 gemini 格式请求
    def convert_messages(self, messages, use_system_prompt=False, model=None):
        gemini_history = []
        errors = []
        tool_call_name_map = {}

        system_instruction_parts = []  # 用于收集系统指令文本

        # 处理系统指令
        if use_system_prompt:
            # 遍历消息列表，查找开头的连续 system 消息
            for message in messages:
                if message.get("role") == "system" and isinstance(
                    message.get("content"), str
                ):
                    system_instruction_parts.append(message.get("content"))
                else:
                    break  # 遇到第一个非 system 或内容非字符串的消息就停止

        system_instruction_text = "\n".join(system_instruction_parts)
        system_instruction = (
            {"parts": [{"text": system_instruction_text}]}
            if system_instruction_text
            else None
        )

        # 转换主要消息
        start_idx = len(system_instruction_parts) if use_system_prompt else 0
        for message in messages[start_idx:]:
            role = message.get("role")
            content = message.get("content")
            tool_calls = message.get("tool_calls")

            # 处理 tool / function 角色返回（Gemini/Vertex 规范要求 functionResponse 使用 user 角色）
            if role in ("tool", "function"):
                tool_call_id = message.get("tool_call_id") or ""
                function_name = tool_call_name_map.get(tool_call_id) or message.get("name")
                if not function_name and tool_call_id.startswith("call_"):
                    # 兼容旧格式 call_{name} 或 call_{name}_{idx}
                    raw_name = tool_call_id[len("call_"):]
                    parts_split = raw_name.rsplit("_", 1)
                    if len(parts_split) == 2 and parts_split[1].isdigit():
                        function_name = parts_split[0]
                    else:
                        function_name = raw_name

                if not function_name:
                    continue

                if content is None:
                    resp_content = ""
                elif isinstance(content, str):
                    resp_content = content
                else:
                    resp_content = json.dumps(content, ensure_ascii=False)

                function_response_part = {
                    "functionResponse": {
                        "name": function_name,
                        "response": {"content": resp_content},
                    }
                }
                if gemini_history and gemini_history[-1]["role"] == "user":
                    gemini_history[-1]["parts"].append(function_response_part)
                else:
                    gemini_history.append(
                        {"role": "user", "parts": [function_response_part]}
                    )
                continue

            if role in ["user", "system"]:
                role_to_use = "user"
            elif role == "assistant":
                role_to_use = "model"
            else:
                errors.append(f"Invalid role: {role}")
                continue

            legacy_fc = message.get("function_call") if role == "assistant" else None
            has_tool_calls = bool(tool_calls) or isinstance(legacy_fc, dict)

            parts = []
            if isinstance(content, str):
                if content != "" or not has_tool_calls:
                    parts.append({"text": content})
            elif isinstance(content, list):
                for item in content:
                    if not isinstance(item, dict):
                        continue
                    if item.get("type") == "text":
                        parts.append({"text": item.get("text", "")})
                    elif item.get("type") == "image_url":
                        image_data = item.get("image_url", {}).get("url", "")
                        if image_data.startswith("data:image/"):
                            try:
                                mime_type, base64_data = (
                                    image_data.split(";")[0].split(":")[1],
                                    image_data.split(",")[1],
                                )
                                parts.append(
                                    {
                                        "inline_data": {
                                            "mime_type": mime_type,
                                            "data": base64_data,
                                        }
                                    }
                                )
                            except (IndexError, ValueError):
                                errors.append(
                                    f"Invalid data URI for image: {image_data}"
                                )
                        else:
                            errors.append(f"Invalid image URL format for item: {item}")

            # 处理 assistant 携带的 tool_calls 或旧版 function_call
            if role == "assistant":
                raw_tool_calls = tool_calls if isinstance(tool_calls, list) else []
                if not raw_tool_calls and isinstance(legacy_fc, dict):
                    raw_tool_calls = [{"function": legacy_fc}]
                for tc in raw_tool_calls:
                    if not isinstance(tc, dict):
                        continue
                    func = tc.get("function", {})
                    func_name = func.get("name")
                    if not func_name:
                        continue
                    tc_id = tc.get("id")
                    if tc_id:
                        tool_call_name_map[tc_id] = func_name
                    raw_args = func.get("arguments", "{}")
                    if isinstance(raw_args, str):
                        try:
                            parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                        except json.JSONDecodeError:
                            parsed_args = {"raw": raw_args}
                    elif isinstance(raw_args, dict):
                        parsed_args = raw_args
                    else:
                        parsed_args = {}

                    # 优先从 extra_content / 兼容字段获取 thought_signature，否则从内存缓存获取
                    extra_google = tc.get("extra_content", {}).get("google", {}) if isinstance(tc.get("extra_content"), dict) else {}
                    thought_sig = (
                        (extra_google.get("thought_signature") or extra_google.get("thoughtSignature") if isinstance(extra_google, dict) else None)
                        or tc.get("thought_signature")
                        or tc.get("thoughtSignature")
                        or get_cached_thought_signature(tc_id, func_name, parsed_args)
                    )
                    if not thought_sig:
                        thought_sig = _DUMMY_THOUGHT_SIGNATURE
                        log("WARNING", f"工具调用 '{func_name}' 缺少 thought_signature，已使用官方兼容兜底签名")

                    parts.append(
                        {
                            "functionCall": {
                                "name": func_name,
                                "args": parsed_args,
                            },
                            "thoughtSignature": thought_sig,
                        }
                    )

            if not parts:
                continue

            # Gemini 规则：连续的同角色消息需要合并
            if gemini_history and gemini_history[-1]["role"] == role_to_use:
                gemini_history[-1]["parts"].extend(parts)
            else:
                gemini_history.append({"role": role_to_use, "parts": parts})

        if errors:
            return errors

        # --- 后处理 ---

        # 注入搜索提示
        if settings.search["search_mode"] and model and model.endswith("-search") and gemini_history:
            insert_pos = max(0, len(gemini_history) - 2)
            gemini_history.insert(
                insert_pos,
                {"role": "user", "parts": [{"text": settings.search["search_prompt"]}]},
            )

        # 注入随机字符串
        if settings.RANDOM_STRING and gemini_history:
            first_pos = min(1, len(gemini_history))
            gemini_history.insert(
                first_pos,
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": generate_secure_random_string(
                                settings.RANDOM_STRING_LENGTH
                            )
                        }
                    ],
                },
            )
            last_pos = max(0, len(gemini_history) - 1)
            gemini_history.insert(
                last_pos,
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": generate_secure_random_string(
                                settings.RANDOM_STRING_LENGTH
                            )
                        }
                    ],
                },
            )
            log("INFO", "伪装消息成功")

        return gemini_history, system_instruction

    @staticmethod
    async def list_available_models(api_key) -> list:
        url = "https://generativelanguage.googleapis.com/v1beta/models?key={}".format(
            api_key
        )
        async with httpx.AsyncClient() as client:
            response = await client.get(url)
            response.raise_for_status()
            data = response.json()
            models = []
            for model in data.get("models", []):
                # 仅保留支持文本/多模态对话生成的模型，过滤掉 embedding/imagen/aqa 等
                methods = model.get("supportedGenerationMethods", [])
                if methods and "generateContent" not in methods:
                    continue
                name = model["name"]
                models.append(name)
                if (
                    (name.startswith("models/gemini-2") or name.startswith("models/gemini-3"))
                    and settings.search["search_mode"]
                ):
                    models.append(name + "-search")
            models.extend(GeminiClient.EXTRA_MODELS)

            return models

    @staticmethod
    async def list_native_models(api_key):
        """
        获取原生Gemini模型列表
        """
        url = "https://generativelanguage.googleapis.com/v1beta/models?key={}".format(
            api_key
        )
        async with httpx.AsyncClient() as client:
            response = await client.get(url)
            response.raise_for_status()
            return response.json()

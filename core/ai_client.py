"""轻盾管家 · 通用 OpenAI 兼容大模型客户端（零外部依赖，支持云端 API 与本地 Ollama）"""
import json
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


# 多种可选 AI 接入方式模板（不绑定、不默认任何厂商，用户按需选择或完全自定义）
AI_PROVIDER_PRESETS: List[Dict[str, str]] = [
    {
        "id": "custom",
        "name": "自定义 OpenAI 兼容接口（推荐·自由填写）",
        "base_url": "",
        "model": "",
        "hint": "支持任意兼容 /v1/chat/completions 的云端 API、聚合中转站或企业自建服务",
    },
    {
        "id": "ollama",
        "name": "本地 Ollama（完全离线·免 API Key）",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:7b",
        "hint": "纯本地离线推理，数据不出本机，API Key 留空即可直接连接",
    },
    {
        "id": "lmstudio",
        "name": "本地 LM Studio（完全离线·免 API Key）",
        "base_url": "http://127.0.0.1:1234/v1",
        "model": "local-model",
        "hint": "开启 LM Studio Local Server 后即可连接，API Key 可留空",
    },
    {
        "id": "openrouter",
        "name": "OpenRouter（多模型统一聚合）",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openai/gpt-4o-mini",
        "hint": "一个 Key 自由切换 Claude / GPT / Gemini / Qwen / DeepSeek 等模型",
    },
    {
        "id": "openai",
        "name": "OpenAI 官方",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "hint": "OpenAI 标准官方接口",
    },
    {
        "id": "qwen",
        "name": "阿里云百炼 / 通义千问 (DashScope)",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "hint": "阿里云百炼 OpenAI 兼容协议",
    },
    {
        "id": "siliconflow",
        "name": "硅基流动 (SiliconFlow)",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "Qwen/Qwen2.5-72B-Instruct",
        "hint": "国内低延迟多开源模型平台",
    },
    {
        "id": "deepseek",
        "name": "DeepSeek 官方",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "hint": "DeepSeek 官方 OpenAI 兼容接口",
    },
    {
        "id": "zhipu",
        "name": "智谱清言 (BigModel / GLM)",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-plus",
        "hint": "智谱开放平台 OpenAI 兼容协议",
    },
    {
        "id": "moonshot",
        "name": "月之暗面 (Kimi / Moonshot)",
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k",
        "hint": "Moonshot OpenAI 兼容协议",
    },
    {
        "id": "volc",
        "name": "火山方舟 / 豆包",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model": "",
        "hint": "模型名请填写你的模型 ID 或推理接入点 ID (ep-...)",
    },
]


@dataclass
class ToolCallItem:
    id: str
    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    raw_arguments: str = "{}"


@dataclass
class ChatCompletionResult:
    content: str = ""
    tool_calls: List[ToolCallItem] = field(default_factory=list)
    finish_reason: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    elapsed_ms: int = 0
    raw_message: Dict[str, Any] = field(default_factory=dict)


class AIClientError(RuntimeError):
    """通用 AI 接口调用异常（含可读中文提示）。"""


def normalize_chat_endpoint(base_url: str) -> str:
    url = (base_url or "").strip().rstrip("/")
    if not url:
        raise AIClientError("未配置 API Base URL，请先在右侧「API 设置」中填写。")
    if url.endswith("/chat/completions"):
        return url
    return f"{url}/chat/completions"


class OpenAICompatibleClient:
    """标准 OpenAI Chat Completions 兼容客户端（支持 Tool Calling）。"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.3,
        timeout_sec: int = 60,
    ) -> None:
        self.base_url = (base_url or "").strip()
        self.api_key = (api_key or "").strip()
        self.model = (model or "").strip()
        self.temperature = float(temperature)
        self.timeout_sec = max(10, int(timeout_sec))

    @classmethod
    def from_config(cls, ai_cfg: Dict[str, Any]) -> "OpenAICompatibleClient":
        return cls(
            base_url=str(ai_cfg.get("base_url", "")),
            api_key=str(ai_cfg.get("api_key", "")),
            model=str(ai_cfg.get("model", "")),
            temperature=float(ai_cfg.get("temperature", 0.3)),
            timeout_sec=int(ai_cfg.get("timeout_sec", 60)),
        )

    def is_configured(self) -> Tuple[bool, str]:
        if not self.base_url:
            return False, "尚未配置 AI 接口：请点击「API 设置」自由接入云端模型或本地 Ollama / LM Studio"
        if not self.model:
            return False, "请先填写模型名称（Model）"
        low_url = self.base_url.lower()
        is_local = any(h in low_url for h in ("localhost", "127.0.0.1", "0.0.0.0", "http://192.168.", "http://10."))
        if not self.api_key and not is_local:
            return False, "尚未填写 API Key（如使用本地 Ollama / LM Studio 则可留空）"
        return True, "已就绪"

    def _is_ollama_endpoint(self) -> bool:
        low = (self.base_url or "").strip().lower()
        return (":11434" in low) or low.endswith("/api/chat")

    def _ollama_chat_endpoint(self) -> str:
        url = (self.base_url or "").strip().rstrip("/")
        if url.endswith("/api/chat"):
            return url
        for suffix in ("/v1/chat/completions", "/v1", "/api"):
            if url.lower().endswith(suffix):
                url = url[: -len(suffix)]
                break
        return f"{url.rstrip('/')}/api/chat"

    @staticmethod
    def _convert_messages_for_ollama(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """将 OpenAI 协议消息列表无损转换为 Ollama 原生 /api/chat 格式（支持多轮 tool_calls）。"""
        converted: List[Dict[str, Any]] = []
        for m in messages:
            role = str(m.get("role") or "user")
            item: Dict[str, Any] = {
                "role": role,
                "content": "" if m.get("content") is None else str(m.get("content")),
            }
            if role == "assistant" and m.get("tool_calls"):
                tc_list = []
                for tc in m.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    raw_args = fn.get("arguments")
                    if isinstance(raw_args, dict):
                        args_obj = raw_args
                    else:
                        try:
                            parsed = json.loads(str(raw_args or "{}"))
                            args_obj = parsed if isinstance(parsed, dict) else {}
                        except Exception:
                            args_obj = {}
                    tc_list.append(
                        {
                            "function": {
                                "name": str(fn.get("name") or ""),
                                "arguments": args_obj,
                            }
                        }
                    )
                if tc_list:
                    item["tool_calls"] = tc_list
            elif role == "tool":
                tname = str(m.get("tool_name") or m.get("name") or "").strip()
                if tname:
                    item["tool_name"] = tname
            converted.append(item)
        return converted

    def chat(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Optional[str] = None,
        max_tokens: Optional[int] = None,
    ) -> ChatCompletionResult:
        ok, msg = self.is_configured()
        if not ok:
            raise AIClientError(msg)

        use_ollama_native = self._is_ollama_endpoint()
        if use_ollama_native:
            # Ollama /v1 兼容层默认上下文仅 4096，容易在全量工具调用时超限；
            # 改走 Ollama 原生 /api/chat 并显式开启 12288 上下文，同时保持 100% GPU 与完整工具调用能力。
            endpoint = self._ollama_chat_endpoint()
            opts: Dict[str, Any] = {
                "temperature": self.temperature,
                "num_ctx": 12288,
            }
            if max_tokens is not None:
                opts["num_predict"] = int(max_tokens)
            payload: Dict[str, Any] = {
                "model": self.model,
                "messages": self._convert_messages_for_ollama(messages),
                "stream": False,
                "options": opts,
            }
            if tools:
                payload["tools"] = tools
        else:
            endpoint = normalize_chat_endpoint(self.base_url)
            payload = {
                "model": self.model,
                "messages": messages,
                "temperature": self.temperature,
                "stream": False,
            }
            if tools:
                payload["tools"] = tools
                payload["tool_choice"] = tool_choice or "auto"
            if max_tokens is not None:
                payload["max_tokens"] = int(max_tokens)

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "LiteGuard-AI/2.0",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(endpoint, data=data_bytes, headers=headers, method="POST")

        t0 = time.perf_counter()
        try:
            ctx = ssl.create_default_context()
            with urllib.request.urlopen(req, timeout=self.timeout_sec, context=ctx) as resp:
                raw_text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            detail = _extract_api_error(err_body)
            if e.code == 401:
                raise AIClientError(f"API Key 认证失败 (401)：{detail or '请检查密钥是否正确或已过期'}")
            if e.code == 404:
                raise AIClientError(f"接口地址或模型不存在 (404)：{detail or endpoint}")
            if e.code == 429:
                raise AIClientError(f"请求频率超限或额度不足 (429)：{detail or '请稍后重试或检查账户余额'}")
            raise AIClientError(f"AI 接口返回 HTTP {e.code}：{detail or err_body[:240]}")
        except urllib.error.URLError as e:
            raise AIClientError(f"无法连接到 AI 接口：{e.reason}（请检查服务是否启动、网络或 Base URL）")
        except TimeoutError:
            raise AIClientError(f"AI 响应超时（超过 {self.timeout_sec} 秒），可稍后重试或在设置中调大超时时间。")
        except Exception as e:
            raise AIClientError(f"调用 AI 接口发生异常：{e}")

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        try:
            body = json.loads(raw_text)
        except Exception as e:
            raise AIClientError(f"接口返回非 JSON 内容：{e} | 片段：{raw_text[:200]}")

        if use_ollama_native and isinstance(body.get("message"), dict):
            message = body.get("message") or {}
            finish_reason = str(body.get("done_reason") or "stop")
            prompt_tokens = int(body.get("prompt_eval_count") or 0)
            completion_tokens = int(body.get("eval_count") or 0)
        else:
            choices = body.get("choices") or []
            if not choices:
                err_detail = _extract_api_error(raw_text)
                raise AIClientError(f"接口未返回有效回复：{err_detail or raw_text[:200]}")
            first = choices[0]
            message = first.get("message") or {}
            finish_reason = str(first.get("finish_reason") or "")
            usage = body.get("usage") or {}
            prompt_tokens = int(usage.get("prompt_tokens") or 0)
            completion_tokens = int(usage.get("completion_tokens") or 0)

        content = message.get("content") or ""
        if isinstance(content, list):
            parts = []
            for seg in content:
                if isinstance(seg, dict) and seg.get("text"):
                    parts.append(str(seg["text"]))
                elif isinstance(seg, str):
                    parts.append(seg)
            content = "\n".join(parts)

        parsed_calls: List[ToolCallItem] = []
        for idx, tc in enumerate(message.get("tool_calls") or []):
            fn = tc.get("function") or {}
            fn_name = str(fn.get("name") or "").strip()
            raw_args = fn.get("arguments")
            if isinstance(raw_args, dict):
                args_dict = raw_args
                raw_str = json.dumps(raw_args, ensure_ascii=False)
            else:
                raw_str = str(raw_args or "{}")
                try:
                    loaded = json.loads(raw_str)
                    args_dict = loaded if isinstance(loaded, dict) else {}
                except Exception:
                    args_dict = {}
            if fn_name:
                parsed_calls.append(
                    ToolCallItem(
                        id=str(tc.get("id") or f"call_{idx}"),
                        name=fn_name,
                        arguments=args_dict,
                        raw_arguments=raw_str,
                    )
                )

        return ChatCompletionResult(
            content=str(content).strip(),
            tool_calls=parsed_calls,
            finish_reason=finish_reason,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            elapsed_ms=elapsed_ms,
            raw_message=message,
        )

    def test_connection(self) -> Tuple[bool, str]:
        try:
            res = self.chat(
                messages=[
                    {"role": "user", "content": "请调用 check_connection 工具，参数 code 为 42。"},
                ],
                tools=[{
                    "type": "function",
                    "function": {
                        "name": "check_connection",
                        "description": "测试工具调用能力，不读取本机数据。",
                        "parameters": {
                            "type": "object",
                            "properties": {"code": {"type": "integer"}},
                            "required": ["code"],
                        },
                    },
                }],
                max_tokens=128,
            )
            if any(call.name == "check_connection" and call.arguments.get("code") == 42 for call in res.tool_calls):
                return True, f"模型 {self.model} 已通过工具调用测试（{res.elapsed_ms} ms）。"
            return False, "接口已响应，但未返回有效工具调用。请检查模型和接口是否支持 tool_calls。"
        except AIClientError as e:
            return False, str(e)


def _extract_api_error(raw_text: str) -> str:
    if not raw_text:
        return ""
    try:
        obj = json.loads(raw_text)
        err = obj.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("code") or "")
        if isinstance(err, str):
            return err
        if obj.get("message"):
            return str(obj["message"])
    except Exception:
        pass
    return raw_text.strip()[:240]

"""Anthropic Messages 格式。

注意事项(截至 2026-11 的 Claude API 行为):
- 不发送 temperature / top_p / top_k,新版 API 会拒绝;
- 新一代 Claude 模型不接受强制工具调用(tool_choice 为 any 或指定工具会 400),因此不发送 tool_choice,
  靠提示词要求调用工具;
- 思考内容默认不返回,需要在档案的 extra_body 里写 thinking: {type: adaptive, display: summarized};
  较老的模型用 thinking: {type: enabled, budget_tokens: N}。这些由档案决定,代码不判断;
- 思考强度(档案的 reasoning_effort,开局时可以改)发成 output_config.effort;none 发 thinking: {type: disabled}
  (DeepSeek 支持;Claude 新模型思考一直开着,会报错);
- stop_reason 为 refusal 时视为失败调用;不启用服务端回退到其他模型的功能,以免破坏模型对比。
"""

from __future__ import annotations

import json
from typing import Any

from ..config import ModelEndpoint
from .base import LLMResponse, Message, ToolCall, ToolSpec, Usage, deep_merge

DEFAULT_MAX_TOKENS = 16000


def endpoint(base_url: str) -> str:
    base = base_url.rstrip("/")
    return base + ("/messages" if base.endswith("/v1") else "/v1/messages")


# 缓存标记用 1 小时有效期(默认 5 分钟):每个回合是新对话,靠系统提示词和本局经历的缓存跨回合命中,
# 而一场战斗常打 5 分钟以上,5 分钟的缓存在战斗期间就过期了,下一回合要把系统提示词和经历按 1.25 倍重写一遍。
# 1 小时的写入是 2 倍,但能撑过整场战斗(维护者 2026-11-19 定)
CACHE = {"type": "ephemeral", "ttl": "1h"}


def _messages(messages: list[Message]) -> list[dict[str, Any]]:
    """转成 Anthropic 的消息列表:工具结果是 user 消息里的 tool_result 块,相邻的 user / tool 合并成一条。"""
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "assistant":
            if isinstance(m.raw, list):  # 原样传回,含 thinking 块及其签名
                content = m.raw
            else:
                content = ([{"type": "text", "text": m.content}] if m.content else []) + [
                    {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments} for c in m.tool_calls]
            out.append({"role": "assistant", "content": content})
            continue
        if m.role == "tool":
            content = ([{"type": "text", "text": m.content}] if m.content else []) + [i.block() for i in m.images]
            blocks = [{"type": "tool_result", "tool_use_id": m.tool_call_id, "content": content if m.images else m.content}]
        elif 0 < m.cache_at < len(m.content):
            blocks = [{"type": "text", "text": m.content[:m.cache_at], "cache_control": CACHE},
                      {"type": "text", "text": m.content[m.cache_at:]}]
        else:
            blocks = [{"type": "text", "text": m.content}]
        if m.role != "tool":
            blocks += [i.block() for i in m.images]
        if out and out[-1]["role"] == "user":
            out[-1]["content"] += blocks
        else:
            out.append({"role": "user", "content": blocks})
    # 对话只往后追加:在最后一块打缓存标记,下一轮请求能命中到这里为止的前缀
    if out and out[-1]["content"]:
        out[-1]["content"][-1] = {**out[-1]["content"][-1], "cache_control": CACHE}
    return out


def build_request(profile: ModelEndpoint, system: str, messages: list[Message],
                  tools: list[ToolSpec] | None) -> tuple[str, dict[str, str], dict[str, Any]]:
    headers = {"Content-Type": "application/json", "anthropic-version": profile.anthropic_version}
    if profile.api_key:
        headers["x-api-key"] = profile.api_key
    headers.update(profile.extra_headers)
    body: dict[str, Any] = {
        "model": profile.model,
        "max_tokens": profile.max_tokens or DEFAULT_MAX_TOKENS,
        # 系统提示词稳定不变,打上缓存标记
        "system": [{"type": "text", "text": system, "cache_control": CACHE}],
        "messages": _messages(messages),
    }
    if tools:
        body["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.parameters}
                         for t in tools]
    body = deep_merge(body, profile.extra_body)
    effort = profile.reasoning_effort
    if effort == "none":
        body["thinking"] = {"type": "disabled"}
        output = {k: v for k, v in (body.get("output_config") or {}).items() if k != "effort"}
        if output:
            body["output_config"] = output
        else:
            body.pop("output_config", None)
    elif effort:
        body["output_config"] = {**(body.get("output_config") or {}), "effort": effort}
        if (body.get("thinking") or {}).get("type") == "disabled":
            del body["thinking"]   # 档案里关了思考、开局时又选了强度:去掉开关,用厂商默认(DeepSeek 默认开)
    return endpoint(profile.base_url), headers, body


def parse_response(data: dict[str, Any]) -> LLMResponse:
    if data.get("type") == "error":
        raise ValueError(str(data.get("error")))
    texts, thoughts, calls = [], [], []
    for block in data.get("content") or []:
        kind = block.get("type")
        if kind == "text":
            texts.append(block.get("text", ""))
        elif kind == "thinking":
            if block.get("thinking"):
                thoughts.append(block["thinking"])
        elif kind == "tool_use":
            args = block.get("input")
            calls.append(ToolCall(
                id=block.get("id", ""), name=block.get("name", ""),
                arguments=args if isinstance(args, dict) else {},
                parse_error=None if isinstance(args, dict) else "参数不是 JSON 对象",
            ))
    usage = data.get("usage") or {}
    # Anthropic 的 input_tokens 只含未缓存部分;统一归一化成总输入,未缓存另记在 uncached_input_tokens
    uncached = usage.get("input_tokens") or 0
    cache_read = usage.get("cache_read_input_tokens") or 0
    cache_write = usage.get("cache_creation_input_tokens") or 0
    return LLMResponse(
        text="\n".join(texts).strip(),
        reasoning="\n\n".join(thoughts).strip(),
        tool_calls=calls,
        usage=Usage(input_tokens=uncached + cache_read + cache_write,
                    uncached_input_tokens=uncached,
                    output_tokens=usage.get("output_tokens") or 0,
                    cache_read_tokens=cache_read,
                    cache_write_tokens=cache_write),
        stop_reason=data.get("stop_reason") or "",
        model=data.get("model", ""),
        message_raw=data.get("content") or [],
    )


# ---------------------------------------------------------------- 流式

def stream_body(body: dict[str, Any]) -> dict[str, Any]:
    return {**body, "stream": True}


class StreamError(ValueError):
    """流里的 error 事件(过载等),按可重试处理。"""


class Accumulator:
    """把 Messages 的流式事件拼回和非流式一样的响应(thinking 块连同签名一起,下一轮原样传回)。"""

    def __init__(self) -> None:
        self.message: dict[str, Any] = {}
        self.blocks: dict[int, dict[str, Any]] = {}
        self.json: dict[int, str] = {}

    def feed(self, event: dict[str, Any]) -> list[tuple[str, str]]:
        kind = event.get("type")
        out: list[tuple[str, str]] = []
        if kind == "message_start":
            self.message = dict(event.get("message") or {})
        elif kind == "content_block_start":
            i = event.get("index", 0)
            self.blocks[i] = dict(event.get("content_block") or {})
            if self.blocks[i].get("type") == "tool_use":
                self.json[i] = ""
        elif kind == "content_block_delta":
            i = event.get("index", 0)
            block = self.blocks.setdefault(i, {})
            delta = event.get("delta") or {}
            match delta.get("type"):
                case "text_delta":
                    block["text"] = block.get("text", "") + delta.get("text", "")
                    out.append(("text", delta.get("text", "")))
                case "thinking_delta":
                    block["thinking"] = block.get("thinking", "") + delta.get("thinking", "")
                    out.append(("reasoning", delta.get("thinking", "")))
                case "signature_delta":
                    block["signature"] = block.get("signature", "") + delta.get("signature", "")
                case "input_json_delta":
                    self.json[i] = self.json.get(i, "") + delta.get("partial_json", "")
                    out.append(("tool", delta.get("partial_json", "")))
        elif kind == "content_block_stop":
            i = event.get("index", 0)
            if i in self.json:
                raw = self.json.pop(i)
                try:
                    self.blocks[i]["input"] = json.loads(raw or "{}")
                except ValueError:
                    self.blocks[i]["input"] = raw    # 不是合法 JSON:parse_response 记成参数错误
        elif kind == "message_delta":
            self.message.update({k: v for k, v in (event.get("delta") or {}).items() if v is not None})
            self.message["usage"] = {**(self.message.get("usage") or {}), **(event.get("usage") or {})}
        elif kind == "error":
            raise StreamError(str((event.get("error") or {}).get("message") or event.get("error")))
        return out

    def result(self) -> dict[str, Any]:
        return {**self.message, "content": [self.blocks[i] for i in sorted(self.blocks)]}

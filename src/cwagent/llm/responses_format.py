"""OpenAI Responses 格式(POST {base_url}/responses)。

和 Chat Completions 格式(openai_format.py)的区别,以及这里的做法:
- 不在服务端存对话:发 store: false,每轮把上一轮的输出项(思考、正文、函数调用)原样传回。推理模型的思考项带
  加密内容,传回后多轮工具调用之间能接着上一轮的思考;没有加密内容的思考项传回也没用,丢掉;
- 传回时去掉输出项的 id 和 status:不存储时服务端查不到这些 id,只靠 call_id 和加密内容;
- 系统提示词放 instructions;工具定义是扁平的 {type: function, name, description, parameters},明确发
  strict: false(严格模式要求所有字段必填、不许有额外字段,我们的工具参数不满足);
- 函数调用结果(function_call_output)里可以直接放图片,截图跟着工具结果走,不用另起一条 user 消息;
- 思考强度发 reasoning.effort;选了强度(none 除外)时同时要思考摘要(reasoning.summary: auto)和思考项的
  加密内容(include: reasoning.encrypted_content),不要摘要就拿不到思考文字。没选强度时不发 reasoning,
  非推理模型收到 reasoning 参数会报错。
"""

from __future__ import annotations

import json
from typing import Any

from ..config import ModelEndpoint
from .base import LLMResponse, Message, StreamError, ToolCall, ToolSpec, Usage, deep_merge

# 传回下一轮的输出项种类(内置工具的调用记录等不传)
_REPLAY = ("message", "function_call", "reasoning")


def endpoint(base_url: str) -> str:
    return base_url.rstrip("/") + "/responses"


def _content(text: str, images) -> list[dict[str, Any]]:
    return ([{"type": "input_text", "text": text}] if text else []) + [
        {"type": "input_image", "image_url": f"data:{i.media_type};base64,{i.data}", "detail": "auto"}
        for i in images]


def _replay(item: dict[str, Any]) -> dict[str, Any] | None:
    if item.get("type") not in _REPLAY:
        return None
    if item.get("type") == "reasoning" and not item.get("encrypted_content"):
        return None
    return {k: v for k, v in item.items() if k not in ("id", "status")}


def _items(m: Message) -> list[dict[str, Any]]:
    if m.role == "user":
        return [{"role": "user", "content": _content(m.content, m.images) if m.images else m.content}]
    if m.role == "tool":
        return [{"type": "function_call_output", "call_id": m.tool_call_id,
                 "output": _content(m.content, m.images) if m.images else m.content}]
    if isinstance(m.raw, dict) and isinstance(m.raw.get("output"), list):   # 本格式的输出项,原样传回
        return [x for x in (_replay(i) for i in m.raw["output"] if isinstance(i, dict)) if x]
    out: list[dict[str, Any]] = [{"role": "assistant", "content": m.content}] if m.content else []
    out += [{"type": "function_call", "call_id": c.id, "name": c.name,
             "arguments": c.raw_arguments or json.dumps(c.arguments, ensure_ascii=False)} for c in m.tool_calls]
    return out


def build_request(profile: ModelEndpoint, system: str, messages: list[Message],
                  tools: list[ToolSpec] | None) -> tuple[str, dict[str, str], dict[str, Any]]:
    headers = {"Content-Type": "application/json"}
    if profile.api_key:
        headers["Authorization"] = f"Bearer {profile.api_key}"
    headers.update(profile.extra_headers)
    body: dict[str, Any] = {
        "model": profile.model,
        "instructions": system,
        "input": [item for m in messages for item in _items(m)],
        "store": False,
    }
    if profile.max_tokens:
        body["max_output_tokens"] = profile.max_tokens
    if tools:
        body["tools"] = [{"type": "function", "name": t.name, "description": t.description,
                          "parameters": t.parameters, "strict": False} for t in tools]
        body["tool_choice"] = "auto"
    body = deep_merge(body, profile.extra_body)
    effort = profile.reasoning_effort
    if effort:
        reasoning = {**(body.get("reasoning") or {}), "effort": effort}
        if effort != "none":
            reasoning.setdefault("summary", "auto")
            include = list(body.get("include") or [])
            body["include"] = include if "reasoning.encrypted_content" in include else [
                *include, "reasoning.encrypted_content"]
        body["reasoning"] = reasoning
    return endpoint(profile.base_url), headers, body


def _arguments(raw: Any) -> tuple[dict[str, Any], str | None, str | None]:
    """函数调用参数 → (参数, 原文, 错误说明)。"""
    if isinstance(raw, dict):
        return raw, json.dumps(raw, ensure_ascii=False), None
    try:
        value = json.loads(raw or "{}")
    except ValueError as e:
        return {}, raw, f"参数不是合法 JSON:{e}"
    if not isinstance(value, dict):
        return {}, raw, "参数不是 JSON 对象"
    return value, raw, None


def _error_text(error: Any) -> str:
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or error)
    return str(error)


def parse_response(data: dict[str, Any]) -> LLMResponse:
    if data.get("error"):
        raise ValueError(_error_text(data["error"]))
    if not isinstance(data.get("output"), list):
        raise ValueError("响应中没有 output")
    output = [i for i in data["output"] if isinstance(i, dict)]
    texts, thoughts, calls, refusal = [], [], [], False
    for item in output:
        kind = item.get("type")
        if kind == "message":
            for part in item.get("content") or []:
                if part.get("type") == "output_text":
                    texts.append(part.get("text") or "")
                elif part.get("type") == "refusal":
                    refusal = True
        elif kind == "reasoning":
            # OpenAI 给摘要;部分兼容实现给思考原文(reasoning_text)
            parts = item.get("summary") or item.get("content") or []
            thoughts += [p["text"] for p in parts if isinstance(p, dict) and p.get("text")]
        elif kind == "function_call":
            args, raw, error = _arguments(item.get("arguments"))
            calls.append(ToolCall(id=item.get("call_id") or item.get("id") or f"call-{len(calls)}",
                                  name=item.get("name", ""), arguments=args, raw_arguments=raw, parse_error=error))

    status = data.get("status") or ""
    if status == "completed" or not status:
        stop = "refusal" if refusal and not calls else "tool_calls" if calls else "stop"
    else:   # incomplete 时给原因(max_output_tokens / content_filter)
        stop = (data.get("incomplete_details") or {}).get("reason") or status

    usage = data.get("usage") or {}
    total_input = usage.get("input_tokens") or 0
    cache_read = (usage.get("input_tokens_details") or {}).get("cached_tokens") or 0
    return LLMResponse(
        text="\n".join(texts).strip(),
        reasoning="\n\n".join(thoughts).strip(),
        tool_calls=calls,
        usage=Usage(input_tokens=total_input,
                    uncached_input_tokens=max(0, total_input - cache_read),
                    output_tokens=usage.get("output_tokens") or 0,
                    cache_read_tokens=cache_read,
                    reasoning_tokens=(usage.get("output_tokens_details") or {}).get("reasoning_tokens") or 0),
        stop_reason=stop,
        model=data.get("model", ""),
        message_raw={"output": [i for i in output if i.get("type") in _REPLAY]},
    )


# ---------------------------------------------------------------- 流式

def stream_body(body: dict[str, Any]) -> dict[str, Any]:
    return {**body, "stream": True}


class Accumulator:
    """收集 Responses 的流式事件:增量交给 on_delta,完整响应取 response.completed 带的那份。

    思考项的加密内容以 response.output_item.done 里的为准(output_item.added 里的可能不完整),
    所以输出项优先用 output_item.done 收到的;没收到结束事件时也能拼出已经完成的部分。
    """

    def __init__(self) -> None:
        self.response: dict[str, Any] = {}
        self.final: dict[str, Any] | None = None
        self.items: dict[int, dict[str, Any]] = {}
        self.reasoning_key: tuple[Any, ...] | None = None

    def feed(self, event: dict[str, Any]) -> list[tuple[str, str]]:
        kind = event.get("type") or ""
        out: list[tuple[str, str]] = []
        delta = event.get("delta")
        if kind in ("response.created", "response.in_progress"):
            self.response = dict(event.get("response") or {})
        elif kind == "response.output_text.delta" and isinstance(delta, str) and delta:
            out.append(("text", delta))
        elif kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta") \
                and isinstance(delta, str) and delta:
            key = (event.get("item_id"), event.get("summary_index"), event.get("content_index"))
            if self.reasoning_key is not None and key != self.reasoning_key:
                out.append(("reasoning", "\n\n"))   # 新的一段摘要,和 parse_response 的拼法一致
            self.reasoning_key = key
            out.append(("reasoning", delta))
        elif kind == "response.function_call_arguments.delta" and isinstance(delta, str) and delta:
            out.append(("tool", delta))
        elif kind == "response.output_item.done" and isinstance(event.get("item"), dict):
            self.items[event.get("output_index", len(self.items))] = event["item"]
        elif kind in ("response.completed", "response.incomplete"):
            self.final = dict(event.get("response") or {})
        elif kind == "response.failed":
            raise StreamError(_error_text((event.get("response") or {}).get("error") or "response.failed"))
        elif kind == "error":
            raise StreamError(_error_text(event.get("error") or event.get("message") or event))
        return out

    def result(self) -> dict[str, Any]:
        out = dict(self.final if self.final is not None else self.response)
        if self.items:
            out["output"] = [self.items[i] for i in sorted(self.items)]
        else:
            out.setdefault("output", [])
        return out

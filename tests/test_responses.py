"""OpenAI Responses 格式(format: responses)。"""

import json

import httpx
import pytest

from cwagent.config import ModelEndpoint, ModelProfile, ProviderConfig
from cwagent.llm import LLMError, Message, ToolCall, complete, list_models
from cwagent.llm.base import ImageInput
from cwagent.llm.responses_format import build_request
from tests.test_llm import TOOL, mock, profile
from tests.test_streaming import sse, stream_response

ARGS = json.dumps({"actions": [{"op": "buy"}]})
REASONING = {"type": "reasoning", "id": "rs_1", "summary": [{"type": "summary_text", "text": "金币 23,"},
                                                            {"type": "summary_text", "text": "商店有那刻夏"}],
             "encrypted_content": "gAAA-secret"}
MESSAGE = {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
           "content": [{"type": "output_text", "text": "先买那刻夏。", "annotations": []}]}
CALL = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "submit_actions",
        "arguments": ARGS, "status": "completed"}
REPLY = {"id": "resp_1", "object": "response", "status": "completed", "model": "m-2026",
         "output": [REASONING, MESSAGE, CALL],
         "usage": {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 64},
                   "output_tokens": 20, "output_tokens_details": {"reasoning_tokens": 12}, "total_tokens": 120}}


def test_request_and_parse():
    http, seen = mock(lambda req, n: httpx.Response(200, json=REPLY))
    p = profile("responses", max_tokens=1000, reasoning_effort="high", extra_headers={"X-Org": "o"})
    resp = complete(p, "系统", "用户", [TOOL], http=http)

    req = seen[0]
    assert str(req.url) == "https://api.example.com/v1/responses"
    assert req.headers["authorization"] == "Bearer sk-test-123456" and req.headers["x-org"] == "o"
    body = json.loads(req.content)
    assert body["instructions"] == "系统" and body["input"] == [{"role": "user", "content": "用户"}]
    assert body["tools"] == [{"type": "function", "name": "submit_actions", "description": "提交动作",
                              "parameters": TOOL.parameters, "strict": False}]
    assert body["tool_choice"] == "auto" and body["max_output_tokens"] == 1000 and body["store"] is False
    assert body["reasoning"] == {"effort": "high", "summary": "auto"}
    assert body["include"] == ["reasoning.encrypted_content"]
    assert "messages" not in body and "max_tokens" not in body

    assert resp.text == "先买那刻夏。" and resp.reasoning == "金币 23,\n\n商店有那刻夏"
    assert resp.tool_calls[0].id == "call_1" and resp.tool_calls[0].arguments == {"actions": [{"op": "buy"}]}
    assert resp.usage.input_tokens == 100 and resp.usage.cache_read_tokens == 64
    assert resp.usage.uncached_input_tokens == 36 and resp.usage.output_tokens == 20
    assert resp.usage.reasoning_tokens == 12
    assert resp.stop_reason == "tool_calls" and resp.model == "m-2026"
    assert resp.message_raw == {"output": [REASONING, MESSAGE, CALL]}


def test_output_items_passed_back_without_ids():
    """不在服务端存对话:下一轮把思考(带加密内容)、正文、函数调用原样传回,去掉 id 和 status。"""
    plain = {"type": "reasoning", "id": "rs_2", "summary": []}      # 没有加密内容的思考项传回也没用
    search = {"type": "web_search_call", "id": "ws_1", "status": "completed"}
    image = ImageInput(data="aGVsbG8=", width=1, height=1)
    msgs = [Message(role="user", content="局面"),
            Message(role="assistant", raw={"output": [plain, REASONING, MESSAGE, CALL, search]}),
            Message(role="tool", content="执行结果", tool_call_id="call_1", images=[image]),
            Message(role="user", content="新局面")]
    _, _, body = build_request(profile("responses"), "s", msgs, [TOOL])
    items = body["input"]
    assert items[1] == {"type": "reasoning", "summary": REASONING["summary"], "encrypted_content": "gAAA-secret"}
    assert items[2] == {"type": "message", "role": "assistant", "content": MESSAGE["content"]}
    assert items[3] == {"type": "function_call", "call_id": "call_1", "name": "submit_actions", "arguments": ARGS}
    assert items[4] == {"type": "function_call_output", "call_id": "call_1", "output": [
        {"type": "input_text", "text": "执行结果"},
        {"type": "input_image", "image_url": "data:image/jpeg;base64,aGVsbG8=", "detail": "auto"}]}
    assert items[5] == {"role": "user", "content": "新局面"} and len(items) == 6


def test_assistant_without_raw_is_rebuilt():
    call = ToolCall(id="c9", name="submit_actions", arguments={"actions": []})
    msgs = [Message(role="assistant", content="想好了", tool_calls=[call]),
            Message(role="tool", content="好", tool_call_id="c9")]
    items = build_request(profile("responses"), "s", msgs, None)[2]["input"]
    assert items == [{"role": "assistant", "content": "想好了"},
                     {"type": "function_call", "call_id": "c9", "name": "submit_actions", "arguments": '{"actions": []}'},
                     {"type": "function_call_output", "call_id": "c9", "output": "好"}]


def test_chat_format_ignores_responses_output():
    """Chat Completions 格式不会把 Responses 的输出项当成 message 传回。"""
    from cwagent.llm import openai_format
    m = Message(role="assistant", content="好", raw={"output": [MESSAGE]})
    body = openai_format.build_request(profile("openai"), "s", [m], None)[2]
    assert body["messages"][1] == {"role": "assistant", "content": "好"}


def test_reasoning_effort():
    def body(effort, extra=None):
        return build_request(profile("responses", reasoning_effort=effort, extra_body=extra or {}), "s", [], None)[2]

    assert "reasoning" not in body(None) and "include" not in body(None)   # 非推理模型收到 reasoning 会报错
    assert body("none")["reasoning"] == {"effort": "none"} and "include" not in body("none")
    # extra_body 里写的摘要档位留着,开局时选的强度盖过写死的
    b = body("low", {"reasoning": {"effort": "high", "summary": "detailed"}, "include": ["message.output_text.logprobs"]})
    assert b["reasoning"] == {"effort": "low", "summary": "detailed"}
    assert b["include"] == ["message.output_text.logprobs", "reasoning.encrypted_content"]
    assert body("medium", {"include": ["reasoning.encrypted_content"]})["include"] == ["reasoning.encrypted_content"]
    assert body(None, {"store": True})["store"] is True


def test_incomplete_refusal_and_bad_arguments():
    incomplete = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
                  "output": [{"type": "function_call", "call_id": "c1", "name": "submit_actions", "arguments": "{bad"}]}
    http, _ = mock(lambda req, n: httpx.Response(200, json=incomplete))
    resp = complete(profile("responses"), "s", "u", [TOOL], http=http)
    assert resp.stop_reason == "max_output_tokens"
    assert resp.tool_calls[0].parse_error and resp.tool_calls[0].raw_arguments == "{bad"

    refusal = {"status": "completed", "output": [{"type": "message", "role": "assistant",
                                                  "content": [{"type": "refusal", "refusal": "不行"}]}]}
    http, _ = mock(lambda req, n: httpx.Response(200, json=refusal))
    with pytest.raises(LLMError, match="refusal"):
        complete(profile("responses"), "s", "u", http=http)

    failed = {"status": "failed", "error": {"code": "server_error", "message": "boom"}, "output": []}
    http, _ = mock(lambda req, n: httpx.Response(200, json=failed))
    with pytest.raises(LLMError, match="boom"):
        complete(profile("responses"), "s", "u", http=http)


def test_stream_rebuilds_the_same_response_and_reports_deltas():
    done_reasoning = {**REASONING, "encrypted_content": "gAAA-complete"}
    events = [
        {"type": "response.created", "response": {"id": "resp_1", "status": "in_progress", "model": "m-2026", "output": []}},
        {"type": "response.output_item.added", "output_index": 0, "item": {**REASONING, "encrypted_content": "gA"}},
        {"type": "response.reasoning_summary_text.delta", "item_id": "rs_1", "output_index": 0, "summary_index": 0,
         "delta": "金币 23,"},
        {"type": "response.reasoning_summary_text.delta", "item_id": "rs_1", "output_index": 0, "summary_index": 1,
         "delta": "商店有那刻夏"},
        {"type": "response.output_item.done", "output_index": 0, "item": done_reasoning},
        {"type": "response.output_text.delta", "item_id": "msg_1", "output_index": 1, "content_index": 0,
         "delta": "先买那刻夏。"},
        {"type": "response.output_item.done", "output_index": 1, "item": MESSAGE},
        {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "output_index": 2, "delta": ARGS[:10]},
        {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "output_index": 2, "delta": ARGS[10:]},
        {"type": "response.output_item.done", "output_index": 2, "item": CALL},
        {"type": "response.completed", "response": {**REPLY, "output": [REASONING, MESSAGE, CALL]}},
    ]
    http, seen = mock(lambda req, n: stream_response(sse(*events)))
    deltas = []
    resp = complete(profile("responses"), "系统", "局面", [TOOL], http=http, on_delta=lambda k, t: deltas.append((k, t)))
    sent = json.loads(seen[0].content)
    assert sent["stream"] is True and "stream_options" not in sent
    assert deltas[0] == ("reset", "")
    assert "".join(t for k, t in deltas if k == "reasoning") == "金币 23,\n\n商店有那刻夏" == resp.reasoning
    assert "".join(t for k, t in deltas if k == "tool") == ARGS
    assert ("text", "先买那刻夏。") in deltas and resp.text == "先买那刻夏。"
    assert resp.tool_calls[0].arguments == {"actions": [{"op": "buy"}]} and resp.stop_reason == "tool_calls"
    assert resp.usage.input_tokens == 100 and resp.usage.cache_read_tokens == 64
    # 思考项的加密内容以 output_item.done 里的为准
    assert resp.message_raw["output"][0]["encrypted_content"] == "gAAA-complete"


def test_stream_failed_event_is_retryable():
    failed = sse({"type": "response.created", "response": {"status": "in_progress", "output": []}},
                 {"type": "response.failed", "response": {"status": "failed", "error": {"code": "server_error",
                                                                                          "message": "过载"}}})
    ok = sse({"type": "response.completed", "response": {**REPLY, "output": [MESSAGE]}})
    http, seen = mock(lambda req, n: stream_response(failed if n == 1 else ok))
    resp = complete(profile("responses"), "s", "u", http=http, on_delta=lambda k, t: None, sleep=lambda s: None)
    assert resp.text == "先买那刻夏。" and len(seen) == 2 and resp.attempts == 2


def test_list_models_responses():
    http, seen = mock(lambda req, n: httpx.Response(200, json={"object": "list", "data": [{"id": "m-a"}]}))
    p = ProviderConfig(name="x", format="responses", base_url="https://api.example.com/v1", api_key="k")
    assert [m.id for m in list_models(p, http=http)] == ["m-a"]
    assert str(seen[0].url) == "https://api.example.com/v1/models" and seen[0].headers["authorization"] == "Bearer k"


def test_provider_config_accepts_responses():
    p = ProviderConfig(name="x", format="responses", base_url="https://api.example.com/v1")
    assert ModelEndpoint.of(p, ModelProfile(name="m", provider="x", model="gpt")).format == "responses"

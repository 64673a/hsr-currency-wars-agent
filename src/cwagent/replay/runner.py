"""离线重发历史决策的原始消息和截图,不执行操作。

支持同时传 ACT_TOOL 和 LOOKUP_TOOL:
- lookup_mode="saved":优先用原对局里保存的查询结果,未命中时标明;
- lookup_mode="live":用回放时本机知识库现查;
- lookup_mode="saved_or_live"(默认):先用当时保存的结果,未命中时回退本机知识库;
- lookup_mode="none":只传 ACT_TOOL(兼容旧回放)。

也支持对同一局面注入改动(system_override / transform),便于做 A/B 对比。
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from .. import paths
from ..brain.screen_agent import ACT_TOOL, LOOKUP_NAMES, LOOKUP_TOOL, LOOKUPS, ScreenAgent, load_rules
from ..config import ModelEndpoint
from ..knowledge.equipment import EquipmentBook
from ..knowledge.guides import GuideAdvisor, brief, card
from ..knowledge.index import NameIndex
from ..llm import ImageInput, Message, Usage, complete
from ..memory import MemoryStore

LookupMode = Literal["saved_or_live", "saved", "live", "none"]
Transform = Callable[[int, str, list[Message]], tuple[str, list[Message]]]


def _inside(run: Path, name: str) -> Path:
    path = (run / name).resolve()
    if run.resolve() not in path.parents:
        raise ValueError("请求路径越过对局目录")
    return path


def load_request(run: Path, name: str) -> tuple[str, list[Message]]:
    request = json.loads(_inside(run, name).read_text(encoding="utf-8"))
    messages = []
    for item in request["messages"]:
        item = dict(item)
        images = []
        for raw in item.pop("images", []):
            raw = dict(raw)
            raw["data"] = base64.b64encode(_inside(run, raw.pop("path")).read_bytes()).decode("ascii")
            images.append(ImageInput.model_validate(raw))
        messages.append(Message.model_validate({**item, "images": images}))
    return request["system"], messages


def _saved_lookups(records: list[dict[str, Any]]) -> dict[tuple[str, str], str]:
    """收集原对局里保存过的 lookup 返回,按 (what, query) 索引(后面的覆盖前面的)。"""
    out: dict[tuple[str, str], str] = {}
    for rec in records:
        for item in (rec.get("decision") or {}).get("lookups") or []:
            what = str(item.get("what") or "").strip()
            query = str(item.get("query") or "").strip()
            if what and "result" in item:
                out[(what, query)] = str(item["result"])
    return out


def build_live_lookup(*, db: Path | None = None, memories=None) -> Callable[[str, str], str]:
    """用本机知识库与记忆构造只读 lookup 函数,供离线回放现查。"""
    db_path = db or paths.knowledge_db()
    guides = GuideAdvisor(db_path) if db_path.exists() else None
    equipment = EquipmentBook(db_path) if db_path.exists() else None
    mems = list(memories) if memories is not None else [m for m, _ in MemoryStore().all()]
    agent = ScreenAgent(ModelEndpoint(name="replay", format="openai"), NameIndex(db_path), mems,
                        load_rules(paths.root() / "knowledge" / "rules.md"), guides)

    def lookup(what: str, query: str) -> str:
        q = (query or "").strip()
        head = f"查{LOOKUP_NAMES.get(what, what)}:{q}"
        if what in ("guides", "guide", "equipment") and guides is None:
            return f"{head}:攻略知识库未同步"
        if what == "guides":
            found = guides.search(q, set())
            if not found:
                return f"{head}:没有找到相关的攻略"
            return f"{head}:找到 {len(found)} 篇\n" + "\n".join(f"- {brief(g, set())}" for g in found)
        if what == "guide":
            g = guides.find(q)
            return f"{head}\n{card(g)}" if g else f"{head}:没有这篇攻略(编号见查攻略的结果)"
        if what == "equipment":
            names = [w for w in re.split(r"[\s,，、;；]+", q) if w]
            lines = equipment.advice(names, top=5) if equipment else []
            return f"{head}\n" + "\n".join(lines) if lines else f"{head}:攻略的最终阵容里没有这些角色"
        if what == "recipe":
            if equipment is None:
                return f"{head}:装备知识库未同步"
            names = list(dict.fromkeys(w for w in re.split(r"[\s,，、;；]+", q) if w))
            if not names:
                return f"{head}:请填写装备成品名"
            lines = []
            for name in names:
                recipes = equipment.recipe(name)
                materials = " 或 ".join(f"{a} + {b}" for a, b in recipes)
                lines.append(f"- {name} = {materials}" if recipes else f"- {name}:知识库未收录合成配方")
            return f"{head}\n" + "\n".join(lines)
        if what == "memory":
            return f"{head}\n{agent.lookup_memory(q)}"
        if what in ("role", "trait"):
            kind = "roles" if what == "role" else "traits"
            names = list(dict.fromkeys(w for w in re.split(r"[\s,，、;；]+", q) if w))
            if not names:
                return f"{head}:请填写{'角色名' if what == 'role' else '羁绊名'}"
            lines = []
            for name in names:
                hits = agent.index.get(name, kind=kind)
                if hits:
                    for e in hits:
                        lines.append(f"- {e.name}:{e.render('full')}")
                else:
                    lines.append(f"- {name}:知识库未收录")
            return f"{head}\n" + "\n".join(lines)
        return f"{head}:不认识要查的内容"

    return lookup


def replay(run: Path, endpoint, *, start: int = 0, end: int | None = None,
           lookup_mode: LookupMode = "saved_or_live",
           lookup_handler: Callable[[str, str], str] | None = None,
           system_override: str | None = None,
           transform: Transform | None = None,
           out_tag: str = "",
           max_lookups: int = LOOKUPS) -> Path:
    if Path(endpoint.name).name != endpoint.name:
        raise ValueError("模型档案名不能包含路径")
    if out_tag and Path(out_tag).name != out_tag:
        raise ValueError("out_tag 不能包含路径")
    records = [json.loads(line) for line in (run / "steps.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    selected = [r for r in records if r.get("request") and r["step"] >= start and (end is None or r["step"] <= end)]
    if not selected:
        raise ValueError("所选范围没有保存原始请求的决策,旧对局无法保证同条件回放")
    saved = _saved_lookups(records) if lookup_mode in ("saved", "saved_or_live") else {}
    live = lookup_handler
    if live is None and lookup_mode in ("live", "saved_or_live"):
        live = build_live_lookup()

    def resolve_lookup(what: str, query: str) -> tuple[str, str]:
        key = (what.strip(), query.strip())
        if lookup_mode in ("saved", "saved_or_live") and key in saved:
            return saved[key], "saved"
        if lookup_mode in ("live", "saved_or_live") and live is not None:
            return live(key[0], key[1]), "live"
        return f"查{LOOKUP_NAMES.get(key[0], key[0])}:{key[1]}(回放未保存此查询结果)", "miss"

    tools = [ACT_TOOL] if lookup_mode == "none" else [ACT_TOOL, LOOKUP_TOOL]
    stem = f"{endpoint.name}-{out_tag}" if out_tag else endpoint.name
    out = run / "replays" / f"{stem}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as target:
        for record in selected:
            system, messages = load_request(run, record["request"])
            if system_override is not None:
                system = system_override
            if transform is not None:
                system, messages = transform(record["step"], system, messages)
            convo = list(messages)
            looks = 0
            lookup_log: list[dict[str, str]] = []
            total_usage: Usage | None = None
            requests = 0
            while True:
                requests += 1
                response = complete(endpoint, system, convo, tools)
                total_usage = (total_usage + response.usage) if total_usage is not None else response.usage
                asked = [c for c in response.tool_calls if c.name == "lookup"]
                if lookup_mode == "none" or not asked or any(c.name == "act" for c in response.tool_calls):
                    break
                convo.append(response.as_message())
                over = looks >= max_lookups
                for c in response.tool_calls:
                    if c.name == "lookup" and looks < max_lookups and not c.parse_error:
                        looks += 1
                        what, query = str(c.arguments.get("what") or ""), str(c.arguments.get("query") or "")
                        result, source = resolve_lookup(what, query)
                        lookup_log.append({"what": what, "query": query, "source": source, "result": result})
                    elif c.name == "lookup":
                        result = c.parse_error or f"这一轮查资料已经 {max_lookups} 次了,请调用 act 给出操作。"
                    else:
                        result = "没有执行"
                    convo.append(Message(role="tool", tool_call_id=c.id, content=result))
                if over:
                    break
            entry: dict[str, Any] = {
                "step": record["step"],
                "request": record["request"],
                "lookup_mode": lookup_mode,
                "requests": requests,
                "usage": total_usage.model_dump() if total_usage else None,
                "response": response.model_dump(exclude={"raw", "message_raw"}),
            }
            if lookup_log:
                entry["lookups"] = lookup_log
            target.write(json.dumps(entry, ensure_ascii=False) + "\n")
            target.flush()
    return out

import json
import os

from cwagent import jsonfile
from cwagent.jsonfile import read_dict, write_atomic
from cwagent.orchestrator.loop import Trace
from cwagent.server.runs import RunStore


def test_meta_merges_and_leaves_no_temp_file(tmp_path):
    trace = Trace(tmp_path / "run")
    trace.meta(profile="p", difficulty="A8-20")
    trace.meta(result="settlement")
    trace.close()
    assert read_dict(tmp_path / "run" / "meta.json") == {"profile": "p", "difficulty": "A8-20", "result": "settlement"}
    assert not (tmp_path / "run" / "meta.json.tmp").exists()


def test_replace_retries_while_target_is_busy(tmp_path, monkeypatch):
    """Windows 上网页正好在读 meta.json 时替换会报 PermissionError,稍等再试。"""
    real = os.replace
    calls = []

    def busy(src, dst):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(jsonfile.os, "replace", busy)
    path = tmp_path / "meta.json"
    write_atomic(path, '{"a": 1}', gap=0)
    assert len(calls) == 3 and read_dict(path) == {"a": 1} and not path.with_name("meta.json.tmp").exists()


def test_falls_back_to_direct_write_when_never_replaceable(tmp_path, monkeypatch):
    def always_busy(src, dst):
        raise PermissionError("in use")

    monkeypatch.setattr(jsonfile.os, "replace", always_busy)
    path = tmp_path / "meta.json"
    write_atomic(path, '{"ended_at": "x"}', attempts=2, gap=0)
    assert read_dict(path) == {"ended_at": "x"} and not path.with_name("meta.json.tmp").exists()


def test_read_dict_tolerates_missing_broken_and_non_object(tmp_path):
    assert read_dict(tmp_path / "none.json") == {}
    (tmp_path / "half.json").write_text('{"profile": "p", "ended', encoding="utf-8")
    assert read_dict(tmp_path / "half.json") == {}
    (tmp_path / "list.json").write_text("[1, 2]", encoding="utf-8")
    assert read_dict(tmp_path / "list.json") == {}


def test_broken_meta_does_not_break_run_list(tmp_path):
    """旧版本被强制结束时可能留下半截 meta.json:对局列表照常列出这一局,其他对局不受影响。"""
    for name, meta in (("20261201-100000_a", '{"profile": "a", "end'), ("20261201-110000_b", '{"profile": "b"}')):
        d = tmp_path / name
        d.mkdir()
        (d / "steps.jsonl").write_text(json.dumps({"step": 1, "screen": "prepare"}) + "\n", encoding="utf-8")
        (d / "meta.json").write_text(meta, encoding="utf-8")
    runs = {r["id"]: r for r in RunStore(tmp_path).list()}
    assert set(runs) == {"20261201-100000_a", "20261201-110000_b"}
    assert runs["20261201-110000_b"]["profile"] == "b"

"""Storage tests use temporary paths and never contact an object store."""

import asyncio
import json
import subprocess
from unittest.mock import Mock

import httpx
import pytest

from tandem.eval import hosted, planner, traces, verify
from tandem.eval.cases import load_cases
from tandem.eval.effects import Effect
from tandem.eval.live_desktop import run_desktop_step
from tandem.eval.workflows import run_workflow


def records(path):
    return [json.loads(f.read_text()) for f in path.rglob("*.jsonl")]


def test_saved_setting_and_per_process_override(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    config = traces.bucket_file()
    config.parent.mkdir()
    config.write_text(str(tmp_path / "persisted") + "\n")
    monkeypatch.delenv("TANDEM_TRACE_BUCKET")
    assert traces.trace_bucket() == str(tmp_path / "persisted")
    monkeypatch.setenv("TANDEM_TRACE_BUCKET", "")
    assert not traces.trace_bucket()
    with traces.recording("ignored"):
        pass
    assert not records(tmp_path)


def test_accumulation_includes_success_stop_and_error(monkeypatch, tmp_path):
    monkeypatch.setenv("TANDEM_TRACE_BUCKET", str(tmp_path))
    plan = dict(task="year-forward", answer='[["Next day",{"day":"2027-01-01"}],["Previous day",{"day":"2026-12-31"}]]')
    start = {"day": "2026-12-31"}
    next_day = {"day": "2027-01-01"}
    for _ in range(2):
        run_workflow(
            plan, Mock(side_effect=[start, next_day]), dispatch=lambda _: True, wait=Mock(side_effect=[next_day, start])
        )
    run_desktop_step("t3-find", lambda: {}, lambda _: pytest.fail("unreadable"))
    with pytest.raises(RuntimeError):
        run_workflow(
            plan,
            Mock(side_effect=[start, next_day]),
            dispatch=lambda _: True,
            wait=Mock(side_effect=[next_day, RuntimeError("unrelated private error details")]),
        )
    rows = records(tmp_path)
    assert len(rows) == len({r["id"] for r in rows}) == 4
    assert all(r["version"] == 1 and r["ended_at"] >= r["started_at"] for r in rows)
    assert sum(r["data"].get("verified", False) for r in rows) == 2
    assert any(r["data"]["run"].get("status") == "unreadable" for r in rows)
    (error,) = [r for r in rows if "error" in r]
    assert error["error"] == "RuntimeError"
    assert error["data"]["run"]["steps"][0]["after"] == next_day
    assert "private error" not in json.dumps(rows)


def test_remote_upload_keeps_a_local_copy_on_failure(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("TANDEM_TRACE_BUCKET", "store:bucket/prefix/")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    upload = Mock(side_effect=[subprocess.CalledProcessError(1, "copyto"), None])
    monkeypatch.setattr(subprocess, "run", upload)
    for n in range(2):
        with traces.recording("example", index=n):
            pass
    (failed,) = records(tmp_path)
    assert failed["data"]["index"] == 0
    assert "upload failed" in capsys.readouterr().err
    for args, _ in upload.call_args_list:
        (cmd,) = args
        assert cmd[:2] == ["rclone", "copyto"] and cmd[3].startswith("store:bucket/prefix/")
        assert cmd[2].split("/")[-1] == cmd[3].split("/")[-1]


def test_model_collectors_preserve_labels_outside_requests(monkeypatch, tmp_path):
    bucket = tmp_path / "bucket"
    monkeypatch.setenv("TANDEM_TRACE_BUCKET", str(bucket))

    async def reply(*args):
        return "answer"

    monkeypatch.setattr(planner, "request_plan", reply)
    asyncio.run(planner.plan("prompt", effort="low"))

    def post(self, url, *, json):
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"model": "example", "usage": {"cost": 0}, "choices": [{"message": {"content": "NONE"}}]},
        )

    monkeypatch.setattr(httpx.Client, "post", post)
    case = load_cases()[0]
    hosted.record(hosted.PLANNER, tmp_path / "selection.jsonl", [case], hosted.selection_request)
    effect = Effect("sample", "before", "after", ("change", "state", "context"), True)
    verify.collect([effect], "model", tmp_path / "verification.jsonl")
    rows = {r["kind"]: r["data"] for r in records(bucket)}
    assert rows["planner"] == dict(model=planner.DEEPSEEK, effort="low", prompt="prompt", answer="answer")
    example = rows["selection"]["examples"][0]
    assert example["gold"] == case.gold and "gold" not in example["request"]
    assert rows["verification"]["examples"][0]["expected"] is True

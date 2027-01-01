from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "daily.yml"


def test_daily_workflow_runs_beijing_9_and_publishes_with_secret():
    text = WORKFLOW.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    # PyYAML YAML 1.1 把未加引号的 on 解析成布尔键 True。
    triggers = data.get("on", data.get(True))
    assert triggers["schedule"][0]["cron"] == "0 1 * * *"
    assert "workflow_dispatch" in triggers
    assert data["permissions"]["contents"] == "write"
    assert data["concurrency"]["group"] == "bangumi-daily"
    assert data["concurrency"]["cancel-in-progress"] is False
    steps = data["jobs"]["run"]["steps"]
    checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout"))
    assert checkout["with"]["ref"] == "main"
    assert checkout["with"]["persist-credentials"] is True
    assert any("fonts-noto-cjk" in str(s.get("run", "")) for s in steps)
    run_step = steps[-1]
    assert run_step["run"] == "python main.py --publish-images"
    assert run_step["env"]["SERVERCHAN_SEND_KEY"] == "${{ secrets.SERVERCHAN_SEND_KEY }}"
    assert "github-actions[bot]" in text

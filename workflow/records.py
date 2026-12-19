"""把A返回的TaskRun保存为可阅读记录，不保存密钥或模型客户端。"""

from dataclasses import asdict
from datetime import datetime
import json
import os
from uuid import uuid4


def run_json(run):
    return json.dumps(asdict(run), ensure_ascii=False, indent=2,
                      default=lambda value: value.isoformat() if isinstance(value, datetime) else str(value))


def save_run(root, run):
    """接收workflow/runtime.py:get_run返回的run，保存到本团队tasks/<task_id>/run.json。"""
    directory = root / "tasks" / run.task_id
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / (".run-" + uuid4().hex)
    try:
        temporary.write_text(run_json(run), encoding="utf-8")
        os.replace(temporary, directory / "run.json")
    finally:
        temporary.unlink(missing_ok=True)

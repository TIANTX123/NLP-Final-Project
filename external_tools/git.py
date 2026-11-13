from pathlib import Path


def simulate_push(script_path: Path, receipt_path: Path) -> Path:
    """写入模拟推送记录，供演示和验收查看。"""
    if not script_path.is_file():
        raise FileNotFoundError(f"找不到待推送脚本：{script_path}")

    with receipt_path.open("x", encoding="utf-8") as receipt:
        receipt.write(f"模拟推送已执行\n脚本：{script_path.name}\n目标：演示仓库\n")
    return receipt_path

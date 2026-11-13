from pathlib import Path


def write_review_report(input_path: Path, output_path: Path) -> Path:
    """读取带标签的影评，写入 Markdown 报告并返回路径。"""
    counts = {"positive": 0, "negative": 0}
    lines = input_path.read_text(encoding="utf-8-sig").splitlines()

    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue

        label, separator, review = line.partition("|")
        label = label.strip()
        if not separator or label not in counts or not review.strip():
            raise ValueError(
                f"{input_path.name} 第 {line_number} 行格式错误。"
                "请使用 positive | 影评 或 negative | 影评。"
            )
        counts[label] += 1

    total = sum(counts.values())
    if total == 0:
        raise ValueError(f"{input_path.name} 中没有影评。")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        "# 影评统计报告\n\n"
        f"- 正面：{counts['positive']} 条\n"
        f"- 负面：{counts['negative']} 条\n"
        f"- 合计：{total} 条\n",
        encoding="utf-8",
    )
    return output_path

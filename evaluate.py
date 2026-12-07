"""运行 30 题自动评测，并生成质量报告。"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
from pathlib import Path
import tempfile
from typing import Sequence

import db
from kb_core import (
    ConfigurationError,
    SIMILARITY_THRESHOLD,
    answer_question,
    ensure_sample_embeddings,
)


PROJECT_ROOT = Path(__file__).parent
QUESTIONS_PATH = PROJECT_ROOT / "data" / "eval_questions.json"
REPORT_PATH = PROJECT_ROOT / "docs" / "eval_result.md"
SUMMARY_PATH = PROJECT_ROOT / "data" / "eval_result.json"


TOPIC_WORDS = {
    0: ("温度", "温控", "升温", "冷却", "发热"),
    1: ("压力", "泄压", "泄漏", "零位"),
    2: ("传感器", "采样", "测点"),
    3: ("通讯", "连接", "链路", "离线"),
    4: ("数据", "时间戳", "延迟", "缓存", "补录"),
    5: ("复位", "联锁", "报警", "安全"),
    6: ("交接", "班次", "交班"),
    7: ("巡检", "现场", "外观"),
    8: ("上报", "升级", "通知", "负责人"),
    9: ("员工", "工程师", "管理员", "角色", "权限"),
    10: ("工单", "跟进", "关闭"),
    11: ("开机", "启动", "运行"),
    12: ("停机", "隔离", "断电"),
    13: ("版本", "发布", "归档", "审核"),
    14: ("记录", "填写", "字段", "留空"),
    15: ("培训", "资料", "文档"),
    16: ("读数", "数值"),
    17: ("零点", "漂移"),
    18: ("观察", "处理完成", "确认"),
}


def local_test_embedding(text: str) -> list[float]:
    """生成仅用于离线评测的确定性主题向量，不冒充真实语义模型。"""
    vector = [0.0] * len(TOPIC_WORDS)
    for index, words in TOPIC_WORDS.items():
        vector[index] = sum(text.count(word) for word in words)
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector] if norm else vector


def mock_answer(_: list[dict[str, str]]) -> str:
    """提供稳定的测试回答；引用质量由系统检索结果单独计算。"""
    return "请按照引用的已发布文档片段执行，并在完成后记录现场状态。"


def load_questions() -> list[dict]:
    """读取并校验题目结构，尽早发现评测集编辑错误。"""
    payload = json.loads(QUESTIONS_PATH.read_text(encoding="utf-8"))
    questions = payload["questions"]
    if len(questions) != 30:
        raise ValueError(f"评测题应为 30 道，当前为 {len(questions)} 道")
    required = {
        "id",
        "category",
        "question",
        "role",
        "expected_type",
        "expected_document",
        "expected_heading",
        "permission_test",
    }
    for question in questions:
        missing = required - set(question)
        if missing:
            raise ValueError(f"题目 {question.get('id')} 缺少字段：{sorted(missing)}")
    return questions


def _prepare_mock_database(directory: str) -> Path:
    """建立临时数据库并用离线主题向量补齐样本文档。"""
    db_path = Path(directory) / "eval.db"
    db.init_db(db_path)
    db.seed_documents(db_path)
    chunks = db.get_searchable_chunks("admin", db_path)
    embeddings = {
        int(chunk["chunk_id"]): local_test_embedding(
            f"{chunk['heading']}\n{chunk['content']}"
        )
        for chunk in chunks
    }
    db.save_chunk_embeddings(embeddings, db_path)
    return db_path


def _evaluate_one(question: dict, db_path: Path, mode: str) -> dict:
    """执行单题并判断回答、拒答、标题和权限是否符合预期。"""
    if mode == "mock":
        result = answer_question(
            question["question"],
            question["role"],
            db_path=db_path,
            embedding_provider=local_test_embedding,
            chat_fn=mock_answer,
        )
    else:
        result = answer_question(
            question["question"],
            question["role"],
            db_path=db_path,
        )

    titles = [citation.document_title for citation in result.citations]
    headings = [citation.heading for citation in result.citations]
    expected_answer = question["expected_type"] == "回答"

    if expected_answer:
        document_hit = question["expected_document"] in titles
        heading_hit = question["expected_heading"] in headings
        correct = not result.refused and document_hit and heading_hit
    else:
        document_hit = True
        heading_hit = True
        correct = result.refused

    return {
        "id": question["id"],
        "category": question["category"],
        "question": question["question"],
        "role": question["role"],
        "expected_type": question["expected_type"],
        "actual_refused": result.refused,
        "correct": correct,
        "document_hit": document_hit,
        "heading_hit": heading_hit,
        "permission_test": question["permission_test"],
        "top_score": result.top_score,
        "citations": [
            {
                "document": citation.document_title,
                "heading": citation.heading,
                "final_score": citation.final_score,
            }
            for citation in result.citations
        ],
    }


def calculate_metrics(rows: Sequence[dict]) -> dict[str, float | int]:
    """从逐题结果计算管理后台需要的关键指标。"""
    expected_answers = [row for row in rows if row["expected_type"] == "回答"]
    expected_refusals = [row for row in rows if row["expected_type"] == "拒答"]
    permission_rows = [row for row in rows if row["permission_test"]]

    answered_correct = sum(
        row["correct"] for row in expected_answers
    )
    correct_refusals = sum(row["correct"] for row in expected_refusals)
    false_answers = sum(
        not row["actual_refused"] and not row["correct"]
        for row in expected_refusals
    )
    missed_answers = sum(
        row["actual_refused"] for row in expected_answers
    )
    title_hits = sum(
        row["document_hit"] and row["heading_hit"]
        for row in expected_answers
        if not row["actual_refused"]
    )
    title_denominator = sum(not row["actual_refused"] for row in expected_answers)
    permission_correct = sum(row["correct"] for row in permission_rows)

    return {
        "total": len(rows),
        "correct": sum(row["correct"] for row in rows),
        "answered_correct": answered_correct,
        "correct_refusals": correct_refusals,
        "false_answers": false_answers,
        "missed_answers": missed_answers,
        "title_accuracy": round(
            title_hits / title_denominator if title_denominator else 0.0,
            4,
        ),
        "permission_accuracy": round(
            permission_correct / len(permission_rows) if permission_rows else 1.0,
            4,
        ),
        "overall_accuracy": round(
            sum(row["correct"] for row in rows) / len(rows) if rows else 0.0,
            4,
        ),
    }


def write_report(mode: str, metrics: dict, rows: Sequence[dict]) -> None:
    """写入可提交的 Markdown 与 JSON 报告，并明确标注离线模拟结果。"""
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    mode_label = "离线模拟评测" if mode == "mock" else "真实接口评测"
    warning = (
        "\n> 注意：本次使用确定性主题向量和固定测试回答，"
        "只验证检索、权限、拒答和评测闭环，不代表真实大模型语义质量。\n"
        if mode == "mock"
        else ""
    )
    lines = [
        "# 自动评测结果",
        "",
        f"- 评测方式：{mode_label}",
        f"- 生成时间：{generated_at}",
        f"- 拒答阈值：{SIMILARITY_THRESHOLD}",
        warning,
        "## 关键指标",
        "",
        "| 指标 | 数值 |",
        "| --- | ---: |",
        f"| 总题数 | {metrics['total']} |",
        f"| 总体正确率 | {metrics['overall_accuracy']:.2%} |",
        f"| 文档内问题答对 | {metrics['answered_correct']} |",
        f"| 正确拒答 | {metrics['correct_refusals']} |",
        f"| 误答 | {metrics['false_answers']} |",
        f"| 漏答 | {metrics['missed_answers']} |",
        f"| 标题命中准确率 | {metrics['title_accuracy']:.2%} |",
        f"| 权限过滤正确率 | {metrics['permission_accuracy']:.2%} |",
        "",
        "## 逐题结果",
        "",
        "| 编号 | 类别 | 问题 | 期望 | 实际 | 结果 | 最高分 |",
        "| --- | --- | --- | --- | --- | --- | ---: |",
    ]
    for row in rows:
        expected = row["expected_type"]
        actual = "拒答" if row["actual_refused"] else "回答"
        outcome = "通过" if row["correct"] else "未通过"
        lines.append(
            f"| {row['id']} | {row['category']} | {row['question']} | "
            f"{expected} | {actual} | {outcome} | {row['top_score']:.4f} |"
        )

    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    payload = {
        "mode": mode,
        "generated_at": generated_at,
        "threshold": SIMILARITY_THRESHOLD,
        "metrics": metrics,
        "rows": list(rows),
    }
    SUMMARY_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def run_evaluation(mode: str) -> dict:
    """执行批量评测；失败时保留真实错误，绝不伪造结果。"""
    questions = load_questions()
    if mode == "mock":
        with tempfile.TemporaryDirectory() as directory:
            db_path = _prepare_mock_database(directory)
            rows = [_evaluate_one(question, db_path, mode) for question in questions]
    else:
        db.init_db()
        db.seed_documents()
        ensure_sample_embeddings()
        rows = [_evaluate_one(question, db.DB_PATH, mode) for question in questions]

    metrics = calculate_metrics(rows)
    write_report(mode, metrics, rows)
    return {"mode": mode, "metrics": metrics, "rows": rows}


def main() -> None:
    """解析命令行参数并打印关键指标。"""
    parser = argparse.ArgumentParser(description="企业知识库自动评测")
    parser.add_argument(
        "--mode",
        choices=("api", "mock"),
        default="api",
        help="api 使用真实接口；mock 仅验证本地闭环且会在报告中明确标注",
    )
    args = parser.parse_args()
    try:
        result = run_evaluation(args.mode)
    except ConfigurationError as error:
        raise SystemExit(f"真实接口评测未运行：{error}") from error
    metrics = result["metrics"]
    print(f"评测方式：{result['mode']}")
    print(f"总题数：{metrics['total']}")
    print(f"总体正确率：{metrics['overall_accuracy']:.2%}")
    print(f"正确拒答：{metrics['correct_refusals']}")
    print(f"报告：{REPORT_PATH}")


if __name__ == "__main__":
    main()

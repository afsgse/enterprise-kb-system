from pathlib import Path
import json
import os
from tempfile import TemporaryDirectory
from unittest.mock import patch

import db
from evaluate import local_test_embedding, mock_answer
from kb_core import (
    ConfigurationError,
    answer_question,
    count_all_sections,
    get_section_counts,
    ingest_uploaded_document,
    parse_markdown_sections,
    parse_uploaded_document,
    search_chunks,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"


def test_document_sections_meet_minimums():
    counts = get_section_counts(DATA_DIR)
    assert counts["equipment_manual.md"] >= 24
    assert counts["operation_guide.md"] >= 20
    assert counts["faq.md"] >= 16


def test_total_sections_at_least_sixty():
    assert count_all_sections(DATA_DIR) >= 60


def test_every_section_has_unique_heading_and_content():
    for filename in get_section_counts(DATA_DIR):
        sections = parse_markdown_sections(DATA_DIR / filename)
        headings = [section.heading for section in sections]
        assert len(headings) == len(set(headings))
        assert all(section.content for section in sections)


def test_eval_question_file_has_required_distribution():
    payload = json.loads((DATA_DIR / "eval_questions.json").read_text(encoding="utf-8"))
    assert len(payload["questions"]) == 30
    assert sum(q["category"] == "文档内" for q in payload["questions"]) == 20
    assert sum(q["category"] == "相似干扰" for q in payload["questions"]) == 5
    assert sum(q["category"] == "文档外" for q in payload["questions"]) == 5


def _seeded_database():
    temporary_directory = TemporaryDirectory()
    db_path = Path(temporary_directory.name) / "test.db"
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
    return temporary_directory, db_path


def test_similar_distractor_hits_correct_heading():
    temporary_directory, db_path = _seeded_database()
    with temporary_directory:
        results = search_chunks(
            "温度异常和温度传感器异常有什么区别？",
            "engineer",
            db_path=db_path,
            embedding_provider=local_test_embedding,
        )
        assert results
        assert results[0]["heading"] == "温度异常与温度传感器异常如何区分"


def test_out_of_document_question_is_refused():
    temporary_directory, db_path = _seeded_database()
    with temporary_directory:
        result = answer_question(
            "差旅报销需要准备哪些票据？",
            "employee",
            db_path=db_path,
            embedding_provider=local_test_embedding,
            chat_fn=mock_answer,
        )
        assert result.refused
        assert not result.citations
        assert result.answer == "文档里没有相关内容，我不知道。"


def test_permission_changes_availability_of_equipment_answer():
    temporary_directory, db_path = _seeded_database()
    with temporary_directory:
        employee_result = answer_question(
            "压力传感器零点漂移怎么处理？",
            "employee",
            db_path=db_path,
            embedding_provider=local_test_embedding,
            chat_fn=mock_answer,
        )
        engineer_result = answer_question(
            "压力传感器零点漂移怎么处理？",
            "engineer",
            db_path=db_path,
            embedding_provider=local_test_embedding,
            chat_fn=mock_answer,
        )
        assert employee_result.refused
        assert not engineer_result.refused
        assert engineer_result.citations
        assert "参考来源：" in engineer_result.answer


def test_uploaded_version_starts_in_review_and_archives_old_version():
    temporary_directory, db_path = _seeded_database()
    with temporary_directory:
        content = "# 测试文档\n\n## 示例步骤\n\n先检查，再记录，最后确认。"
        first = ingest_uploaded_document(
            "demo.md",
            content.encode("utf-8"),
            "版本测试文档",
            "运行部",
            ("employee", "admin"),
            db_path=db_path,
            embedding_provider=local_test_embedding,
        )
        second = ingest_uploaded_document(
            "demo.md",
            content.replace("先检查", "先核对").encode("utf-8"),
            "版本测试文档",
            "运行部",
            ("employee", "admin"),
            db_path=db_path,
            embedding_provider=local_test_embedding,
        )
        documents = [
            item
            for item in db.list_documents(db_path=db_path)
            if item["title"] == "版本测试文档"
        ]
        assert first["version"] == 1
        assert second["version"] == 2
        assert {item["status"] for item in documents} == {"archived", "review"}


def test_missing_api_key_returns_configuration_error():
    with patch.dict(
        os.environ,
        {"API_KEY": "", "EMBEDDING_MODEL": "", "CHAT_MODEL": "", "BASE_URL": ""},
        clear=False,
    ):
        try:
            ingest_uploaded_document(
                "demo.md",
                b"# Demo\n\n## Section\n\nContent",
                "Demo",
                "Training",
                ("admin",),
            )
        except ConfigurationError as error:
            assert "API_KEY" in str(error)
        else:
            raise AssertionError("缺少 API_KEY 时应返回配置错误")


def test_txt_and_csv_upload_parsers_keep_source_structure():
    text_sections = parse_uploaded_document(
        "notes.txt",
        "第一段说明\n\n第二段说明".encode("utf-8"),
    )
    csv_sections = parse_uploaded_document(
        "records.csv",
        "设备,现象,处理\n示例设备,读数跳变,记录并上报".encode("utf-8"),
    )
    assert len(text_sections) == 2
    assert len(csv_sections) == 1
    assert "设备: 示例设备" in csv_sections[0].content

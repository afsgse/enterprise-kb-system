from pathlib import Path
from tempfile import TemporaryDirectory

from db import (
    get_searchable_chunks,
    init_db,
    list_documents,
    seed_documents,
    update_document_status,
)
from kb_core import ROLE_LABELS


def test_exactly_three_simulated_roles_exist():
    assert set(ROLE_LABELS) == {"employee", "engineer", "admin"}


def test_roles_have_chinese_labels():
    assert set(ROLE_LABELS.values()) == {"员工", "工程师", "管理员"}


def _fresh_database():
    temporary_directory = TemporaryDirectory()
    db_path = Path(temporary_directory.name) / "test.db"
    init_db(db_path)
    seed_documents(db_path)
    return temporary_directory, db_path


def test_only_published_documents_are_searchable():
    temporary_directory, db_path = _fresh_database()
    with temporary_directory:
        equipment = next(
            item
            for item in list_documents(db_path=db_path)
            if item["title"] == "设备异常处理手册"
        )
        update_document_status(equipment["id"], "review", db_path)
        source_paths = {
            Path(chunk["source_path"]).name
            for chunk in get_searchable_chunks("engineer", db_path)
        }
        assert "equipment_manual.md" not in source_paths


def test_employee_cannot_search_engineer_only_document():
    temporary_directory, db_path = _fresh_database()
    with temporary_directory:
        source_paths = {
            Path(chunk["source_path"]).name
            for chunk in get_searchable_chunks("employee", db_path)
        }
        assert "equipment_manual.md" not in source_paths
        assert "operation_guide.md" in source_paths


def test_archived_documents_are_not_searchable():
    temporary_directory, db_path = _fresh_database()
    with temporary_directory:
        faq = next(
            item
            for item in list_documents(db_path=db_path)
            if item["title"] == "新员工常见问题"
        )
        update_document_status(faq["id"], "archived", db_path)
        source_paths = {
            Path(chunk["source_path"]).name
            for chunk in get_searchable_chunks("employee", db_path)
        }
        assert "faq.md" not in source_paths

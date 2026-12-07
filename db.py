"""SQLite 数据层：保存文档、片段、审计日志和模拟工单。"""

from __future__ import annotations

import csv
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Iterable, Iterator, Mapping, Sequence

from kb_core import ROLE_LABELS, parse_markdown_sections


PROJECT_ROOT = Path(__file__).parent
DB_PATH = PROJECT_ROOT / "data" / "enterprise_kb.db"
DATA_DIR = PROJECT_ROOT / "data"

DOCUMENT_STATUSES = ("draft", "review", "published", "archived")

# 样例文档均为虚构内容；设备手册只给工程师和管理员，用于演示权限差异。
DOCUMENT_SEEDS = (
    {
        "filename": "equipment_manual.md",
        "title": "设备异常处理手册",
        "department": "工程部",
        "visible_roles": "engineer,admin",
    },
    {
        "filename": "operation_guide.md",
        "title": "日常操作流程",
        "department": "运行部",
        "visible_roles": "employee,engineer,admin",
    },
    {
        "filename": "faq.md",
        "title": "新员工常见问题",
        "department": "培训部",
        "visible_roles": "employee,engineer,admin",
    },
)


def _now_iso() -> str:
    """生成统一、可排序的 UTC 时间，方便审计和文档更新时间展示。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _validate_role(role: str) -> None:
    """阻止拼写错误的角色混入权限查询，避免出现意外可见范围。"""
    if role not in ROLE_LABELS:
        allowed = "、".join(ROLE_LABELS)
        raise ValueError(f"未知角色 {role!r}，可选值为：{allowed}")


def _normalize_visible_roles(roles: str | Iterable[str]) -> str:
    """把角色集合统一成无空格逗号串，并在写库前校验。"""
    if isinstance(roles, str):
        candidates = [item.strip() for item in roles.split(",")]
    else:
        candidates = [item.strip() for item in roles]
    normalized = list(dict.fromkeys(item for item in candidates if item))
    if not normalized:
        raise ValueError("visible_roles 不能为空")
    for role in normalized:
        _validate_role(role)
    return ",".join(normalized)


def _resolve_db_path(db_path: str | Path | None) -> Path:
    """集中解析数据库位置，并确保父目录存在。"""
    path = Path(db_path) if db_path is not None else DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def _connect(db_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    """统一管理连接、外键和事务，保证调用方不会忘记提交。"""
    path = _resolve_db_path(db_path)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def init_db(db_path: str | Path | None = None) -> Path:
    """创建四张业务表和必要索引；重复执行不会破坏已有数据。"""
    path = _resolve_db_path(db_path)
    schema = """
    CREATE TABLE IF NOT EXISTS documents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        department TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft'
            CHECK (status IN ('draft', 'review', 'published', 'archived')),
        version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
        visible_roles TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        source_path TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS chunks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        document_id INTEGER NOT NULL,
        heading TEXT NOT NULL,
        paragraph_no INTEGER NOT NULL,
        content TEXT NOT NULL,
        embedding_json TEXT,
        FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS audit_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        role TEXT NOT NULL,
        question TEXT NOT NULL,
        hit_document_ids TEXT NOT NULL DEFAULT '[]',
        refused INTEGER NOT NULL DEFAULT 0 CHECK (refused IN (0, 1)),
        created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS tickets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticket_no TEXT NOT NULL UNIQUE,
        question TEXT NOT NULL,
        department TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT '待处理',
        assignee TEXT NOT NULL DEFAULT '待分配',
        created_at TEXT NOT NULL
    );

    CREATE INDEX IF NOT EXISTS idx_documents_status
        ON documents(status);
    CREATE INDEX IF NOT EXISTS idx_chunks_document
        ON chunks(document_id);
    CREATE INDEX IF NOT EXISTS idx_audit_created
        ON audit_logs(created_at DESC);
    CREATE INDEX IF NOT EXISTS idx_tickets_created
        ON tickets(created_at DESC);
    """
    with _connect(path) as connection:
        connection.executescript(schema)
    return path


def seed_documents(db_path: str | Path | None = None) -> dict[str, int]:
    """把三份样例文档及片段写入数据库，重复调用时跳过已有版本。"""
    path = init_db(db_path)
    inserted_documents = 0
    inserted_chunks = 0
    timestamp = _now_iso()

    with _connect(path) as connection:
        for seed in DOCUMENT_SEEDS:
            source_path = DATA_DIR / seed["filename"]
            existing = connection.execute(
                """
                SELECT id FROM documents
                WHERE title = ? AND version = 1
                LIMIT 1
                """,
                (seed["title"],),
            ).fetchone()
            if existing is not None:
                continue

            cursor = connection.execute(
                """
                INSERT INTO documents (
                    title, department, status, version,
                    visible_roles, updated_at, source_path
                ) VALUES (?, ?, 'published', 1, ?, ?, ?)
                """,
                (
                    seed["title"],
                    seed["department"],
                    seed["visible_roles"],
                    timestamp,
                    str(source_path),
                ),
            )
            document_id = int(cursor.lastrowid)
            sections = parse_markdown_sections(source_path)
            connection.executemany(
                """
                INSERT INTO chunks (
                    document_id, heading, paragraph_no, content, embedding_json
                ) VALUES (?, ?, ?, ?, NULL)
                """,
                [
                    (
                        document_id,
                        section.heading,
                        section.paragraph_no,
                        section.content,
                    )
                    for section in sections
                ],
            )
            inserted_documents += 1
            inserted_chunks += len(sections)

    return {
        "documents": inserted_documents,
        "chunks": inserted_chunks,
    }


def seed_tickets(db_path: str | Path | None = None) -> int:
    """导入 8 条模拟工单；已有工单号会被跳过。"""
    path = init_db(db_path)
    csv_path = DATA_DIR / "tickets_seed.csv"
    inserted = 0
    with csv_path.open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))

    with _connect(path) as connection:
        for row in rows:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO tickets (
                    ticket_no, question, department, status, assignee, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    row["工单号"],
                    row["问题"],
                    row["部门"],
                    row["状态"],
                    row["处理人"],
                    row["创建时间"],
                ),
            )
            inserted += cursor.rowcount
    return inserted


def add_document_version(
    title: str,
    department: str,
    visible_roles: str | Iterable[str],
    source_path: str,
    sections,
    embeddings: Sequence[Sequence[float] | None],
    db_path: str | Path | None = None,
) -> dict[str, int | str]:
    """新增一个待审核文档版本，并把同名的旧版本统一归档。"""
    if not sections:
        raise ValueError("文档没有可入库片段")
    if len(sections) != len(embeddings):
        raise ValueError("片段数量与向量数量不一致")

    path = init_db(db_path)
    normalized_roles = _normalize_visible_roles(visible_roles)
    timestamp = _now_iso()

    with _connect(path) as connection:
        row = connection.execute(
            "SELECT COALESCE(MAX(version), 0) FROM documents WHERE title = ?",
            (title.strip(),),
        ).fetchone()
        version = int(row[0]) + 1

        if version > 1:
            connection.execute(
                """
                UPDATE documents
                SET status = 'archived', updated_at = ?
                WHERE title = ?
                """,
                (timestamp, title.strip()),
            )

        cursor = connection.execute(
            """
            INSERT INTO documents (
                title, department, status, version,
                visible_roles, updated_at, source_path
            ) VALUES (?, ?, 'review', ?, ?, ?, ?)
            """,
            (
                title.strip(),
                department.strip(),
                version,
                normalized_roles,
                timestamp,
                source_path,
            ),
        )
        document_id = int(cursor.lastrowid)
        connection.executemany(
            """
            INSERT INTO chunks (
                document_id, heading, paragraph_no, content, embedding_json
            ) VALUES (?, ?, ?, ?, ?)
            """,
            [
                (
                    document_id,
                    section.heading,
                    section.paragraph_no,
                    section.content,
                    json.dumps(list(embedding), ensure_ascii=False)
                    if embedding is not None
                    else None,
                )
                for section, embedding in zip(sections, embeddings, strict=True)
            ],
        )

    return {
        "document_id": document_id,
        "version": version,
        "chunks": len(sections),
    }


def save_chunk_embeddings(
    embeddings: Mapping[int, Sequence[float]],
    db_path: str | Path | None = None,
) -> int:
    """批量保存片段向量，避免每个片段单独提交一次事务。"""
    with _connect(db_path) as connection:
        rows = [
            (json.dumps(list(vector), ensure_ascii=False), chunk_id)
            for chunk_id, vector in embeddings.items()
        ]
        before = connection.total_changes
        connection.executemany(
            "UPDATE chunks SET embedding_json = ? WHERE id = ?",
            rows,
        )
        changed = connection.total_changes - before
    return changed


def list_documents(
    role: str | None = None,
    db_path: str | Path | None = None,
) -> list[dict]:
    """列出文档；传入角色时只返回该角色可见的已发布文档。"""
    query = """
        SELECT id, title, department, status, version,
               visible_roles, updated_at, source_path
        FROM documents
    """
    params: tuple[str, ...] = ()
    if role is not None:
        _validate_role(role)
        query += """
            WHERE status = 'published'
              AND ',' || visible_roles || ',' LIKE ?
        """
        params = (f"%,{role},%",)
    query += " ORDER BY updated_at DESC, id DESC"

    with _connect(db_path) as connection:
        rows = connection.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def get_document(
    document_id: int,
    db_path: str | Path | None = None,
) -> dict | None:
    """按主键读取文档详情，供审核和版本展示使用。"""
    with _connect(db_path) as connection:
        row = connection.execute(
            """
            SELECT id, title, department, status, version,
                   visible_roles, updated_at, source_path
            FROM documents
            WHERE id = ?
            """,
            (document_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def update_document_status(
    document_id: int,
    new_status: str,
    db_path: str | Path | None = None,
) -> bool:
    """更新发布状态；状态值受数据库约束，避免写入未知状态。"""
    if new_status not in DOCUMENT_STATUSES:
        raise ValueError(
            f"未知文档状态 {new_status!r}，可选值为：{'、'.join(DOCUMENT_STATUSES)}"
        )
    with _connect(db_path) as connection:
        cursor = connection.execute(
            """
            UPDATE documents
            SET status = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_status, _now_iso(), document_id),
        )
    return cursor.rowcount > 0


def get_searchable_chunks(
    role: str,
    db_path: str | Path | None = None,
) -> list[dict]:
    """先按角色和发布状态过滤，再返回可参与检索的文档片段。"""
    _validate_role(role)
    query = """
        SELECT
            c.id AS chunk_id,
            c.heading,
            c.paragraph_no,
            c.content,
            c.embedding_json,
            d.id AS document_id,
            d.title AS document_title,
            d.department,
            d.version,
            d.source_path
        FROM chunks AS c
        JOIN documents AS d ON d.id = c.document_id
        WHERE d.status = 'published'
          AND ',' || d.visible_roles || ',' LIKE ?
        ORDER BY d.id, c.paragraph_no
    """
    with _connect(db_path) as connection:
        rows = connection.execute(query, (f"%,{role},%",)).fetchall()
    return [dict(row) for row in rows]


def get_chunks_missing_embeddings(
    db_path: str | Path | None = None,
) -> list[dict]:
    """挑出尚未向量化的片段，供首次配置接口后补齐样例向量。"""
    with _connect(db_path) as connection:
        rows = connection.execute(
            """
            SELECT id AS chunk_id, heading, content
            FROM chunks
            WHERE embedding_json IS NULL
            ORDER BY id
            """
        ).fetchall()
    return [dict(row) for row in rows]


def add_audit_log(
    role: str,
    question: str,
    hit_document_ids: Iterable[int],
    refused: bool,
    db_path: str | Path | None = None,
) -> int:
    """记录一次问答及命中结果，为后续拒答率和审计页面提供数据。"""
    _validate_role(role)
    with _connect(db_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO audit_logs (
                role, question, hit_document_ids, refused, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                role,
                question.strip(),
                json.dumps(sorted(set(hit_document_ids)), ensure_ascii=False),
                int(refused),
                _now_iso(),
            ),
        )
    return int(cursor.lastrowid)


def list_audit_logs(
    limit: int = 100,
    db_path: str | Path | None = None,
) -> list[dict]:
    """读取最近的审计记录，并把命中文档 ID 转回整数列表。"""
    with _connect(db_path) as connection:
        rows = connection.execute(
            """
            SELECT id, role, question, hit_document_ids, refused, created_at
            FROM audit_logs
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()

    result = []
    for row in rows:
        item = dict(row)
        item["hit_document_ids"] = json.loads(item["hit_document_ids"])
        item["refused"] = bool(item["refused"])
        result.append(item)
    return result


def create_ticket(
    question: str,
    department: str,
    status: str = "待处理",
    assignee: str = "待分配",
    db_path: str | Path | None = None,
) -> str:
    """把未解决问题写成模拟工单，并生成易读的连续工单号。"""
    created_at = _now_iso()
    with _connect(db_path) as connection:
        row = connection.execute(
            "SELECT COALESCE(MAX(id), 0) + 1 AS next_id FROM tickets"
        ).fetchone()
        ticket_no = f"KB-{datetime.now().year}-{int(row['next_id']):06d}"
        connection.execute(
            """
            INSERT INTO tickets (
                ticket_no, question, department, status, assignee, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                ticket_no,
                question.strip(),
                department.strip(),
                status.strip(),
                assignee.strip(),
                created_at,
            ),
        )
    return ticket_no


def list_tickets(db_path: str | Path | None = None) -> list[dict]:
    """按创建时间倒序列出模拟工单，供工单页面和测试使用。"""
    with _connect(db_path) as connection:
        rows = connection.execute(
            """
            SELECT id, ticket_no, question, department,
                   status, assignee, created_at
            FROM tickets
            ORDER BY created_at DESC, id DESC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def get_dashboard_counts(db_path: str | Path | None = None) -> dict[str, int]:
    """汇总文档、片段、审计和工单数量，供管理页面快速展示。"""
    with _connect(db_path) as connection:
        row = connection.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM documents) AS documents,
                (SELECT COUNT(*) FROM chunks) AS chunks,
                (SELECT COUNT(*) FROM audit_logs) AS audits,
                (SELECT COUNT(*) FROM tickets) AS tickets
            """
        ).fetchone()
    return {key: int(row[key]) for key in ("documents", "chunks", "audits", "tickets")}


def get_refusal_rate(db_path: str | Path | None = None) -> float:
    """计算历史提问的拒答比例，没有记录时返回 0。"""
    with _connect(db_path) as connection:
        row = connection.execute(
            """
            SELECT COUNT(*) AS total, COALESCE(SUM(refused), 0) AS refused
            FROM audit_logs
            """
        ).fetchone()
    total = int(row["total"])
    return int(row["refused"]) / total if total else 0.0

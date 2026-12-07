"""企业知识库系统仿真版的 Streamlit 内部系统界面。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import streamlit as st

import db
from kb_core import (
    ROLE_LABELS,
    ConfigurationError,
    answer_question,
    ensure_sample_embeddings,
    get_api_config,
    ingest_uploaded_document,
)


PROJECT_ROOT = Path(__file__).parent
SUMMARY_PATH = PROJECT_ROOT / "data" / "eval_result.json"
CONFIG_KEYS = ("API_KEY", "BASE_URL", "CHAT_MODEL", "EMBEDDING_MODEL")


def apply_streamlit_secrets() -> None:
    """把云端 Secrets 注入进程环境，本地仍可继续使用 .env。"""
    try:
        secrets = st.secrets
    except Exception:
        return
    for key in CONFIG_KEYS:
        if not os.getenv(key) and key in secrets:
            os.environ[key] = str(secrets[key])

st.set_page_config(
    page_title="企业知识库系统",
    page_icon="📚",
    layout="wide",
    initial_sidebar_state="expanded",
)

apply_streamlit_secrets()
db.init_db()
db.seed_documents()
db.seed_tickets()

if "role" not in st.session_state:
    st.session_state.role = "employee"
if "last_question" not in st.session_state:
    st.session_state.last_question = ""
if "last_department" not in st.session_state:
    st.session_state.last_department = "运行部"


def role_name(role_key: str) -> str:
    """把内部角色键转换成面向用户的中文名称。"""
    return ROLE_LABELS[role_key]


with st.sidebar:
    st.header("企业知识库")
    st.caption("仿真内部系统 / 非真实生产数据")
    selected_role = st.selectbox(
        "当前角色",
        options=list(ROLE_LABELS),
        index=list(ROLE_LABELS).index(st.session_state.role),
        format_func=role_name,
    )
    st.session_state.role = selected_role
    page = st.radio(
        "导航",
        ("智能问答", "文档中心", "工单列表", "审计日志", "管理后台"),
    )
    st.divider()
    config = get_api_config()
    if config["API_KEY"] == "已配置":
        st.success("兼容接口已配置")
    else:
        st.warning("未配置接口，问答和真实向量化暂不可用。")
    with st.expander("配置状态"):
        for name, status in config.items():
            st.write(f"{name}：{status}")


st.title("企业知识库系统")
st.caption(
    f"当前角色：{role_name(st.session_state.role)}　|　"
    "只检索当前角色可见的已发布文档"
)


def display_citations(citations: list[dict]) -> None:
    """用表格和可展开原文展示回答依据。"""
    st.subheader("引用来源")
    if not citations:
        st.caption("本次没有引用来源。")
        return
    st.dataframe(
        [
            {
                "文档": citation["document_title"],
                "部门": citation["department"],
                "标题": citation["heading"],
                "段落": citation["paragraph_no"],
                "版本": citation["version"],
                "向量分": citation["vector_score"],
                "关键词分": citation["keyword_score"],
                "最终分": citation["final_score"],
            }
            for citation in citations
        ],
        use_container_width=True,
        hide_index=True,
    )
    for index, citation in enumerate(citations, start=1):
        with st.expander(
            f"来源 {index}：{citation['document_title']} / {citation['heading']}"
        ):
            st.write(citation["excerpt"])


if page == "智能问答":
    st.header("智能问答")
    examples = {
        "employee": [
            "交接班记录有哪些必填信息？",
            "页面查不到内容怎么办？",
            "为什么旧版本文档不能引用？",
        ],
        "engineer": [
            "温度异常和温度传感器异常有什么区别？",
            "通讯中断恢复后要核对哪些内容？",
            "复位后仍报警怎么处理？",
        ],
        "admin": [
            "为什么不能绕过温度和压力联锁？",
            "审核中的文档什么时候可以发布？",
            "异常处理完成后还要观察多久？",
        ],
    }
    example_columns = st.columns(3)
    for index, example in enumerate(examples[st.session_state.role]):
        if example_columns[index].button(example, use_container_width=True):
            st.session_state.last_question = example

    question = st.text_area(
        "输入问题",
        value=st.session_state.last_question,
        height=100,
        placeholder="例如：压力突然下降并伴随报警时怎么处理？",
    )
    ask_column, clear_column = st.columns([1, 5])
    ask_clicked = ask_column.button("提问", type="primary", use_container_width=True)
    if clear_column.button("清空上次结果"):
        st.session_state.pop("answer_result", None)

    if ask_clicked:
        if not question.strip():
            st.error("问题不能为空。")
        else:
            st.session_state.last_question = question.strip()
            if get_api_config()["API_KEY"] == "已配置":
                try:
                    ensure_sample_embeddings()
                except Exception as error:
                    st.error(f"样例文档向量化失败：{error}")
            try:
                result = answer_question(question.strip(), st.session_state.role)
            except ConfigurationError as error:
                st.error(f"{error} 请复制 .env.example 为 .env，填写后再试。")
            except Exception as error:
                st.error(f"问答执行失败：{error}")
            else:
                st.session_state.answer_result = result.to_dict()
                st.session_state.last_department = (
                    result.citations[0].department
                    if result.citations
                    else "运行部"
                )

    result = st.session_state.get("answer_result")
    if result:
        st.subheader("回答")
        if result["refused"]:
            st.warning(result["answer"])
        else:
            st.success(result["answer"])
        score_columns = st.columns(3)
        score_columns[0].metric("最高最终分", f"{result['top_score']:.4f}")
        score_columns[1].metric("是否拒答", "是" if result["refused"] else "否")
        score_columns[2].metric("引用数量", len(result["citations"]))
        display_citations(result["citations"])

        if result["refused"] and st.button("将当前问题生成工单"):
            ticket_no = db.create_ticket(
                st.session_state.last_question,
                st.session_state.last_department,
            )
            st.success(f"已生成模拟工单：{ticket_no}")


elif page == "文档中心":
    st.header("文档中心")
    documents = db.list_documents(
        role=None if st.session_state.role == "admin" else st.session_state.role
    )
    st.dataframe(
        [
            {
                "标题": document["title"],
                "部门": document["department"],
                "状态": document["status"],
                "版本": document["version"],
                "可见角色": document["visible_roles"],
                "更新时间": document["updated_at"],
            }
            for document in documents
        ],
        use_container_width=True,
        hide_index=True,
    )

    if st.session_state.role == "admin":
        st.subheader("发布审核")
        review_documents = [
            document for document in documents if document["status"] == "review"
        ]
        if review_documents:
            selected_document = st.selectbox(
                "审核中的文档",
                options=review_documents,
                format_func=lambda item: f"{item['title']} / v{item['version']}",
            )
            publish_column, archive_column = st.columns(2)
            if publish_column.button("发布为已发布", use_container_width=True):
                db.update_document_status(selected_document["id"], "published")
                st.success("文档已发布。")
                st.rerun()
            if archive_column.button("归档该文档", use_container_width=True):
                db.update_document_status(selected_document["id"], "archived")
                st.success("文档已归档。")
                st.rerun()
        else:
            st.info("当前没有审核中的文档。")

        with st.form("upload_form"):
            st.subheader("上传新文档")
            uploaded = st.file_uploader("选择 md、txt 或 csv", type=["md", "txt", "csv"])
            title = st.text_input("文档标题")
            department = st.text_input("所属部门", value="运行部")
            roles = st.multiselect(
                "可见角色",
                options=list(ROLE_LABELS),
                default=["employee", "engineer", "admin"],
                format_func=role_name,
            )
            submitted = st.form_submit_button("上传并进入审核")
        if submitted:
            if uploaded is None or not title.strip() or not roles:
                st.error("请选择文件、填写标题并至少选择一个角色。")
            else:
                try:
                    result = ingest_uploaded_document(
                        uploaded.name,
                        uploaded.getvalue(),
                        title,
                        department,
                        roles,
                    )
                except ConfigurationError as error:
                    st.error(f"{error} 上传需要先配置向量模型。")
                except Exception as error:
                    st.error(f"上传失败：{error}")
                else:
                    st.success(
                        f"已上传 {result['title']} v{result['version']}，"
                        f"共 {result['chunks']} 段，当前状态为 review。"
                    )


elif page == "工单列表":
    st.header("工单列表")
    tickets = db.list_tickets()
    st.dataframe(
        [
            {
                "工单号": ticket["ticket_no"],
                "问题": ticket["question"],
                "部门": ticket["department"],
                "状态": ticket["status"],
                "处理人": ticket["assignee"],
                "创建时间": ticket["created_at"],
            }
            for ticket in tickets
        ],
        use_container_width=True,
        hide_index=True,
    )


elif page == "审计日志":
    st.header("审计日志")
    logs = db.list_audit_logs()
    if not logs:
        st.info("暂无审计记录。发起一次问答后会在这里留下记录。")
    else:
        st.dataframe(
            [
                {
                    "时间": log["created_at"],
                    "角色": role_name(log["role"]),
                    "问题": log["question"],
                    "命中文档 ID": ", ".join(str(i) for i in log["hit_document_ids"]),
                    "是否拒答": "是" if log["refused"] else "否",
                }
                for log in logs
            ],
            use_container_width=True,
            hide_index=True,
        )


elif page == "管理后台":
    st.header("管理后台")
    if st.session_state.role != "admin":
        st.warning("管理后台只对管理员模拟角色开放。")
    else:
        counts = db.get_dashboard_counts()
        metrics = st.columns(5)
        metrics[0].metric("文档数量", counts["documents"])
        metrics[1].metric("片段数量", counts["chunks"])
        metrics[2].metric("工单数量", counts["tickets"])
        metrics[3].metric("审计记录", counts["audits"])
        metrics[4].metric("拒答率", f"{db.get_refusal_rate():.2%}")

        st.subheader("自动评测")
        if not SUMMARY_PATH.exists():
            st.info("尚未生成评测结果。运行 python evaluate.py --mode mock。")
        else:
            summary = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))
            eval_metrics = summary["metrics"]
            eval_columns = st.columns(4)
            eval_columns[0].metric(
                "正确率",
                f"{eval_metrics['overall_accuracy']:.2%}",
            )
            eval_columns[1].metric("正确拒答", eval_metrics["correct_refusals"])
            eval_columns[2].metric("误答", eval_metrics["false_answers"])
            eval_columns[3].metric(
                "权限正确率",
                f"{eval_metrics['permission_accuracy']:.2%}",
            )
            st.caption(
                f"评测方式：{summary['mode']}　生成时间：{summary['generated_at']}"
            )
            if summary["mode"] == "mock":
                st.warning(
                    "当前结果来自离线模拟向量，只证明检索和权限闭环可运行，"
                    "不代表真实模型语义质量。"
                )

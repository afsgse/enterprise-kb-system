# 企业知识库系统

一个用于演示企业内部知识检索工作流的仿真系统。它模拟新员工查规范、现场人员查异常处理、培训人员查常见问题，以及管理员维护文档版本和查看质量结果。项目不连接任何真实企业系统，所有公司、部门、文档和工单均为编造数据。

## 真实工作场景

- 新员工查询权限、记录填写和培训资料。
- 现场人员查询异常处理步骤，决定是否升级给工程师。
- 工程师查看更完整的设备异常资料。
- 管理员审核版本、发布文档、查看审计和评测结果。
- 查不到答案时拒答，并把问题转为模拟工单。

## 核心能力

- **角色权限**：员工、工程师、管理员三种模拟角色。
- **发布状态**：`draft`、`review`、`published`、`archived`。
- **版本管理**：同名文档上传后版本递增，旧版本自动归档。
- **混合检索**：向量相似度占 70%，关键词覆盖度占 30%。
- **阈值拒答**：最高最终分低于 `0.4` 时明确说不知道。
- **引用溯源**：展示文档、部门、标题、段落、版本和三类分数。
- **工单闭环**：拒答问题可生成模拟工单。
- **审计记录**：保存角色、问题、命中文档和拒答状态。
- **自动评测**：30 题覆盖文档内、相似干扰、文档外和权限差异。

## 架构流程

```text
上传 md / txt / csv
        |
        v
按标题、空行或 CSV 行切段
        |
        v
调用兼容接口生成向量
        |
        v
写入 SQLite，新版本进入 review
        |
        v
管理员发布为 published
        |
        v
按角色和发布状态先过滤
        |
        v
向量检索 + 关键词检索
        |
        v
混合排序与 0.4 阈值判断
        |
        +---- 证据不足 ----> 拒答 -> 审计 -> 工单
        |
        +---- 证据充分 ----> 带引用回答 -> 审计
```

更完整的说明见 [docs/architecture.md](docs/architecture.md)。

## 项目结构

```text
enterprise-kb-system/
  README.md
  requirements.txt
  .env.example
  .gitignore
  app.py
  kb_core.py
  db.py
  evaluate.py
  data/
    equipment_manual.md
    operation_guide.md
    faq.md
    tickets_seed.csv
    eval_questions.json
    eval_result.json
  tests/
    test_kb_core.py
    test_permissions.py
  docs/
    architecture.md
    demo_script.md
    interview_notes.md
    eval_result.md
  screenshots/
    .gitkeep
```

## 安装依赖

需要 Python 3.10 或更高版本。

```powershell
cd enterprise-kb-system
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 配置兼容接口

```powershell
Copy-Item .env.example .env
```

在 `.env` 中填写：

```dotenv
API_KEY=你的接口密钥
BASE_URL=兼容接口地址
CHAT_MODEL=聊天模型名称
EMBEDDING_MODEL=向量模型名称
```

不要把 `.env` 提交到 Git。本项目不提供密钥，也不会在代码中保存密钥。

## 初始化数据

首次启动页面会自动创建数据库并导入样例数据，也可以手动执行：

```powershell
python -c "from db import init_db, seed_documents, seed_tickets; init_db(); print(seed_documents()); print(seed_tickets())"
```

预期看到 3 份文档、60 个片段和 8 条模拟工单。数据库文件为 `data/enterprise_kb.db`，已被 `.gitignore` 忽略。

## 运行系统

```powershell
streamlit run app.py
```

浏览器打开 Streamlit 给出的本地地址。左侧可以切换角色和五个页面：智能问答、文档中心、工单列表、审计日志、管理后台。

没有配置 API Key 时，页面不会崩溃，会提示先填写 `.env`。上传文档同样需要可用的向量模型。

## 演示问题

员工角色：

- 交接班记录有哪些必填信息？
- 知识库查询无结果时是否生成模拟工单？
- 为什么同名文档的旧版本不能再被引用？

工程师角色：

- 温度异常和温度传感器异常有什么区别？
- 通讯恢复后，时间戳和缓存补传要如何核对？
- 复位后仍报警怎么处理？

管理员角色：

- 为什么不能绕过温度和压力联锁？
- 处理完成后的观察期应确认什么？

权限对比：员工询问“压力传感器零点漂移怎么处理”会被拒答；切换到工程师后，同一问题可以命中《设备异常处理手册》。

## 自动评测

完整流程需要真实兼容接口：

```powershell
python evaluate.py --mode api
```

没有接口时，可以运行离线闭环评测：

```powershell
python evaluate.py --mode mock
```

离线模式使用确定性主题向量和固定测试回答，只验证切段、权限过滤、阈值拒答、标题命中、工单和报告生成，不代表真实大模型语义质量。报告会明确标注这一点。

当前离线结果写入 [docs/eval_result.md](docs/eval_result.md) 和 `data/eval_result.json`。本轮 30 题均通过；这个结果不能当作真实模型效果宣传。

## 测试

```powershell
pytest -q
```

测试覆盖文档片段数量、唯一标题、三种角色、只有已发布文档可检索、员工不能看工程师文档、归档文档不可检索、同名版本归档、相似干扰命中、文档外拒答和缺少 API Key 的提示。

## 角色与样例权限

| 角色 | 可见样例文档 |
| --- | --- |
| 员工 | 日常操作流程、新员工常见问题 |
| 工程师 | 全部三份文档 |
| 管理员 | 全部三份文档，并可执行审核操作 |

这些角色只用于流程演示，没有真实登录、密码、身份认证或组织账号。

## 数据边界

- 公司名“星岚智造（虚构）”和全部业务内容均为编造。
- 不使用真实 SOP、真实设备编号、真实阈值或真实工单。
- 不连接真实 ERP、内网、账号系统或消息平台。
- `screenshots/` 只保留 `.gitkeep`，后续展示时应放入自己实际运行后的截图。

## 后续改进

1. 接入真实身份系统，用岗位映射替代角色下拉框。
2. 为文档增加生效时间、失效时间和审批流。
3. 增加重排序模型、引用片段高亮和上下文压缩。
4. 增加人工反馈、工单 SLA 和知识缺口统计。
5. 使用真实模型跑 30 题评测，并记录不同模型的误答和漏答。

## GitHub 上传步骤

先检查再提交：

```powershell
git init
git status
git add .
git commit -m "feat: build enterprise knowledge base simulation"
```

然后在 GitHub 创建一个空的 `enterprise-kb-system` 仓库，再执行：

```powershell
git branch -M main
git remote add origin <你的仓库地址>
git push -u origin main
```

推送到远程前请确认：

- `.env`、`.venv`、`__pycache__`、`*.pyc` 和数据库文件不会上传。
- 项目中没有真实 API Key、真实公司资料、真实 SOP 或真实设备编号。
- `README.md` 中的安装、运行和评测命令与当前文件一致。
- `screenshots/` 中没有伪造截图；只应放自己实际运行系统后得到的图片。

## 免费部署到 Streamlit Community Cloud

本项目可以直接从 GitHub 仓库部署。云端没有本地 `.env`，需要在部署设置里填写 Secrets：

```toml
API_KEY = "你的智谱密钥"
BASE_URL = "https://open.bigmodel.cn/api/paas/v4/"
CHAT_MODEL = "glm-5.4"
EMBEDDING_MODEL = "embedding-3"
```

部署步骤：

1. 把项目推送到 GitHub。
2. 打开 `https://share.streamlit.io` 并使用 GitHub 登录。
3. 点击 `Create app`，选择仓库、`main` 分支和入口文件 `app.py`。
4. 在 Advanced settings 的 Secrets 中粘贴上面的配置。
5. 点击 Deploy，等待获得公开网址。

免费实例的 SQLite 数据属于临时演示数据，实例重建后可能恢复初始状态。真实生产环境应改用 PostgreSQL 等持久数据库。

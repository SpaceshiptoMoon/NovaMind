"""幂等启动期迁移注册表。

create_all 不给已存在的表做 ALTER，本模块集中维护补列与约束迁移清单，由 startup_manager 在启动期逐条检测后执行，幂等可重复。
"""
from __future__ import annotations

# 唯一约束/索引迁移：(表名, 待删旧索引名, 待建新索引名, ADD DDL)。
# ADD DDL 必须形如 "ALTER TABLE <表名> ADD <UNIQUE KEY|INDEX> <新索引名> ..."。
CONSTRAINT_MIGRATIONS: tuple[tuple[str, str, str, str], ...] = (
    (
        # 去重范围收紧：文档唯一约束从 (kb_id, file_hash) 放宽为
        # (kb_id, uploader_id, file_hash)，允许不同成员各自上传同一文件。
        # 新约束比旧约束宽松，存量数据必然满足，无需数据清洗。
        "documents",
        "uq_kb_file_hash",
        "uq_kb_uploader_file_hash",
        "ALTER TABLE documents ADD UNIQUE KEY uq_kb_uploader_file_hash (kb_id, uploader_id, file_hash)",
    ),
)

# 约束放宽迁移：(表名, 列名, IS_NULLABLE 目标, MODIFY DDL)。
# SHOW COLUMNS 检测不了 nullable 变更，按 information_schema.COLUMNS 的
# IS_NULLABLE 与目标不符时执行 MODIFY（幂等：已达标则跳过）。
NULLABLE_MIGRATIONS: tuple[tuple[str, str, str, str], ...] = (
    (
        # 工作台统一批3：agent 会话发起深度研究无空间归属，space_id=0 违反 FK，
        # 放开为 NULL（语义=无归属；FK 约束保留，NULL 不参与约束校验）
        "research_sessions",
        "space_id",
        "YES",
        "ALTER TABLE research_sessions MODIFY `space_id` BIGINT NULL "
        "COMMENT '知识空间ID；NULL=agent 会话发起（无空间归属）'",
    ),
)

SCHEMA_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    (
        "users",
        "role_id",
        "ALTER TABLE users ADD COLUMN role_id BIGINT NULL COMMENT '关联角色ID，替代 is_admin'",
    ),
    (
        "qa_session_configs",
        "kb_bindings",
        "ALTER TABLE qa_session_configs ADD COLUMN kb_bindings JSON NULL",
    ),
    (
        "qa_session_configs",
        "llm_config",
        "ALTER TABLE qa_session_configs ADD COLUMN llm_config JSON NULL",
    ),
    (
        "documents",
        "tags",
        "ALTER TABLE documents ADD COLUMN tags JSON NULL COMMENT '用户自定义标签（规范化字符串数组；chunk 冗余到 metadata.doc_tags）'",
    ),
    (
        "document_task_items",
        "process_mode",
        "ALTER TABLE document_task_items ADD COLUMN process_mode SMALLINT NOT NULL DEFAULT 0 COMMENT 'Task process mode'",
    ),
    (
        "document_tasks",
        "processed_count",
        "ALTER TABLE document_tasks ADD COLUMN processed_count SMALLINT NULL DEFAULT 0 COMMENT '已处理文档数 completed+failed+cancelled'",
    ),
    (
        "qa_session_configs",
        "web_search_config",
        "ALTER TABLE qa_session_configs ADD COLUMN web_search_config JSON NULL",
    ),
    (
        "agent_messages",
        "reasoning",
        "ALTER TABLE agent_messages ADD COLUMN reasoning TEXT NULL",
    ),
    (
        "question_answers",
        "reasoning",
        "ALTER TABLE question_answers ADD COLUMN reasoning TEXT NULL COMMENT '助手思考过程（深度思考模式下的推理链）'",
    ),
    (
        "agent_tool_calls",
        "call_id",
        "ALTER TABLE agent_tool_calls ADD COLUMN call_id VARCHAR(64) NULL COMMENT 'LLM 工具调用ID，与 tool 消息 tool_call_id 对应'",
    ),
    (
        "agent_messages",
        "iteration",
        "ALTER TABLE agent_messages ADD COLUMN iteration INT NULL COMMENT 'ReAct 轮号（1-based，每次 LLM 调用一轮）；null 为历史数据'",
    ),
    (
        "agent_tool_calls",
        "iteration",
        "ALTER TABLE agent_tool_calls ADD COLUMN iteration INT NULL COMMENT 'ReAct 轮号（1-based，与所属 assistant 决策消息同轮）；null 为历史数据'",
    ),
    (
        "users",
        "is_super_admin",
        "ALTER TABLE users ADD COLUMN is_super_admin BOOLEAN NOT NULL DEFAULT 0 COMMENT '最高管理员标记（不可被其他管理员降级/删除/停用）'",
    ),
    # ===== kb-ops B1 文档生命周期治理（六列一批，模型见 knowledge_space/models/document.py） =====
    (
        "documents",
        "lifecycle_status",
        "ALTER TABLE documents ADD COLUMN lifecycle_status VARCHAR(16) NOT NULL DEFAULT 'active' COMMENT '生命周期：draft/active/superseded/archived；检索默认只召回 active'",
    ),
    (
        "documents",
        "owner_id",
        # 存量回填：owner 先取 uploader（Glean 四要素的落地起点；后续可在 UI 改派）。
        # 补列与回填分两步走：本条只补列，回填由 startup_manager 的数据迁移钩子执行。
        "ALTER TABLE documents ADD COLUMN owner_id BIGINT NULL COMMENT '内容责任人（新上传默认 uploader_id；存量由迁移回填）'",
    ),
    (
        "documents",
        "effective_date",
        "ALTER TABLE documents ADD COLUMN effective_date DATETIME NULL COMMENT '生效时间（时效性过滤/展示用）'",
    ),
    (
        "documents",
        "review_cycle_days",
        "ALTER TABLE documents ADD COLUMN review_cycle_days INT NULL COMMENT '复审周期（天）；KB 级默认值可被文档覆盖'",
    ),
    (
        "documents",
        "next_review_at",
        "ALTER TABLE documents ADD COLUMN next_review_at DATETIME NULL COMMENT '下次复审时间（到期提醒扫描字段）'",
    ),
    (
        "documents",
        "superseded_by_doc_id",
        "ALTER TABLE documents ADD COLUMN superseded_by_doc_id BIGINT NULL COMMENT '被哪个新版文档替代（版本链锚点，superseded 态必填）'",
    ),
    # ===== 工作台统一对话面批2：agent 会话级知识绑定（对齐 qa_session_configs.kb_bindings 语义） =====
    (
        "agent_sessions",
        "extra_config",
        "ALTER TABLE agent_sessions ADD COLUMN extra_config JSON NULL COMMENT '会话级配置（knowledge_bindings：知识范围/检索约束）'",
    ),
    # ===== 模型注册 Provider→实例→模型 三层改造（参考 ragflow；实例表 user_model_instances 由 create_all 建） =====
    (
        "user_model_configs",
        "instance_id",
        # 列上 FK 由 ORM 声明（新装库 create_all 直接带出；存量库补列后凭 service 层归属校验兜底）。
        # 存量内联凭据行 → 实例的归组绑定由 user feature init 钩子的回填逻辑执行。
        "ALTER TABLE user_model_configs ADD COLUMN instance_id BIGINT NULL COMMENT '所属模型实例ID；NULL=经典内联凭据行'",
    ),
    (
        "user_model_configs",
        "is_default",
        "ALTER TABLE user_model_configs ADD COLUMN is_default BOOLEAN NOT NULL DEFAULT 0 COMMENT '该模型类型下的显式默认模型；无标记回落 created_at 最近一行'",
    ),
)
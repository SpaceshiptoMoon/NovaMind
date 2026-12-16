"""Wiki 质量问题清单机器可读版（覆盖门禁数据源）。

与 docs/knowledge-space/current/wiki-quality-checklist.md 同源维护：
- guard: 写入侧防护机制描述（该问题"不该产生"的证据）
- detection: 检出通道。"lint:<type>"=机械 lint 项；"semantic:<type>"=语义 lint 项；
  空串 = 纯防护（无可检残留，靠门禁测试锁定防护行为）
- tests: 锁定该问题的测试用例名（test_wiki_lint_v2.py / test_wiki_semantic_lint.py）

覆盖门禁：test_catalog_coverage_full 要求 26 项齐备、detection 引用的 lint 类型
常量真实存在。新增问题必须先改清单文档与本清单，再补检测与用例。
"""

# lint 检出通道 → lint 服务常量名（覆盖门禁据此校验常量存在）
LINT_TYPE_CONSTANTS = {
    "broken_link": "LINT_BROKEN_LINK",
    "content_dead_link": "LINT_CONTENT_DEAD_LINK",
    "unidirectional_link": "LINT_UNIDIRECTIONAL_LINK",
    "alias_conflict": "LINT_ALIAS_CONFLICT",
    "stale_ref": "LINT_STALE_REF",
    "stale_content": "LINT_STALE_CONTENT",
    "coverage_gap": "LINT_COVERAGE_GAP",
    "orphan_page": "LINT_ORPHAN_PAGE",
    "hub_overload": "LINT_HUB_OVERLOAD",
    "aggregation_missing": "LINT_AGGREGATION_MISSING",
    "missing_cross_ref": "LINT_MISSING_CROSS_REF",
    "empty_content": "LINT_EMPTY_CONTENT",
    "failed_ingest": "LINT_FAILED_INGEST",
    "manual_edit_consumed": "LINT_MANUAL_EDIT_CONSUMED",
    "stale_issue": "LINT_STALE_ISSUE",
    "hot_stale": "LINT_HOT_STALE",
    "semantic_drift": "SEMANTIC",
    "weak_grounding": "SEMANTIC",
    "fact_conflict": "SEMANTIC",
    "type_mismatch": "SEMANTIC",
}

CATALOG = {
    # ---- A. 链接与引用 ----
    "A1": {
        "title": "断链", "category": "link",
        "guard": "生成白名单 extract_wiki_link_slugs + finalize rebuild_links 死链剔除",
        "detection": "lint:broken_link + lint:content_dead_link",
        "tests": ["test_a1_column_dead_link_and_content_residual", "test_a1_autofix_strips_content_dead_link"],
    },
    "A2": {
        "title": "重命名级联遗漏", "category": "link",
        "guard": "系统内 slug 不可变；rename 工具自动改写全库入链",
        "detection": "lint:content_dead_link",
        "tests": ["test_a2_rename_residue_detected"],
    },
    "A3": {
        "title": "链接语义漂移", "category": "link",
        "guard": "",
        "detection": "semantic:semantic_drift",
        "tests": ["test_semantic_drift_detected", "test_semantic_consistent_not_reported"],
    },
    "A4": {
        "title": "单向引用/导航死角", "category": "link",
        "guard": "",
        "detection": "lint:unidirectional_link",
        "tests": ["test_a4_unidirectional_detected", "test_a4_reciprocal_not_reported"],
    },
    "A5": {
        "title": "主题重复页", "category": "link",
        "guard": "三层 dedup（预筛/exact-title/LLM 语义）+ 引文期 reclaim",
        "detection": "lint:alias_conflict",
        "tests": ["test_a6_alias_conflict_includes_duplicate_title"],
    },
    "A6": {
        "title": "别名歧义", "category": "link",
        "guard": "",
        "detection": "lint:alias_conflict",
        "tests": ["test_a6_alias_conflict_detected", "test_a6_unique_alias_not_reported"],
    },
    # ---- B. 内容时效 ----
    "B1": {
        "title": "源变更→页面过期", "category": "freshness",
        "guard": "reparse 自动重触发 + refs 同文档替换合并",
        "detection": "lint:stale_content",
        "tests": ["test_b1_stale_content_detected", "test_b1_fresh_page_not_reported"],
    },
    "B2": {
        "title": "源文档删除→出处悬空", "category": "freshness",
        "guard": "墓碑双检查点 + retract 对账（唯一来源软删/多来源剥除）",
        "detection": "lint:stale_ref",
        "tests": ["test_b2_stale_ref_detected"],
    },
    "B3": {
        "title": "覆盖空洞", "category": "freshness",
        "guard": "解析终态自动触发 ingest",
        "detection": "lint:coverage_gap",
        "tests": ["test_b3_coverage_gap_detected", "test_b3_referenced_doc_not_reported", "test_b3_no_done_ingest_skipped"],
    },
    "B4": {
        "title": "跨页事实冲突", "category": "freshness",
        "guard": "",
        "detection": "semantic:fact_conflict",
        "tests": ["test_semantic_fact_conflict_detected"],
    },
    # ---- C. 图结构 ----
    "C1": {
        "title": "孤儿页", "category": "graph",
        "guard": "",
        "detection": "lint:orphan_page",
        "tests": ["test_c1_orphan_detected"],
    },
    "C2": {
        "title": "中枢过载", "category": "graph",
        "guard": "图谱截断提示+加载全部（可达性）",
        "detection": "lint:hub_overload",
        "tests": ["test_c2_hub_overload_detected", "test_c2_balanced_graph_not_reported", "test_c2_small_kb_skipped"],
    },
    "C3": {
        "title": "聚合缺位", "category": "graph",
        "guard": "",
        "detection": "lint:aggregation_missing",
        "tests": ["test_c3_aggregation_missing_detected", "test_c3_component_with_synthesis_not_reported"],
    },
    "C4": {
        "title": "自链", "category": "graph",
        "guard": "extract_wiki_link_slugs 去自指",
        "detection": "lint:broken_link",
        "tests": ["test_c4_self_link_detected"],
    },
    # ---- D. 生成过程 ----
    "D1": {
        "title": "生成失败残留/混合代次", "category": "generation",
        "guard": "draft→publish 不见半成品；阶段提交崩溃可见",
        "detection": "lint:failed_ingest",
        "tests": ["test_d1_failed_ingest_detected", "test_d1_no_failed_records_not_reported"],
    },
    "D2": {
        "title": "幻觉/无出处内容", "category": "generation",
        "guard": "无引文不写页（强制接地）+ 正文只用已标注 chunk",
        "detection": "semantic:weak_grounding",
        "tests": ["test_semantic_weak_grounding_detected", "test_semantic_grounded_not_reported"],
    },
    "D3": {
        "title": "slug 跨代次不稳定", "category": "generation",
        "guard": "prompt 喂旧 slug + 句柄表防抄错 + rename 自动改写入链",
        "detection": "lint:content_dead_link",
        "tests": ["test_a2_rename_residue_detected"],
    },
    "D4": {
        "title": "分类漂移", "category": "generation",
        "guard": "",
        "detection": "semantic:type_mismatch",
        "tests": ["test_semantic_type_mismatch_detected"],
    },
    # ---- E. 人机协作 ----
    "E1": {
        "title": "人工修改被重生成合并", "category": "collab",
        "guard": "合并更新（existing content 喂回 LLM 集成）",
        "detection": "lint:manual_edit_consumed",
        "tests": ["test_e1_manual_edit_consumed_detected", "test_e1_current_manual_edit_not_reported"],
    },
    "E2": {
        "title": "并发编辑丢更新", "category": "collab",
        "guard": "update_page_with_lock 乐观锁（409）",
        "detection": "",
        "tests": ["test_e2_optimistic_lock_conflict"],
    },
    "E3": {
        "title": "问题台账积压", "category": "collab",
        "guard": "",
        "detection": "lint:stale_issue",
        "tests": ["test_e3_stale_issue_detected", "test_e3_fresh_issue_not_reported"],
    },
    "E4": {
        "title": "权限边界", "category": "collab",
        "guard": "路由 Depends（space/kb 访问校验 + EDITOR+ 写权限）；kb-permission 分支在建",
        "detection": "",
        "tests": [],
        "exempt": True,
    },
    # ---- F. 规模与信任（信号回路）----
    "F1": {
        "title": "高频页过期", "category": "signal",
        "guard": "",
        "detection": "lint:hot_stale",
        "tests": ["test_f1_hot_stale_detected", "test_f1_no_heat_data_skipped"],
    },
    "F2": {
        "title": "新鲜度不可见", "category": "signal",
        "guard": "",
        "detection": "数据面：page API sources_last_updated（get_page_freshness）",
        "tests": ["test_f2_freshness_helper_returns_latest_source"],
    },
    "F3": {
        "title": "信任无分级", "category": "signal",
        "guard": "数据面已有 last_edit_source（列表+详情响应）",
        "detection": "前端角标展示（本次补）",
        "tests": [],
        "exempt": True,
    },
    "F4": {
        "title": "lint 噪音淹没", "category": "signal",
        "guard": "severity 三级分级 + 展开型检测封顶（LINT_EXPANSION_REPORT_CAP）",
        "detection": "",
        "tests": ["test_expansion_checks_capped"],
    },
}

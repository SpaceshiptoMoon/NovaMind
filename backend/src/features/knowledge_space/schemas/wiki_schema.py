"""
Wiki 页面 Pydantic schemas

请求/响应模型，遵循 *Response 设 from_attributes 的项目约定。
"""
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class WikiPageResponse(BaseModel):
    """Wiki 页面（含正文，详情接口用）"""

    model_config = ConfigDict(from_attributes=True)

    id: str
    slug: str
    title: str
    page_type: str
    status: str
    content: str
    summary: str
    aliases: list[str] = []
    category_path: list[str] = []
    source_refs: list[str] = []
    chunk_refs: list[str] = []
    in_links: list[str] = []
    out_links: list[str] = []
    version: int
    last_edit_source: str = ""
    created_at: datetime
    updated_at: datetime
    # F2 新鲜度信号（详情路由计算填充；无来源文档时为 None）：
    # 来源文档最近一次更新时间——晚于 updated_at 即提示读者「页面可能过期」
    sources_last_updated: datetime | None = None


class WikiPageListItem(BaseModel):
    """Wiki 页面列表项（轻量投影，不含正文）"""

    model_config = ConfigDict(from_attributes=True)

    id: str
    slug: str
    title: str
    page_type: str
    status: str
    summary: str
    aliases: list[str] = []
    category_path: list[str] = []
    in_links: list[str] = []
    out_links: list[str] = []
    version: int
    last_edit_source: str = ""
    updated_at: datetime


class WikiPageListResponse(BaseModel):
    """页面列表分页响应。"""
    pages: list[WikiPageListItem]
    total: int
    page: int
    page_size: int


class WikiIndexGroup(BaseModel):
    """按类型分组的索引条目"""

    page_type: str
    total: int
    items: list[WikiPageListItem]


class WikiIndexResponse(BaseModel):
    """Wiki 首页索引（轻量列，40k 页 KB 也不传正文）"""

    groups: list[WikiIndexGroup]
    is_active: bool = False
    # index 页 intro（KB 简介，管道维护；目录列表本体按需装配不持久化）
    intro: str = ""


class WikiStatsResponse(BaseModel):
    """KB 统计响应（页数/类型分布/链接数/孤儿数）。"""
    total_pages: int
    pages_by_type: dict[str, int] = {}
    total_links: int
    orphan_count: int
    is_active: bool = False


class WikiIngestStatusResponse(BaseModel):
    """生成状态（前端「生成中」轮询）"""

    status: str
    step_progress: dict[str, Any] | None = None
    pages_created: int = 0
    pages_updated: int = 0
    error_message: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    defer_wait: str | None = None


class WikiPageSourcesResponse(BaseModel):
    """页面来源证据（文档级 + chunk 级）"""

    slug: str
    title: str
    source_documents: list[dict[str, Any]] = Field(default_factory=list)
    chunk_refs: list[str] = []


class WikiPageSearchItem(BaseModel):
    """搜索命中条目（含加权 rank 与前后 60 字符摘要）。"""
    model_config = ConfigDict(from_attributes=True)

    slug: str
    title: str
    page_type: str
    summary: str
    # 批5 排序搜索新增（对齐 WeKnora rank/snippet 语义）
    aliases: list[str] = []
    rank: int = 0  # title=4 / slug=3 / summary=2 / content=1
    snippet: str = ""  # 命中位置前后各 60 字符


class WikiSearchResponse(BaseModel):
    """页面搜索响应。"""
    items: list[WikiPageSearchItem]
    total: int
    query: str


# ==================== 写请求（P2） ====================


class WikiPageCreateRequest(BaseModel):
    """人工/Agent 创建页面"""

    slug: str = Field(..., min_length=1, max_length=255, description="KB 内唯一 slug，如 entity/acme 或 synthesis/xx")
    title: str = Field(..., min_length=1, max_length=512)
    content: str = Field(default="", max_length=500_000)
    summary: str = Field(default="", max_length=2000)
    page_type: str = Field(default="concept", description="entity/concept/synthesis/comparison（summary 由管道管理）")
    aliases: list[str] = Field(default_factory=list, max_length=50)
    category_path: list[str] = Field(default_factory=list, max_length=10)


class WikiPageUpdateRequest(BaseModel):
    """部分更新：缺席字段保持原值；version>0 时乐观锁校验"""

    title: str | None = Field(default=None, min_length=1, max_length=512)
    content: str | None = Field(default=None, max_length=500_000)
    summary: str | None = Field(default=None, max_length=2000)
    page_type: str | None = Field(default=None)
    status: str | None = Field(default=None, description="draft/published/archived")
    aliases: list[str] | None = Field(default=None, max_length=50)
    category_path: list[str] | None = Field(default=None, max_length=10)
    version: int = Field(default=0, ge=0, description="乐观锁：>0 时版本不符返回 409")


class WikiRevertRequest(BaseModel):
    """回滚请求：目标 slug 与版本号。"""
    slug: str = Field(..., min_length=1, max_length=255)
    version: int = Field(..., ge=1)


class WikiRevertResponse(BaseModel):
    """回滚结果：回滚到的版本与产生的新版本号。"""
    slug: str
    reverted_to_version: int
    new_version: int


class WikiRebuildRequest(BaseModel):
    """存量文档补算：默认只补最近一次生成失败/未跑的文档，document_ids 显式指定或 full=True 全量"""

    document_ids: list[int] | None = Field(default=None, max_length=500)
    full: bool = Field(
        default=False,
        description="true=全量重建（忽略失败履历遍历全部文档）；缺省只入队最近一次失败或从未生成的文档",
    )


# ==================== 图谱 / lint 闭环（P3） ====================


class WikiGraphNode(BaseModel):
    """链接图节点（slug/标题/类型/链接数）。"""
    slug: str
    title: str
    page_type: str
    link_count: int


class WikiGraphEdge(BaseModel):
    """链接图有向边（source 指向 target）。"""
    source: str
    target: str


class WikiGraphMeta(BaseModel):
    """图响应元信息（模式/总量/返回数/截断标记/ego 参数）。"""
    mode: str
    total: int
    returned: int
    truncated: bool
    center: str | None = None
    depth: int | None = None


class WikiGraphResponse(BaseModel):
    """链接图响应（节点+边+元信息）。"""
    nodes: list[WikiGraphNode]
    edges: list[WikiGraphEdge]
    meta: WikiGraphMeta


class WikiLintIssueItem(BaseModel):
    """lint 检出的问题"""

    slug: str
    # WeKnora 六类 + v2 扩展（见 docs/knowledge-space/current/wiki-quality-checklist.md）：
    # content_dead_link / unidirectional_link / alias_conflict / stale_content /
    # coverage_gap / hub_overload / aggregation_missing / failed_ingest /
    # manual_edit_consumed / stale_issue / hot_stale；语义类（/lint/semantic）：
    # semantic_drift / weak_grounding / fact_conflict / type_mismatch
    issue_type: str
    severity: str = "warning"  # info / warning / error
    description: str
    # 另一方 slug（broken_link 的目标 / stale_ref 的文档标识）——AutoFix 用
    target_slug: str = ""
    auto_fixable: bool = False


class WikiLintResponse(BaseModel):
    """巡检响应：问题列表、检查页数、健康分与摘要。"""
    issues: list[WikiLintIssueItem]
    checked_pages: int
    # 0-100 健康分（对齐 WeKnora HealthScore）
    health_score: int = 100
    summary: str = ""


class WikiSemanticLintResponse(BaseModel):
    """语义巡检响应（抽样 LLM 判定，无健康分概念）。"""
    issues: list[WikiLintIssueItem]
    sampled: int = 0
    summary: str = ""


class WikiAutoFixResponse(BaseModel):
    """AutoFix 执行结果"""

    fixed: int
    details: list[str] = []


class WikiIssueCreateRequest(BaseModel):
    """人工/Agent 报告页面问题"""

    slug: str = Field(..., min_length=1, max_length=255)
    issue_type: str = Field(..., description="mixed_entities/contradictory_facts/out_of_date/dead_link/orphan/other")
    description: str = Field(..., min_length=1, max_length=2000)
    reported_by: str = Field(default="user", max_length=100)


class WikiIssueResponse(BaseModel):
    """问题登记响应。"""
    model_config = ConfigDict(from_attributes=True)

    id: str
    slug: str
    issue_type: str
    description: str
    status: str
    reported_by: str
    created_at: datetime


class WikiIssueStatusUpdateRequest(BaseModel):
    """问题状态流转请求（pending/ignored/resolved）。"""
    status: str = Field(..., description="pending/ignored/resolved")

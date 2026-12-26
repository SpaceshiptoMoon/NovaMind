"""
检索 Schema

定义检索的请求和响应模型
"""

from typing import Any, Literal

# SearchMode 权威定义在检索引擎（engines/rag/modes.py，供引擎侧工具共用）；
# 此处 re-export 保持既有业务引用兼容
from novamind.engines.rag.modes import SearchMode
from pydantic import BaseModel, ConfigDict, Field

__all__ = ["SearchMode"]


class QueryRewriteConfig(BaseModel):
    """
    查询改写配置

    支持两种改写策略：
    - hyde: 假设性文档嵌入（HyDE），先用 LLM 生成假设性答案，
            再用答案的 embedding 检索，缩小查询与文档的语义鸿沟
    - sub_query: 子问题拆分，将复杂查询拆解为多个子问题，
            分别检索后合并，提高多维度信息的召回覆盖率
    """

    # 改写策略
    strategy: Literal["hyde", "sub_query"] = Field(
        default="hyde",
        description="查询改写策略：hyde(假设性文档嵌入)/sub_query(子问题拆分)",
    )

    # 子问题拆分参数
    sub_query_count: int = Field(
        default=3,
        ge=2,
        le=5,
        description="子问题拆分数量",
    )
    sub_query_merge_mode: Literal["rrf", "score"] = Field(
        default="rrf",
        description="子问题结果合并方式：rrf(加权融合)/score(分数取最大)",
    )

    # 查询改写使用的 LLM 模型
    llm_model: str | None = Field(
        default=None,
        description="查询改写使用的 LLM 模型名称，为空使用用户默认",
    )


class WeightConfig(BaseModel):
    """
    检索权重配置

    控制混合检索中各路信号的影响力分配。
    - hybrid 模式：vector_weight / bm25_weight 控制算法偏好
    - all_* 模式：content_weight / question_weight 控制字段偏好
    - all_hybrid 模式：四路权重通过乘法组合
    """

    # 算法权重（hybrid 模式）
    vector_weight: float = Field(
        default=0.7,
        ge=0.0,
        le=1.0,
        description="向量检索权重（0=纯BM25，1=纯向量）"
    )
    bm25_weight: float = Field(
        default=0.3,
        ge=0.0,
        le=1.0,
        description="BM25 检索权重"
    )

    # 字段权重（all_* 模式）
    content_weight: float = Field(
        default=0.6,
        ge=0.0,
        le=1.0,
        description="内容字段权重（全字段检索时有效）"
    )
    question_weight: float = Field(
        default=0.4,
        ge=0.0,
        le=1.0,
        description="问题字段权重（全字段检索时有效）"
    )

    # RRF 平滑参数
    rrf_k: int = Field(
        default=60,
        ge=1,
        description="RRF 平滑参数（k 越大排名差异越平滑）"
    )


class RerankConfig(BaseModel):
    """
    Rerank 重排序配置

    对检索结果进行二次精排序，提升 Top-K 的精准度。
    """

    enabled: bool = Field(
        default=False,
        description="是否启用 Rerank 重排序",
    )
    top_k: int = Field(
        default=3,
        ge=1,
        description="Rerank 后返回的结果数量",
    )
    model: str | None = Field(
        default=None,
        description="Rerank 模型名称，为空使用用户默认",
    )


class SearchLLMConfig(BaseModel):
    """
    LLM 回答配置

    对召回结果生成 LLM 回答。
    """

    enabled: bool = Field(
        default=False,
        description="是否启用 LLM 回答",
    )
    model: str | None = Field(
        default=None,
        description="LLM 模型名称，为空使用用户默认",
    )
    temperature: float = Field(
        default=0.7,
        ge=0.0,
        le=2.0,
        description="生成温度（0-2，越高越随机）",
    )
    top_p: float = Field(
        default=0.9,
        ge=0.0,
        le=1.0,
        description="核采样参数（0-1，越高越多样）",
    )
    max_tokens: int = Field(
        default=4096,
        ge=128,
        le=32768,
        description="回答生成的最大 token 数（含思考型模型的思考 token）",
    )


class ExpansionConfig(BaseModel):
    """检索期上下文扩展配置。

    扩展是元数据驱动的后处理：命中块携带扩展元数据（sentence_window 扩窗 /
    parent_child 回带父块 / hierarchical 双向追加）时自动拼上下文；关闭后
    返回的恒是原始检索单元（原子块/子块），不拼接任何邻居/父块/章节内容。
    """

    enabled: bool = Field(
        default=True,
        description="是否启用检索期上下文扩展（默认启用——与存量行为一致）",
    )
    include_window: bool = Field(
        default=True,
        description="允许句子窗口扩窗（仅 strategy=sentence_window 的文档产出该元数据）",
    )
    include_parent: bool = Field(
        default=True,
        description="允许父子分块回带父块（仅 strategy=parent_child 的文档产出该元数据）",
    )
    include_hierarchical: bool = Field(
        default=True,
        description="允许层级切分双向扩展（仅 strategy=hierarchical 的文档产出该元数据）",
    )


class SearchFilters(BaseModel):
    """检索元数据过滤条件（pre-filter，ES terms 命中任一即保留）。

    首期只开放用户标签；后续按需扩 document_ids / 日期范围等受控字段。
    """

    tags: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="文档标签过滤（OR 语义：命中任一标签的文档参与召回；空列表 = 不过滤）",
    )


class SearchRequest(BaseModel):
    """
    统一检索请求

    支持多种检索策略和检索目标的灵活组合。

    组合示例：
    - content_hybrid: 内容混合检索（默认）
    - all_hybrid: 全字段全算法融合（最强召回）
    - question_hybrid: 问题混合检索（需启用问题生成）
    """

    # 必填参数
    query: str = Field(
        ...,
        min_length=1,
        max_length=2000,
        description="查询文本",
        examples=["如何使用 FastAPI 构建 REST API"]
    )

    # 统一检索模式
    search_mode: SearchMode = Field(
        default=SearchMode.CONTENT_HYBRID,
        description="""
统一检索模式：{target}_{algorithm}
- content_bm25: 内容全文检索
- content_vector: 内容向量检索
- content_hybrid: 内容混合检索（默认）
- question_bm25: 问题全文检索（需启用问题生成）
- question_vector: 问题向量检索（需启用问题生成）
- question_hybrid: 问题混合检索（需启用问题生成）
- all_bm25: 全字段全文检索（需启用问题生成）
- all_vector: 全字段向量检索（需启用问题生成）
- all_hybrid: 全字段全算法融合（需启用问题生成，最强召回）
"""
    )

    # 返回数量
    top_k: int = Field(
        default=10,
        ge=1,
        le=100,
        description="返回结果数量"
    )

    # 嵌套配置
    weights: WeightConfig | None = Field(
        default=None,
        description="检索权重配置（为空使用默认权重）",
    )
    rerank: RerankConfig | None = Field(
        default=None,
        description="Rerank 重排序配置（为空则不重排序）",
    )
    llm: SearchLLMConfig | None = Field(
        default=None,
        description="LLM 回答配置（为空则不生成回答）",
    )
    query_rewrite: QueryRewriteConfig | None = Field(
        default=None,
        description="查询改写配置（为空则不改写）",
    )

    # 后过滤
    score_threshold: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="最低分数阈值，低于此值的结果被过滤",
    )

    # 降级控制
    fallback_on_unavailable: bool = Field(
        default=True,
        description="检索模式不可用时是否自动降级"
    )

    # 是否使用缓存
    use_cache: bool = Field(
        default=True,
        description="是否使用检索缓存"
    )

    # 检索期上下文扩展
    expansion: ExpansionConfig | None = Field(
        default=None,
        description="检索期上下文扩展配置（None = 全部启用，等价 ExpansionConfig()）",
    )

    # 元数据过滤（pre-filter）：不传完全等价于现行为，零破坏
    filters: SearchFilters | None = Field(
        default=None,
        description="元数据过滤条件（None = 不过滤；带过滤的检索不走缓存）",
    )





class SearchResult(BaseModel):
    """检索结果项"""

    model_config = ConfigDict(from_attributes=True)

    # 关联信息
    chunk_id: str = Field(..., description="分块 ID")
    document_id: int = Field(..., description="文档 ID")
    kb_id: int = Field(..., description="知识库 ID")
    space_id: int | None = Field(None, description="空间 ID（QA 引用回跳原文定位用）")

    # 内容
    content: str = Field(..., description="检索到的内容")

    # 分数
    score: float = Field(..., description="融合分数")

    # 索引
    chunk_index: int | None = Field(None, description="分块索引")

    # 切分结构区分（一级字段，源自切分策略元数据；存量/无结构 chunk 为 None）
    chunk_role: str | None = Field(
        None,
        description="父子分块角色：parent（父块，理论不可召回）/child（子块）；其余 None",
    )
    content_type: str | None = Field(
        None,
        description="层级切分内容类型：text（正文锚点/正文）/table（表格）/code（代码块）；其余 None",
    )

    # 问题信息（question_*/all_* 模式下有值）
    questions: list[str] | None = Field(None, description="该分块预生成的假设性问题列表")

    # 视频叙事章节（narrative_synthesis 产物；命中的视频块附加其所在章节的
    # 连贯摘要与时间范围，供生成上下文/前端定位视频时间点）
    narrative_chapter: dict[str, Any] | None = Field(
        None,
        description="视频叙事章节摘要（title/start_time/end_time/summary/overview）",
    )

    # 元数据
    metadata: dict[str, Any] | None = Field(None, description="分块元数据")
    file_info: dict[str, Any] | None = Field(None, description="文件信息")

    # 媒体文件
    image_url: str | None = Field(None, description="图片预览 URL（已废弃，请使用 media_url）")
    media_url: str | None = Field(None, description="媒体文件预览 URL（图片/视频/音频）")
    chunk_type: str | None = Field(None, description="分块类型: text/image/video/audio")


class SearchResponse(BaseModel):
    """检索响应"""

    model_config = ConfigDict(from_attributes=True)

    # 结果列表
    results: list[SearchResult] = Field(..., description="检索结果列表")

    # 统计信息
    total: int = Field(..., description="结果总数")
    query: str = Field(..., description="原始查询文本")

    # 检索参数
    search_mode: str = Field(..., description="实际使用的检索模式")
    original_mode: str | None = Field(None, description="原始请求的检索模式（发生降级时有值）")
    mode_fallback: bool = Field(default=False, description="是否发生了模式降级")
    top_k: int = Field(..., description="请求的返回数量")
    vector_weight: float | None = Field(None, description="向量检索权重（回显入参）")
    bm25_weight: float | None = Field(None, description="BM25 检索权重（回显入参）")
    content_weight: float | None = Field(None, description="内容字段权重（回显入参）")
    question_weight: float | None = Field(None, description="问题字段权重（回显入参）")
    rrf_k: int | None = Field(None, description="RRF 平滑参数（回显入参）")
    score_threshold: float | None = Field(None, description="最低分数阈值（回显入参）")

    # LLM 回答（当 llm.enabled=true 时返回）
    answer: str | None = Field(None, description="LLM 生成的回答（启用 LLM 时返回）")
    answer_model: str | None = Field(None, description="生成回答使用的模型名称")
    answer_elapsed_ms: float | None = Field(None, description="LLM 回答耗时（毫秒）")

    # 性能指标
    elapsed_ms: float | None = Field(None, description="检索耗时（毫秒）")
    cached: bool = Field(default=False, description="结果是否来自缓存")

    # 查询改写信息（启用 query_rewrite 时返回）
    rewritten_queries: list[str] | None = Field(
        None,
        description="查询改写后的问题列表（sub_query 时为子问题，hyde 时为假设性文档）",
    )


class SearchModeItem(BaseModel):
    """单个检索模式描述"""
    mode: str = Field(..., description="检索模式标识")
    label: str = Field(..., description="检索模式显示名称")
    description: str = Field(..., description="检索模式描述")
    requires_question_generation: bool = Field(..., description="是否需要启用问题生成")


class SearchModesResponse(BaseModel):
    """可用检索模式列表响应"""
    model_config = ConfigDict(from_attributes=True)
    modes: list[SearchModeItem] = Field(..., description="可用检索模式列表")
    total: int = Field(..., description="可用模式总数")


# 检索模式定义
SEARCH_MODES: list[dict[str, Any]] = [
    # 内容模式
    {"mode": "content_bm25", "label": "内容全文检索", "description": "使用 BM25 算法对内容进行全文检索", "requires_question_generation": False},
    {"mode": "content_vector", "label": "内容向量检索", "description": "使用向量相似度对内容进行语义检索", "requires_question_generation": False},
    {"mode": "content_hybrid", "label": "内容混合检索", "description": "结合 BM25 和向量检索的内容混合检索", "requires_question_generation": False},
    # 问题模式
    {"mode": "question_bm25", "label": "问题全文检索", "description": "使用 BM25 算法对假设问题进行全文检索", "requires_question_generation": True},
    {"mode": "question_vector", "label": "问题向量检索", "description": "使用向量相似度对假设问题进行语义检索", "requires_question_generation": True},
    {"mode": "question_hybrid", "label": "问题混合检索", "description": "结合 BM25 和向量检索的问题混合检索", "requires_question_generation": True},
    # 全字段模式
    {"mode": "all_bm25", "label": "全字段全文检索", "description": "对内容和问题同时进行 BM25 检索", "requires_question_generation": True},
    {"mode": "all_vector", "label": "全字段向量检索", "description": "对内容和问题同时进行向量检索", "requires_question_generation": True},
    {"mode": "all_hybrid", "label": "全字段全算法融合", "description": "对所有字段同时使用 BM25 和向量检索，并通过 RRF 融合", "requires_question_generation": True},
]

# 模式降级映射
SEARCH_MODE_FALLBACK = {
    "question_bm25": "content_bm25",
    "question_vector": "content_vector",
    "question_hybrid": "content_hybrid",
    "all_bm25": "content_bm25",
    "all_vector": "content_vector",
    "all_hybrid": "content_hybrid",
}


# ========== 跨空间全局检索（消费侧入口） ==========

class GlobalSearchRequest(BaseModel):
    """跨空间全局检索请求（门户/顶栏搜索直达的消费侧入口）。

    与单库 SearchRequest 的差异：无 space/kb 路径参数（范围 = 用户可访问
    空间的全部活跃库）；不支持 query_rewrite（改写是查询级 LLM 调用，fan-out
    下会放大 N 倍且合并语义未定义）与 weights/rerank/expansion 等专家参数。
    """

    query: str = Field(
        ...,
        min_length=1,
        max_length=2000,
        description="查询文本",
        examples=["跨空间的入职流程说明"],
    )

    search_mode: SearchMode = Field(
        default=SearchMode.CONTENT_HYBRID,
        description="检索模式（逐库按能力回退：无问题生成的库降级 content_*，无 embedding 的库降级 BM25）",
    )

    top_k: int = Field(
        default=10,
        ge=1,
        le=50,
        description="合并后返回数量（每库按此抓取再 RRF 融合）",
    )

    score_threshold: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="库内分数阈值（跨库分数来自不同模型，仅库内生效）",
    )

    llm: SearchLLMConfig | None = Field(
        default=None,
        description="LLM 回答配置（启用时对合并 Top5 单次生成）",
    )

    filters: SearchFilters | None = Field(
        default=None,
        description="元数据过滤（tags OR 语义；带过滤的库内检索不走缓存）",
    )

    use_cache: bool = Field(
        default=True,
        description="是否使用库级检索缓存（缓存键按库分段，跨请求复用）",
    )


class GlobalSearchSkippedKB(BaseModel):
    """未参与全局检索的知识库及原因。"""

    model_config = ConfigDict(from_attributes=True)

    kb_id: int = Field(..., description="知识库 ID")
    kb_name: str = Field(..., description="知识库名称")
    space_id: int = Field(..., description="所属空间 ID")
    reason: str = Field(
        ...,
        description=(
            "跳过原因：fan_out_limit（超参与库上限被截断）/ error"
            "（单库检索失败，或所属空间的 Embedding 模型在当前账号下不可用）"
        ),
    )


class GlobalSearchResult(SearchResult):
    """全局检索结果项：单库结果补空间/知识库来源信息。"""

    space_name: str | None = Field(None, description="来源空间名称")
    kb_name: str | None = Field(None, description="来源知识库名称")


class GlobalSearchResponse(BaseModel):
    """跨空间全局检索响应。"""

    model_config = ConfigDict(from_attributes=True)

    results: list[GlobalSearchResult] = Field(..., description="RRF 融合排序后的结果列表")
    total: int = Field(..., description="返回结果数")
    query: str = Field(..., description="原始查询文本")
    search_mode: str = Field(..., description="请求的检索模式（逐库可能回退）")
    top_k: int = Field(..., description="请求的返回数量")
    searched_kbs: int = Field(..., description="实际参与检索的知识库数")
    skipped_kbs: list[GlobalSearchSkippedKB] = Field(
        default_factory=list,
        description="未参与的库及原因（截断/单库失败）",
    )
    answer: str | None = Field(None, description="LLM 生成的回答（llm.enabled 时返回）")
    answer_model: str | None = Field(None, description="生成回答使用的模型名称")
    answer_elapsed_ms: float | None = Field(None, description="LLM 回答耗时（毫秒）")
    answer_error: str | None = Field(
        None,
        description="LLM 回答失败降级说明（生成失败/空回答时返回，检索结果不受影响）",
    )
    elapsed_ms: float | None = Field(None, description="总耗时（毫秒）")


# ========== 知识库模型配置 ==========

class KnowledgeBaseModelConfigResponse(BaseModel):
    """知识库模型配置响应"""

    model_config = ConfigDict(from_attributes=True)

    # Embedding 模型配置
    embedding_model: str | None = Field(
        None,
        description="知识库使用的 Embedding 模型名称"
    )
    embedding_dimension: int | None = Field(
        None,
        description="Embedding 向量维度"
    )

    # 默认 LLM 模型（全局配置）
    default_llm_model: str | None = Field(
        None,
        description="默认 LLM 模型名称（用于查询改写等）"
    )

    # 默认 Rerank 模型（全局配置）
    default_rerank_model: str | None = Field(
        None,
        description="默认 Rerank 模型名称"
    )

    # 可用模型列表
    available_embedding_models: list[str] = Field(
        default_factory=list,
        description="用户可用的 Embedding 模型列表"
    )
    available_llm_models: list[str] = Field(
        default_factory=list,
        description="用户可用的 LLM 模型列表"
    )
    available_rerank_models: list[str] = Field(
        default_factory=list,
        description="用户可用的 Rerank 模型列表"
    )

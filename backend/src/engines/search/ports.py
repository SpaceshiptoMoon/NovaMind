"""
Web 搜索端口 WebSearchPort，定义 WebSearchResult 数据类。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass
class WebSearchResult:
    """联网搜索单条结果。

    ``content`` / ``score`` 为可选字段（向后兼容：部分消费方只读 title/url/snippet；
    需要全文与排序信号的消费方经 shared/search/web_search_factory 组装后读取）。
    """

    title: str
    url: str
    snippet: str
    content: str = ""
    score: float = 0.0


@runtime_checkable
class WebSearchPort(Protocol):
    """联网搜索端口：消费方经依赖注入使用，不直接绑定具体搜索供应商。

    唯一装配入口在 shared/search/web_search_factory（历史上曾服务 agent 工具与
    resume/deep_research 消费方，均已随 2026-11-15 工作台剥离）。
    """

    async def search(
        self, query: str, max_results: int = 5
    ) -> list[WebSearchResult]:
        """执行联网搜索，返回标题/URL/摘要列表。

        Args:
            query: 查询文本。
            max_results: 结果条数上限。

        Returns:
            WebSearchResult 列表。
        """
        ...


class ProviderWebSearchPort:
    """``WebSearchPort`` 引擎默认宿主实现：委托已构造的 ``ExternalSearchService``。

    纯 engines 实现，不读 YAML、不 import setting/features；底层 service 由
    ``build_web_search_port_from_provider`` 或宿主装配点显式注入。
    ``service`` 为 ``None`` 时 ``search`` 抛 ``WebSearchError``。
    """

    def __init__(self, service: object | None = None):
        # service 应为 ExternalSearchService 实例。
        """注入已构造的底层搜索 service（应为 ExternalSearchService 实例）；None 时 search 抛 WebSearchError。"""
        self._service = service

    async def search(
        self, query: str, max_results: int = 5
    ) -> list[WebSearchResult]:
        """委托底层 service 搜索并归一化为 WebSearchResult；service 未注入时抛错。

        Args:
            query: 查询文本。
            max_results: 结果条数上限。

        Returns:
            归一化后的 WebSearchResult 列表。

        Raises:
            WebSearchError: 构造时未注入底层搜索 service。
        """
        if self._service is None:
            from novamind.engines.search.errors import WebSearchError

            raise WebSearchError("WebSearchPort 未注入底层搜索 service")
        results = await self._service.search(query=query, max_results=max_results)  # type: ignore[attr-defined]
        return [
            WebSearchResult(
                title=getattr(r, "title", "") or "",
                url=getattr(r, "url", "") or "",
                snippet=getattr(r, "content", "") or "",
                content=getattr(r, "content", "") or "",
                score=float(getattr(r, "score", 0.0) or 0.0),
            )
            for r in results
        ]

    async def close(self) -> None:
        """委托底层 service.close() 释放 HTTP client 等资源（service 未注入时无操作）。"""
        if self._service is None:
            return
        close = getattr(self._service, "close", None)
        if close is None:
            return
        await close()  # type: ignore[misc]


__all__ = [
    "WebSearchResult",
    "WebSearchPort",
    "ProviderWebSearchPort",
]
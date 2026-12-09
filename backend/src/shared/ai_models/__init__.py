"""
AI 模型客户端统一入口

提供 LLM、Embedding、Rerank 客户端的统一导入。
支持协议: openai / qwen_video / anthropic / ollama
"""

from novamind.shared.ai_models.base_model import BaseEmbedding, BaseLLM, BaseRerank
from novamind.shared.ai_models.embedding import (
    OllamaEmbedding,
    OpenAICompatibleEmbedding,
)
from novamind.shared.ai_models.llm import (
    AnthropicLLM,
    OllamaLLM,
    OpenAICompatibleLLM,
)
from novamind.shared.ai_models.rerank import CompatibleRerankClient
from novamind.shared.ai_models.vlm import create_vlm_client

__all__ = [
    "BaseLLM",
    "BaseEmbedding",
    "BaseRerank",
    "OpenAICompatibleLLM",
    "AnthropicLLM",
    "OllamaLLM",
    "OpenAICompatibleEmbedding",
    "OllamaEmbedding",
    "CompatibleRerankClient",
    "create_vlm_client",
]

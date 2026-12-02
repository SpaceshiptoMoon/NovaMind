# NovaMind × Claude Code 集成

本目录存放 Claude Code 与 NovaMind 知识库集成的资产。

## 给部署方终端用户

- **skill 安装包**：[`docs/skill-package/novamind-kb/`](../docs/skill-package/novamind-kb/)
  （`SKILL.md` + `INSTALL.md` + `scripts/kb_search.py`；三步安装：装 skill → 建 key →
  注册 MCP server 或设 `NOVAMIND_API_KEY` 环境变量）
- **完整配置指南**：[`docs/agent/claude-code-mcp-setup.md`](../docs/agent/claude-code-mcp-setup.md)

## 给本仓库协作者

- skill 已随仓库分发在 `.claude/skills/novamind-kb/`（项目级自动生效），
  与打包源 `docs/skill-package/novamind-kb/` 为**双副本同步分发**（2026-12-03
  起两处逐字节一致；曾因无同步门禁各自漂移，现已由
  `backend/tests/engines/document/test_skill_package_parity.py` 门禁守护）。
  **改动 skill 内容以 `docs/skill-package/` 为源，改完必须同步复制到
  `.claude/skills/`**；
  含两条检索路径：MCP tool（首选，注册后可用）与
  `scripts/kb_search.py`（裸 JSON-RPC，仅需 `NOVAMIND_API_KEY` 环境变量，
  MCP 未注册时 Claude 自动降级走它）；
- key 管理接口：`/api/v1/agent-api/keys`（实现见 `backend/src/features/agent_api/`）。

## 快速开始

```bash
# 1. 创建 key（见配置指南第一节），然后：
claude mcp add --transport http novamind-kb http://127.0.0.1:8100/mcp \
  --header "X-API-Key: <你的 key>"
# 2. 重启 Claude Code 会话，直接自然语言问知识库
#    （不注册 MCP 时：export NOVAMIND_API_KEY=<key> 后 skill 走脚本路径）
```

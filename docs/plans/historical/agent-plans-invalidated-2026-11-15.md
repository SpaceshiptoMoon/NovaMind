# Agent 能力三篇计划失效存根（2026-11-15 工作台剥离）

> 本存根归档三篇 agent 能力计划的定位与未竟项。三篇计划描述的 agent 工作台已于 2026-11-15
> 整体剥离删除，正文已压缩归档于此；剥离决策见
> [`../../workbench-stripdown-and-knowledge-service-pivot.md`](../../workbench-stripdown-and-knowledge-service-pivot.md)。
> 原文全文见 git 历史（本存根创建前同目录的三个源文件）。

## 三篇计划定位与未竟项

- **agent-capability-enhancement-plan.md**：子 agent 委派 / 中间件治理 / 危险审批 / 可观测性 / Plan-Execute 五能力的实施底稿，按性价比排为 E1-E8 八个批次（E1 token/cost 统计 → E2 输出预算 hook → E3 循环检测 → E4 审批检测 → E6 子 agent → E7 Plan-Execute → E5 异步审批 → E8 OTel）。未竟项：E1-E8 全部批次均未实施，随剥离作废。
- **agent-capability-pluggable-plan.md**：Agent 能力（工具/MCP/搜索）可插拔化设计。决策结论：2026-08 用户否决聊天页能力开关与供应商选择（D1 移除聊天页「联网搜索」开关、D2 不做聊天页供应商下拉，工具只在创建 Agent 时选择、供应商走用户首选 → YAML 兜底），G2/G3 作废。未竟项：G4（MCP 管理 UI 死代码未接线）、G5（MCP 未连接静默失败无提示）、G6（MCP 显示无名称/工具无分组）、G7（无统一能力目录端点）四项待办随剥离作废。
- **agent-mem0-integration-plan.md**：长期记忆接入 Mem0（写入期提取+调和引擎，读取链路零改动）。未竟项：P0 PoC 已通过（2026-10-16），P1 核心管线、P2 行为验证、P3 轮末巩固均未实施，随剥离作废。

## mem0 PoC 精华（真金白银验证的结论，换宿主仍可用）

实测环境：mem0ai 2.2.1 + 自研网关（LLM）+ dashscope embedding + 本机 ES 9.3.2，三连通全部打通。

| # | 事实 | 对设计的影响 |
|---|---|---|
| 1 | **mem0ai 2.2.1 依赖 openai 3.31.0，其传输层是 httpx2（不是 httpx）**，header 值强制 ascii 编码 | api_key 解密产物必须纯 ASCII；构造后应自检 |
| 2 | ES provider 拼 `host:port`，host 带端口号会变成 `9200:9200` | 配置 host 不带端口，port 单独传 |
| 3 | 网关**没有** `/v1/embeddings`（只有 chat/completions） | embedder 必须走用户模型配置的原始连接参数（dashscope 等），LLM 走网关 |
| 4 | `user_model_configs.model_type` 是**整数枚举**（1=llm，2=embedding） | 按 int 枚举查连接参数 |
| 5 | 事件返回结构：`{"results": [{"event": "ADD", "memory": "...", "id": ...}]}`（v1.1 模式）；冲突改写实测产出**新 ADD 而非 UPDATE** | 防御性解析按 `results[].event` 设计；如需真正 UPDATE/DELETE 调和要评估 `version: "v2"` 模式 |
| 6 | `search/get_all` 用 `filters={"user_id":..., "agent_id":...}` + `top_k`；`delete_all` 反而用顶层 `user_id=`（API 风格不统一） | 封装层吸收 API 差异 |
| 7 | metadata 过滤隔离性验证通过（错误 user 检索 0 命中） | 单 collection + metadata 过滤方案可行 |
| 8 | ES 索引字段：`text` / `vector`(dense_vector) / `metadata`(user_id/agent_id/data/hash/text_lemmatized) | hash 字段是 mem0 去重依据 |
| 9 | LLM 网关对 mem0 的提取 prompt（json_object + 中文）响应正常 | 网关无需改造 |
| 10 | 独立进程解密必须先 `configure_encryption_key(...)`，否则静默解出乱码 | 连接参数必须走启动期已装配的 ModelConfigService，禁止裸调 decrypt |

**选型结论（2026-10-16）**：入选 Mem0——纯 SDK 内嵌、ES 官方支持、~63K★ 采用度最广、ADD/UPDATE/DELETE 事实操作调和能力最强；否决 Zep（Zep CE 已废弃，自托管只剩 Graphiti 引擎需自建周边+Neo4j，时序推理非企业知识库痛点）、Letta（接管整个 agent 运行时，等于放弃自研引擎）、Cognee/Memobase（需自带存储栈，调和能力弱于 Mem0）、LangMem（绑死 LangGraph）；各厂商 LoCoMo/LongMemEval benchmark 互相矛盾且均为自发布，不作为选型依据。

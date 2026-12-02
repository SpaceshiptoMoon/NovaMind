# REFACTOR-ragflow-style-record：ragflow 务实单体迁移记录

> **状态**：✅ 已完成——2026-09-21 round1（批次 0-6）全部执行并合并 main，round2 随后完成；另有第三轮仪式清除（commit f49558c..145f1b2）未单独成文。
> **本文来源**：由 `REFACTOR-ragflow-style-migration.md`（414 行）与 `REFACTOR-ragflow-style-alignment-round2.md`（115 行）两篇合并压缩而成（2026-12-03 文档整理，两源文件已删除，原文见 git 历史）。
> **规则权威**：R1-R6 规则权威文本现承接于 `backend/AGENTS.md` 与 `backend/CLAUDE.md`（「import 依赖规则」节，约 :116 处），本文只留决策与教训。

## 一、决策背景

前置审计：《NovaMind 项目问题审计报告》（2026-09-20）。审计结论：端口-适配器骨架质量不低（engines 层零违规、AST 门禁有效），但 features 层横向依赖 80+ 条边失守、port 仪式未推广到全部边界、工程护栏滞后于功能。

**用户决策**：放弃"分层铁律 + 端口注入"路线，整体转向 ragflow 式务实单体——全局中心 + 直接 import + 工厂自注册 + 胖服务类，用"依赖指向公认中心 + import 无环"替代"依赖倒转"。基线 main @ 32c39ff，上游风格参照 `.tmp/ragflow`。

ragflow 机制对照（已核实）：

| ragflow 机制 | NovaMind 对应物 |
|---|---|
| 全局配置中心，人人可 import（`common/settings.py`） | `setting/yaml_config/loader.py` 的 `get_config()`（已存在） |
| 工厂自注册：类挂 `_FACTORY_NAME`，模块扫描入注册表（`rag/llm/__init__.py`） | `shared/ai_models/`（迁移批次 2 引入） |
| 跨模块只走对方 service 公共类 | features 间直接 import service |
| 胖路由直接 import DB 模型 | wiki_routes 直查合法化（但算法仍须出路由） |
| 有门禁，规则不同 | "无环 + 禁私有 + 禁 HTTPException"三门禁替换单向依赖门禁 |

迁移消化的存量：6 feature 共 16 个适配器文件（1636 行）、engines/shared/core 十余个端口 Protocol 文件、单向依赖门禁测试 ×2、两处 CLAUDE.md"单向依赖铁律"文本面。

## 二、R1-R6 规则摘要（详版见 backend/AGENTS.md §import 依赖规则）

- **R1 废止分层铁律，新约束是 import 无环**：各层之间允许任意方向 import，机器门禁（AST 全图 + Tarjan SCC）保证 `src/` 模块级 import 图（含函数内懒 import）无环。（后续 2026-10-29 收紧：engines→features/setting 全域禁止并约定不回退，以 backend/AGENTS.md 为准。）
- **R2 跨 feature import 走公共面**：只 import 对方 services 公共类 / schemas / models 显式导出，不碰对方 repository 内部与下划线私有成员（机器门禁）；防环细则——需要对方数据但对方 service 已依赖自己时，import 对方 models 直查（典型：user ↔ knowledge_space）。
- **R3 全局中心清单**（只进不改，热点文件串行编辑）：`get_config()`、PromptManager、`shared/ai_models/` 模型客户端工厂、storage client_factory、web 搜索唯一工厂、`shared/mq/`。
- **R4 引擎不再定义 Protocol 端口**：引擎需要宿主能力时直接收具体类（PromptManager / ModelConfigService）或普通参数。（后续 2026-10-29 再次反转为"引擎接口不带业务形状"——抽象接口归引擎侧定义、业务实现注入，详版见 backend/AGENTS.md。）
- **R5 工厂自注册**：模型客户端（llm/embedding/rerank/asr）与 web 搜索源以 `_FACTORY_NAME` 属性 + 模块扫描注册，消灭 if-else 供应商分支链。
- **R6 与风格无关的硬规则全部保留**：BaseAPIError 体系、`begin_nested()` SAVEPOINT、密钥加密、异步密码哈希、JWT 黑名单、FileValidator 魔数校验、参数化查询、路由与模块 init 注册、openapi 快照 / 鉴权覆盖 / 源码编码门禁。

## 三、决策记录（ADR，原文保留）

- **ADR-1 引擎"零依赖单测"弱化**：引擎将 import PromptManager/ModelConfigService 等。缓解：引擎 API 仍以参数传值为主，测试可 monkeypatch 具体类。
- **ADR-2 多 agent 冲突面增大**：中心文件成热点。缓解：单点文件串行工作流不变（worktree 划分 §9）。
- **ADR-3 标记耦合（config dict 穿透）接受**：ragflow 常态；dict 键契约在消费点注释，不做全链路类型化。
- **ADR-4 全局单例接受并规范化**：ClientFactory/PromptManager/ws_manager 保留；ws_manager 多 worker 失效记录为已知限制（触发条件：部署改多 worker 时引入 Redis pub/sub）。
- **ADR-5 feature 边界由机器门禁降级为"无环 + 禁私有 + service/models-only 约定"**：无环门禁防最坏情况。
- **ADR-6 ToolContext 保留为运行时上下文总线**（v2 新增）：14 键机制是 ragflow 式 context 传递，非端口仪式；Protocol 注解死、键与机制留、值换具体类。`db_session`/`session_id` 两键引擎层零消费（附录 D），暂留（宿主工具在用），不扩新键。
- **ADR-7 适配器"降级"而非"全删"**（v2 新增）：agent 5 个适配器含真实宿主逻辑（权限、查询、记忆存取），改名为宿主助手类保留代码；纯透传适配器（search_config、retrieval、registry）才整删。
- **ADR-8 skill 双配置源（admin_settings.json + YAML）不在本迁移范围**：涉及存量数据兼容，另行决策。

## 四、round2 对齐完成结论（2026-09-21）

三路全项目审计（仪式层盘点 / 门禁白名单与死码 / 引擎层与重复实现）发现的第二轮对齐项：3 个真 bug（其中 1 个断链依赖挂 3 条活路由）、7 个 adapters 目录仪式残留、11 条门禁白名单、四强厚路由、ASR 集群重复实现。

- **批次 0 P0 修 bug**（4139837 + 69cffbe）：①`user/api/dependencies.py` 懒 import 已删除的 knowledge_space_info_adapter 且传 ModelConfigService 已不接受的 kwarg，ks search_routes / qa ai_chat_routes / agent routes 三条活路由请求即 ImportError → 删死分支按现签名重写；②`agent/sandbox/config.py` import 不存在的 config_manager 被 except 吞（sandbox YAML 配置从未生效）→ 改 `get_config()`；③qa ai_chat_service TYPE_CHECKING import 已删除的 shared.retrieval_port → 删除。另修一处测试断言按串行序写死（修测试不修引擎，响应脚本按消息形状匹配）。
- **批次 1 死码清扫 + 白名单清零**（b83e583）：删 6 个零引用 exceptions shim、core/compat 空目录、agent web_search_adapter 死 shim、wiki_routes._finalize_links 死函数、6 个死 as_*_port 工厂等；11 条门禁白名单条目重命名转公共，目标清零。
- **批次 2 deep_research adapters 拆除**（6b89c73）：`git mv` 保字节迁 services/（internal_search_source / web_search_source / source_registry），删 adapters/ 目录；web 搜索构造委托 `shared/search` 共享工厂，删 HostWebSearchPort/as_web_search_port；可插拔四接入点保形。
- **批次 3 agent/ks/user adapters 收编**（1bf711d）：残余 adapters 收编或删除；`engines/agent/ports.py`（8 个纯 dataclass）改名 `context_types.py`；删 DocumentIngestionPort。Protocol 处置结论：Logger/PathStrategy/IndexSchema/NotificationPort/CachePort/WebSearchPort/SearchSourcePort 保留（typing 或真扩展点），仪式性 Protocol 删。
- **批次 4 四强厚路由减薄**（623199b / 02c93e5 / b141784 / 0fcfb6e，每文件独立 commit）：wiki_routes / document_routes / user_routes / skill routes 各自 repo 直构、裸 SQL、组装逻辑下沉 service；标准"参数解析 + Depends 鉴权 + 调 service"；openapi 快照全绿。
- **批次 5 重复实现收敛**（e9d0be3）：ASR 三协议实现从 audio_utils（796 行）迁 `shared/ai_models/asr/`（R3 中心），R5 工厂自注册（local/dashscope/openai-whisper）；3 处 elif 协议分派链查表化。**教训：保住 ASR 专用单线程 executor 隔离（d01f219 教训，不可丢）。**
- **批次 6 决策为方案 A**：4 个单消费方引擎保持现状，折回改为按需触发（无代码改动）。

收尾全量 pytest 基线 1552 通过、零已知失败；每批以三门禁（无环 / 禁私有 / 禁 HTTPException）+ openapi 快照验证。

## 五、本次合并删除的内容

- round1 批次 0-6 任务级拆解（护栏先行 / 规则换轨 / 中心建设 / 引擎与端口去 Protocol / feature 横向收编 / 重复实现收敛 / 死码清理）——已全部执行完毕，任务级细节失去现势价值。
- 附录 A-G 资产清单（无 marker 测试文件、端口消费总表、wiki 处置表、ToolContext 14 键处置、"单向依赖"文本清理清单、架构门禁处置表、search_mode 字面量清单）——已随代码演进全部漂移；上文 ADR-2/ADR-6 中的 §9、附录 D 引用即指向这些已删章节，仅作历史痕迹保留。
- 原文见 git 历史：`docs/plans/historical/REFACTOR-ragflow-style-migration.md` 与 `docs/plans/historical/REFACTOR-ragflow-style-alignment-round2.md`。

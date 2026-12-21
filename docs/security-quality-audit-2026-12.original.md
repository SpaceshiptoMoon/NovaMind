> ⚠ **存档，非现行清单**：这是 2026-12-19 的原始审计全文，未经确认，其中多条已被证伪或修正，请勿据此修复。
> 现行清单（只含已确认问题）见 `security-quality-audit-2026-12.md`。本文件于 2026-12-21 重写现行清单前保存，以下正文未作任何改动。

# NovaMind 安全与代码质量审计总报告（2026-12）

> 生成日期：2026-12-19
> 方法：Trail of Bits skills（static-analysis / insecure-defaults / sharp-edges / supply-chain-risk-auditor / variant-analysis / spec-to-code-compliance / differential-review / agentic-actions-auditor）+ addyosmani/code-simplification + 6 路并行专项审计 agent
> 工具：semgrep 1.190.0（官方 9 组规则集 + Trail of Bits/elttam/Apiiro 第三方规则）、pip-audit、npm audit、AST 结构扫描（自研）
> 范围：`backend/src` 全部 486 个 .py（3380 函数 AST 全解析）、`frontend/src` 全部、`.github/workflows/ci.yml`、uv.lock / package-lock.json
> 状态标记：⛔ 提交前阻塞 · 🔴 HIGH · 🟠 MEDIUM · 🟡 LOW · 🔵 简化机会 · ✅ 已驳回/豁免
> 所有 ID 稳定可引用（B-01 / H-01… / M-01… / L-01… / S-01…），修复后在本文档登记状态即可。

---

## 0. 提交前阻塞（1 项）

| ID | 位置 | 问题 | 修复 |
|---|---|---|---|
| B-01 | `features/user/api/model_config_routes.py:48` | 使用 `ModelProviderInfo` 未 import → `GET /api/v1/user/model-providers` 触发即 NameError 500（**当前未提交代码**） | 补 `from novamind.features.user.schemas.model_config_schema import ModelProviderInfo` |

---

## 1. 🔴 HIGH（6 项）

### H-01 npm 前端依赖 3 critical + 12 high
`frontend/package-lock.json`。critical：cross-spawn（命令注入）、shell-quote、vite（路径穿越 / fs.deny 绕过 / dev-server RCE，仅开发期暴露）。high 中 **axios（认证绕过）、dompurify（XSS）、vue/@vue/server-renderer（XSS）、js-cookie（原型劫持）为 RUNTIME 依赖**（随产物上线）。
修复：`npm audit fix` + 逐包核对 breaking change + 前端回归。

### H-02 pip 后端 293 条已知漏洞告警
`backend/uv.lock` 锁定版本 vs PYSEC/CVE：pillow 12.1.0（**79**）、aiohttp 3.13.4（45）、filelock（31）、pypdf（26）、pyjwt 2.10.1（21）、urllib3 2.3.0（14）、cryptography（13）、python-multipart（12）、mcp（11）、starlette 0.50.0（10，**修复线 1.1.0+ 需联动 fastapi 升级**）、soupsieve（10）。已抽样核实非误报。
修复：`uv lock --upgrade-package <pkg>` 分批升级 + 后端全量测试。

### H-03 长效 JWT 进 URL 查询串
`frontend/src/api/knowledge/document.ts:280`（`?token=<JWT>`）+ `core/auth/dependencies.py:173`（media 端点查询串兜底认证）。JWT 进入浏览器历史 / 反代 access log / Referer 链，泄露窗口 = token 有效期。
修复：后端签发分钟级一次性播放票据，或 Cookie 鉴权。

### H-04 前端 token 全存 localStorage + XSS 单闸门
`frontend/src/api/index.ts:60-69`：access+refresh token 存 localStorage（XSS 可窃+离线重放）；全站 XSS 防线单点压在 dompurify（带未修复 advisory）上，4 个 v-html sink。
修复：refresh 迁 HttpOnly+Secure+SameSite cookie，access 保内存态；dompurify 升级跟踪。

### H-05 DashScope 探针覆写进程级全局凭据
`ai_models/asr/dashscope_client.py:21-41` + `connection_testers/asr.py:153`。探针 `configure_dashscope(api_key_A)` 覆写全局 → 与后台转写/OCR 并发互串账号；空 key 半更新语义静默沿用上一调用者凭据 → 假阳性「连接成功」。
修复：探针显式传参（Transcription.call 支持 per-request key）；空 key 抛错。

### H-06 anthropic 异常翻译在主入口缺失
`ai_models/llm/anthropic_llm.py:401,472`。`generate_text/stream` 无 `translate_provider_error` → 调用方按契约 `except ModelRateLimitError` 静默不命中（同类另 4 个方法已翻译）。
修复：补齐翻译或收口到基类模板方法。

---

## 2. 🟠 MEDIUM（26 项）

### 凭据与撤销链
| ID | 位置 | 问题 |
|---|---|---|
| M-01 | `auth_service.py:489-515` + `user_routes.py:200-228` | 仅 access token 登出 → 被偷 refresh family 存活 7 天（fail-open，依赖客户端自愿传 refresh_token） |
| M-02 | `core/auth/ws_auth.py:38-82` + `notification/api/routes.py:110-145` | 改密/拉黑后 WS 长连接不失效（receive 循环无重校验） |
| M-03 | `user_service.py:658-694` + `agent_api/api/dependencies.py:22` | 强制改密不吊销 API key（gated 账号保留完整 /v1 + /mcp 通道） |
| M-04 | `user_routes.py:322-369` + `user_service.py:526-537` | `PUT /users/{id}` 改密免验旧密码（弱路径绕过强路径 → 永久接管） |
| M-05 | `core/security/config_validator.py:38-60` | `.env.example` 占位值（your-jwt-secret-key 等 4 个）不在 `INSECURE_SECRET_PATTERNS`；`encryption_key` 无强度检测（逐字复制模板部署 → JWT 可伪造、加密退化公开已知密钥） |

### 文档解析攻击面
| ID | 位置 | 问题 |
|---|---|---|
| M-06 | `deepdoc/parsers/ofd.py:43-79` | 唯一未过 `guard_office_zip` 的 zip 消费者（zip-bomb OOM）；`document_file_types.py:53` 注释与实现不符 |
| M-07 | `deepdoc/parsers/upstream/markdown_parser.py:54-100,224-238`（vendored） | 表格正则多项式回溯，单个 .md/.html 拖死解析线程 |
| M-08 | `media/ocr/qwen.py:102-130`（疑似） | PDF 渲染无页数/MediaBox 几何上限（超大页面首页即 OOM） |
| M-09 | `core/middleware/startup_manager.py:299,364` + `document_task_repository.py:354` | `text()` SQL 拼接模式（`%s` 表名 / `+ where_clause`；当前值代码可控，违反参数化纪律） |
| M-10 | `deepdoc/parsers/excel.py:1195,1273,1342`（vendored） | stdlib xml 解析不可信文档（实体炸弹面）→ 换 defusedxml |

### ai_models 配置 footgun
| ID | 位置 | 问题 |
|---|---|---|
| M-11 | `base_model.py:86-89` + `model_config_service.py:649` | extra_config `"timeout": null` → httpx 无限超时 + 占死并发槽（客户端永久 wedge）；`0` 同灭 |
| M-12 | `base_model.py:206` + `:651` | `"max_concurrent": 0` → `Semaphore(0)` 无声死锁 |
| M-13 | openai/ollama/embedding/rerank 四线 | `max_retries` 构造参数被 tenacity 硬编码 3 次无视（唯一生效 anthropic） |
| M-14 | `connection_testers/llm.py:120-131` | 探针梯子 stream_only×强制思考组合死路（能成功的组合从未尝试） |
| M-15 | `anthropic_llm.py:310-319,380-385` + `connection_testers/llm.py:26` | thinking 预算下限 1024 ≥ max_tokens 必败 400；temperature 未联动官方约束；探针常量 512 恒败 |
| M-16 | `ollama_embedding.py:146-170` | `batch_size=None` TypeError（openai 线回退默认——同接口两语义） |
| M-17 | `embedding/openai_compatible.py:108` vs `ollama:85` | 维度校验失败两线抛不同异常类型 |
| M-18 | `openai_compatible.py:295` vs anthropic/ollama | 默认 `max_tokens` 三线分裂 16384 vs 2048（成本/截断随 provider 漂移 8 倍） |
| M-19 | `rerank/cohere_rerank.py:157-173` | 不做异常翻译 + schema 漂移裸 KeyError + `top_k=0` 静默空结果 |

### 缓存与前端
| ID | 位置 | 问题 |
|---|---|---|
| M-20 | `base_model.py:199-201` + `search_service.py:322` | `cache_signature` 不含 quirks（think/num_ctx 影响输出却不在缓存键 → 改写缓存串键） |
| M-21 | `frontend/src/api/index.ts:348-366` | upload 的 `JSON.parse` 无 try/catch → 解析异常时 Promise 永久挂起（静默失败） |
| M-22 | `frontend/src/api/notification.ts:152` | WS 把 JWT 放 `Sec-WebSocket-Protocol` 头（进网关日志） |
| M-23 | `frontend/.env.example:1` | `VITE_API_BASE_URL=http://localhost:8100` 覆盖代码层安全默认（相对路径）→ 按模板构建即死地址 |
| M-24 | `DocumentCompareView.vue:149-258` + `document.ts:202,265` | blob URL 无人 revoke（注释与 API 契约互相矛盾），每次挂载泄漏整文件 |
| M-25 | `api/knowledge/evaluation.ts:169-191` | 裸 fetch 绕过 request 封装 + localStorage 第二 token 真源（无 401 刷新链） |

### 第一轮已报（保持）
| ID | 位置 | 问题 |
|---|---|---|
| M-26 | `core/middleware/startup_manager.py:299,364` + `document_task_repository.py:354` | `text()` SQL 拼接模式（同 M-09 前身编号，保留交叉引用） |

---

## 3. 🟡 LOW（30 项）

**core**：L-01 `/health/detailed` 未认证泄露 `model_dir`（health_check.py:129,186）· L-02 `/docs`/`/redoc` 常开依赖 nginx 假设（app_factory.py:108）· L-03 media `?token=` 查询串（H-03 后端侧）· L-04 `database.ssl` 默认关且模板未暴露（database.py:77）· L-05 validator 对 None 密码崩溃（config_validator.py:138-142）

**凭据链**：L-06 豁免清单 `endswith` 匹配面过宽（core/auth/dependencies.py:37-52）· L-07 无账户级爆破锁定（rate_limit.py:208-214）· L-08 `translate_provider_error` raw_detail 可带 `key=` 进日志/响应（errors.py:175-183 + openai_gateway_service.py:55）· L-09 `SecurityConfig.secret_key` dataclass 默认 `""`（config.py:253）· L-10 额度词面误伤权限错误（errors.py:123-152）

**ai_models**：L-11 工厂 `**kwargs` 吞参无告警（llm/vlm `__init__`）· L-12 `force_thinking` 探针对 ollama 空转（connection_testers/llm.py:113）· L-13 ASR 探针把 429/400 当成功（connection_testers/asr.py:137）· L-14 ollama 线 embedding 不清洗 + 空返回裸 IndexError（ollama_embedding.py:108-144）· L-15 `batch_size` 负数 → 静默 `[]`（embedding/openai_compatible.py:264）· L-16 restricted-retry 二次调用裸抛（openai_compatible.py:408）· L-17 探针空内容一律归因 thinking（connection_testers/llm.py:88）

**前端**：L-18 后端错误消息直出 toast（api/index.ts:191,359）· L-19 markdown `target=_blank` 无 rel 补丁（utils/markdown.ts:143）· L-20 401 强登出遗留角色缓存（api/index.ts:53 + stores/user.ts:182）· L-21 LoginView redirect 缺 `/` 前缀显式校验（LoginView.vue:100）

**knowledge_space**：L-22 异常注册函数在 `api/startup.py` 而非 `exception_handlers.py` + core 点对点硬编码（startup.py:72）· L-23 `document_routes.py:1130` 裸 Body `llm_model` 无 schema 约束 · L-24 2 个 mixed 行尾文件（models/document_task.py、document_task_batch.py）

**其他**：L-25 `crypto.py:158` v1 兼容 AES-CBC 无认证（制定退役计划）· L-26 `pickle.loads` arq job blob ×2（Redis 信任边界内；document_task_tracking.py:137、wiki_tasks.py:327）· L-27 `user.py:129 check_password` 死代码 + 同步哈希原语暴露 · L-28 转换器落盘名信任调用方（当前有上传白名单闸死路；doc_converter.py:94、ppt_converter.py:47、mineru/client.py:108）· L-29 dompurify 升级跟踪 + v-html 新增点位 CI 门禁（H-04 关联）· L-30 CI actions 未 SHA pin（.github/workflows/ci.yml 4 个 action）

**防御性代码真 bug**：L-31 `tasks/parse_stream_consumer.py:187` `except asyncio.CancelledError: pass` —— 吞掉取消异常破坏任务取消语义（Python 规范要求 re-raise）。**这条建议提级优先修**。

---

## 4. 🔵 简化机会（code-simplification 全量扫描，非 bug）

| ID | 模式 | 数据 | TOP 实例 |
|---|---|---|---|
| S-01 | 长函数 ≥50 行 | **387 / 3380 函数（11.5%）** | `media_processing.py:792 process_video_document`（714 行/7 层）、`document_tasks.py:169`（573）、`document_pipeline.py:185`（560）、`process_audio_document`（427）、`run_post_parse_tail`（369）、`_run_evaluation`（338） |
| S-02 | 深嵌套 ≥4 层 | **173 个函数** | `anthropic_llm.py:574`（11 层→事件分派表）、`openai_gateway_service.py:354`（9 层）、`excel.py:558`（8 层，vendored）、7 层 ×5 |
| S-03 | 巨型前端组件 | 5 个 >1600 行 | `WikiBrowserView.vue`（3169）、`KbEvaluationView.vue`（2687）、`DocumentDetailView.vue`（1879）、`WikiGraphPanel.vue`（1757）、`SearchView.vue`（1658）→ 抽 composables + 子组件 |
| S-04 | 重复逻辑 | 2 处 | 密码强度正则逐字重复（UserManageView.vue:619 = UserProfileView.vue:248）→ 提取共享常量 |
| S-05 | 吞错返默认 | **97 处** `except Exception → return 空默认` | 重灾区：knowledge_space/services（20）、deepdoc/parsers（15，vendored 单列）、shared/storage（14）、knowledge_ops（8）、media/audio（7）、evaluation（6） |
| S-06 | 宽捕获 | 546 处 `except Exception`（占 71%） | 分层治理：边界层允许、内层收窄 |
| S-07 | except-pass | 30 处（含 L-31 真 bug） | 逐处补证明注释或改 re-raise |

**可接受面（不修）**：布尔标志参数全库 5 处均为构造器/查询配置语义；前端无真·嵌套三元深链；minio_client（27 try）/redis_client（18 try）为边界层正确设计。

---

## 5. ✅ 已驳回 / 豁免清单（记录在案，不修）

**豁免（文档化）**：`document_task_repository.py:367` 紧急兜底 commit（注释自证绕过约定）+ `:354` where_clause 二值拼接；ks→ko 4 条接缝白名单边；跨 feature repository import 2 处白名单；`user/api/startup.py` 迁移 commit（迁移语义非 repository）；`_get_cors_origins` 缺省回退 `[]`（fail-secure）。

**误报驳回**：Apiiro 4 条（config_validator.py:121 命中的是建议文案字符串里的 `python -c`；`set` 参数名遮蔽 builtin ×2；scripts 混淆样 ×3 属 dev 脚本）；`redis.eval`（Lua 非 Python eval）；`auth/exceptions.py` HTTPException 命中（文档字符串历史记录）；探针空内容归因（降级 L-17）。

**可接受**：md5/sha1 ×13 全为缓存键/内容去重（认证目录零弱加密）；uuid.v1 ×8（deepdoc 内部标识符）；dynamic-urllib ×7（dev 脚本）；fail-open 候选 4 项全部驳回（app_gate 可见性控制 / blacklist family 增强 / rate_limit 内存降级仍限流 / startup_manager redis.enabled=false 直接启动失败）。

---

## 6. ✅ 合规正面确认（审计确认的强项）

1. **knowledge_space 规格合规**：9 条 AGENTS.md 条款 6 条完全合规、2 条门禁白名单豁免、**0 白名单外违规**（4 道架构门禁 AST 只读复现对账）
2. **网关鉴权无漏点**：`/v1`、`/mcp`、`/agent-api` 逐端点覆盖表 100% 鉴权（含 MCP ASGI 前置门禁 + tool 内二次校验）
3. **API key 体系**：`secrets.token_urlsafe(32)` 256-bit 熵 + SHA-256 唯一索引查找（无时序侧信道）+ 两链路 encrypt 后入库 + 启动迁移密文原样拷贝
4. **engines 无注入面**：subprocess 全列表 argv 无 shell=True、tempfile 全 API 化、其余 zip 消费者守卫齐全、PIL 解压炸弹护栏未动、yaml 全 safe_load、无 eval/exec/verify=False
5. **core fail-secure 纪律**：安全配置缺失一律启动失败（secret_key→PyJWTError 全 401；encryption_key→ValueError；ADMIN_PASSWORD 缺失/弱值启动失败）；密码 Argon2id；JWT 固定算法无 none 混淆
6. **异常响应不带堆栈**：`stack_trace` 仅进日志，响应体恒通用文案
7. **CORS fail-safe**：通配符自动禁 credentials + 域名名单才启用
8. **CI 无 secrets 面**：无 pull_request_target、缓存按 lock 隔离（改进项仅 L-30 SHA pin）

---

## 7. 未跑项与覆盖声明

未执行：CodeQL（重量级）、mutation-testing、覆盖率基线（pytest-cov 未安装）、supply-chain 深检（上游存活性/安装脚本/publisher 集中度）、`.vue` SFC semgrep 解析（已人工精读补齐）、Semgrep Pro 跨文件污点分析、重复代码深度检测（jscpd）、死代码检测（vulture）、泛型命名人工审查。

已知解析限制：deepdoc vendored 目录发现单独归类；`elttam` 1 条 Java 规则解析失败（Python 侧部分扫描）；Apiiro 2 条规则超时（部分扫描）；`.vue` 由人工精读补齐。

---

## 8. 修复路线图（建议顺序）

1. **立即**：B-01 补 import（阻塞提交）；L-31 CancelledError re-raise
2. **本周**：H-01 `npm audit fix` + H-02 pip 分批升级（含回归）；H-03/H-04 前端 token 处理（短时票据 + HttpOnly）；H-05 探针显式传参；H-06 补翻译
3. **短期**：M-01~M-04 撤销链三件套 + 改密收口；M-05 占位值进检测清单；M-06/M-07/M-08 解析面三守卫；M-09~M-10 SQL/xml 参数化替换；M-11~M-19 ai_models footgun 批量（0 值校验 + 默认统一 + 异常族补齐）；M-20~M-25 前端五项
4. **中期**：S-01/S-02 机械化区（Rule of 500：3 个 >500 行函数阶段提取）与 R-异常规范联动重构；S-03 巨型组件拆分；S-04 正则去重；S-05~S-07 按 R-异常①~⑤ 分层收敛（边界层白名单 + 存量 97 处逐个定性）
5. **防新增**：CI 接入本次 AST 扫描器（长函数/深嵌套/吞错返默认阈值门禁）+ ruff BLE001/S110 + semgrep 自定义规则 + actions SHA pin（L-30）

---

## 附：方法论与可复现性

- 技能仓库：`trailofbits/skills`（9k★）、`addyosmani/agent-skills`（125.7k★，code-simplification 已安装至 `~/.zcode/skills/`）
- 第三方 semgrep 规则：`trailofbits/semgrep-rules`、`elttam/semgrep-rules`、`apiiro/malicious-code-ruleset`（均已克隆至 /tmp，可复现）
- 扫描原始输出：`/tmp/tob-scan-output/`（backend-core/tob/elttam/apiiro、frontend-core/tob、docker、pip-audit.txt）
- 并行 agent 报告原文：6 份，会话 agent 输出目录

---

## 9. 独立复核结论（2026-12-20 · 8 路并行验证 agent · 全部条目重新取证）

> 方法：8 个**无先前上下文**的复核 agent 并行，清单条目一律视为待验证假设；要求从当前源码取证、能 case 测试的必须写最小复现脚本实跑（测试脚本在 `/tmp/verify-v1..v8/`）。判定四选一：✅ 真实 / ⚠️ 部分真实（含修正）/ ❌ 不存在 / ❓ 无法验证。

### 9.1 总判定

| 结论 | 条目 |
|---|---|
| ✅ 真实成立（多数含 case 复现） | **49 项**：B-01、H-02、H-05（范围收窄至探针路径）、H-06、M-01~M-04（M-04 case 实锤持久接管）、M-05（case 实锤）、M-06（case：40KB zip→85MB 内存无拦截；修正「同名条目」子向量）、M-07（case：2KB→37.5s 回溯）、M-08（case：526B PDF→49.7MB/页）、M-09（case：`{"timeout":null}` 可过 schema 直达构造链）、M-10（case：Semaphore(0) 永挂）、M-11（全量 grep 证实）、M-12（case：调用序列实录死路）、M-13（公式+kwargs 实证）、M-14（case：TypeError 复现）、M-17（+发现 `RerankError` 类不存在但 docstring 声称 Raises）、M-18（case：think/num_ctx 不同配置签名相同→串键实锤；`use_max_completion_tokens` 为同维度第二实例）、M-20、M-21、M-22（修正引用行后成立）、M-23、M-24（模式违规、当前不可注入定性准确）、M-26、L-01~L-03、L-05（case：AttributeError 启动崩溃复现）、L-06（+发现现行活例 `/users/me/permissions` 已命中豁免）、L-07、L-08（**case 实锤且加重**：厂商原文含内网 URL/trace_id 直达网关客户端响应体）、L-09、L-10（case：403+insufficient permissions 被误归欠费）、L-12、L-13（确认为有意 trade-off）、L-14、L-15（可达面收窄至旁路）、L-16（精化：裸抛仅限 tenacity 不可重试类型）、L-17、L-18~L-21、L-22~L-24、L-25（2026-12-20 补验，见 §9.5）、L-26~L-28、L-30 | |
| ⚠️ 部分真实（事实成立、表述或后果需修正） | **11 项**：H-03（**修正：进 URL 的是 30 分钟短效 access token，非长效**——泄露面属实但窗口短，建议降级 MEDIUM 重评）、H-04（设计弱点成立；「dompurify 未修复 advisory」子项需联网核对，本地实测 3.4.16 未复现）、M-15（类型分裂属实但当前无调用方按类型捕获）、M-19（**修正：仅 JSON content-type+非法 body 才挂起**；且分片上传路径已有 try/catch、普通 upload 漏修）、M-25（stdlib xml 事实成立，但 Python 3.12 expat 放大上限把后果钳到 ~2.5MB 滋扰级——定性改为「纵深防御一致性缺口」）、L-11（**加重：prompt_cache_key 在 anthropic/ollama 线今天就静默丢失**，非未来风险）、L-20（串号后果被 userId 前缀缓存键防住，仅内存滞留）、L-29（4 个 sink 中 WikiBrowserView:99 已手动转义，非未消毒面）、S-02（口径修正：173→实际约 140，「11 层」为 elif 叠加计数、实际 7 层）、S-06（547 属实但分布主张修正：最大头在 services 内层 185 处而非边界层）、S-07（30 处属实，但点名处判定见下） |
| ❌ 不存在（驳回） | **2 项**：S-05「97 处吞错返默认」——严格口径实测 31 处，抽样 6 处逐判**全部是有 docstring 依据的有意降级**（探针/可选增强/批处理跳过），改抛会改变行为；「L-31 CancelledError 真 bug」——`parse_stream_consumer.py:187` 是后台心跳任务 owner-cancel 的规范终止模式（except 后直接 return），且 Python 3.8+ CancelledError 继承 BaseException 本就绕过宽 except，无需修复 |
| ✅ 真实成立（2026-12-20 补验：直接源码取证 + 5 组 case 测试，见 §9.5） | **L-25**（crypto.py:158 v1 兼容 AES-CBC——分支攻击者可选择、padding 信号存在但不可远程观测、写路径已停 v1；LOW 定性维持，修复方向细化为「存量 v1 懒迁移重加密」） |

### 9.2 复核带来的关键修正与新发现

1. **复核 agent 抓到 1 个 P1 引入的回归（已修复）**：anthropic_llm 的 `@retry` 装饰器在插入辅助方法时被挤到 `_resolve_thinking_value`（纯计算，无可重试异常），`generate_text` 丢失网络重试——已移回 `generate_text`（AST 验证装饰器归位 + 44 测试全绿）。教训已吸收：插入方法时装饰器归属要显式核对。
2. **H-03 严重度重评**：30 分钟短效 token 进 URL——泄露面（历史/日志/Referer）属实但窗口短，HIGH→MEDIUM 更合理；修复方案不变（一次性播放票据）。
3. **H-01 生产可达面收窄**：`npm audit --omit=dev` 界定后生产可达仅 9 条（8 high + 1 moderate），**critical 为 0**——3 个 critical 全部 dev-only（vite/cross-spawn/shell-quote）；js-cookie 属 dev 链非 runtime。
4. **H-02 精化**：pyjwt 实为 22 条；starlette 全清需 **≥1.3.1** 且被 fastapi `starlette<0.51.0` 上界锁死——单独升级必冲突，需等 fastapi 放开 1.x 联动。
5. **L-08 加重**：case 证实内网 URL/trace_id 出现在**面向客户端的错误信封**而非仅日志。
6. **L-11 加重**：`prompt_cache_key` 在 anthropic/ollama 线今天就静默丢失（工厂无差别注入、构造器吞掉）。
7. **L-06 加重**：`/users/me/permissions` 是强制改密豁免匹配面过宽的**现行实例**（非未来风险）。
8. **M-17 附带**：`base_model.py:596` docstring 声称 `Raises: RerankError` 但该类不存在——文档契约失真。
9. **防御性代码结论修正**（回应用户「AI 爱写防御性代码」的判断）：宽捕获/吞错在大数字上成立（546/31），但**抽样证明 services 内层多数是有 docstring 依据的有意降级**——治理方式应为「逐点收窄异常类型 + 分层白名单」，而非批量删 try；真正的 bug 形态是「该 try 的没 try」（前端 M-19、漏 import B-01），而非「多 try 的」。唯一修正建议保留：`except` 分支若吞 `CancelledError` 需显式窄捕（现存 30 处 except-pass 中经核均安全）。

### 9.3 复核后的最终可信清单

- **立即**：B-01（case 复现 NameError）；L-31 移出清单；@retry 回归已修复
- **HIGH 保留 4 项**：H-01（修正生产面后仍 8 high runtime）、H-02（精化升级路径）、H-05（探针路径）、H-06（契约风险）；H-03 降级至 MEDIUM 顶部、H-04 保留设计弱点判定
- **MEDIUM 25 项成立**（M-15/M-19/M-25 三项按修正后口径执行）
- **LOW 29 项成立**（L-31 移除；L-11 加重为「现行功能丢失」；L-03 并入 H-03 修正案）
- **简化机会修正版**：S-01 成立（TOP2 已给出具体拆分边界）、S-03 成立（6 个 composable 边界）、S-04 成立、S-02 修正为 140 个（excel.py:558 优先）、S-06 改「services 层逐点收窄」、S-05/S-07 点名处撤销

### 9.4 复核覆盖声明

8 个 agent 全部只读项目文件（唯一写入 /tmp/verify-v1..v8/），零真实网络；共完成 **48 项问题 + 7 项简化判定的独立取证**，其中 21 项做了可复现 case 测试（脚本保留在 /tmp/verify-v1..v8/ 供复查）。~~唯一未覆盖：L-25~~ → **L-25 已于 2026-12-20 补验完成（见 §9.5），63/63 项全部具备独立复核结论**。

### 9.5 L-25 补验详情（crypto.py:158 v1 兼容 AES-CBC 无认证）

**取证方法**：通读 crypto.py 全文（217 行）+ 全部调用链（model_config_service:171/196/331、search_config_service:69/139/173、api_key_service:76）+ 5 组 case 测试（`.venv/bin/python` 实跑，输出如下）。

**case 测试输出**：
```
[1] encrypt 写路径格式: v2 (GCM)                          ← 写路径已停 v1（模块 docstring「仅解密兼容、不再写入」属实）
[2] 无前缀 payload → 强制走 v1 CBC 分支（可选择性证实）: ValueError: Invalid padding bytes.
[3] 手工 v1 CBC 密文解密: sk-legacy-key                    ← 该分支功能活着（存量可解）
[4] 篡改末字节 → ValueError: Invalid padding bytes.       ← padding 错误有独立异常信号（oracle 前提存在）
[5] v2 同等篡改 → InvalidTag                              ← 对照：现行 GCM 格式认证直接拒绝
```

**逐点判定**：
1. **分支可选择性：成立**——`decrypt_api_key` 以 `startswith("v2:")` 分流，无前缀即走 CBC。但 decrypt 的输入**只来自 DB 存储的 api_key 字段**（非请求输入），攻击者要选择该分支需先有 DB 写权限（已是更高级别妥协）→ **远程不可达**。
2. **padding-oracle 暴露面：信号存在、观测面关闭**——padding 失败抛独立 `ValueError: Invalid padding bytes`（case[4]），函数级 oracle 前提存在；但利用需 (a) 控制受害者行密文（DB 写）+ (b) 反复观测解密差异，而调用方 `model_config_service.py:171` 无分类捕获、明文只回给行所有者 → **oracle 不可远程观测**。
3. **存量收敛：已在收敛**——写路径恒 v2（case[1]）；`model_config_service.py:331`、`search_config_service.py:139,173` 每次保存配置都重加密为 v2，存量 v1 随用户重存单调减少。
4. **真实剩余风险（LOW 定性维持）**：存量 v1 数据 = 旧 SHA-256 派生密钥（弱于现行 HKDF）+ 无认证（篡改静默不检，完整性缺失而非可利用性）；属纵深防御缺口而非可利用漏洞。
5. **修复方向细化**（替代笼统「退役计划」）：**懒迁移**——`decrypt_api_key` 命中 v1 解密成功后，立即用 `encrypt_api_key` 以 v2 重写该行（自愈式收敛，无需迁移脚本、无批量停机）；在 `_CIPHER_VERSION` 注释标注 v1 移除时间表。

**最终判定：✅ 真实成立（LOW 维持）**——「无认证 CBC 兼容路径存在」事实完全成立；「可被攻击者利用」不成立（不可达）；修复从「制定计划」细化为「懒迁移重加密」这一具体可执行方案。**至此 63/63 项全部具备独立复核结论。**

# 审计修复测试方案 v2（全量覆盖版，2026-12-22）

> 被测对象：main 分支安全与质量审计两轮修复（56 条全量；合并提交 75141bc8 +
> 收尾 feeec262/3be4fe55）。方案文档：`docs/security-quality-audit-2026-12-solutions.md`。
> **本文目标：56 条逐条映射到测试层，任何一条至少有一层测试载体；并补齐 v1 缺失的
> 安全专项、性能/故障注入、供应链门禁、重构等价回归、静态检查五类。**

## 一、测试分层总览（L0–L7 共 8 层）

| 层 | 名称 | 形式 | 依赖 | 调度 |
|---|---|---|---|---|
| L0 | 静态与供应链门禁 | ruff / eslint / vue-tsc / gitattributes / audits / CI yaml 校验 | 无 | 每 PR（CI 已有 + 补缺） |
| L1 | 单元测试（后端 pytest + 前端 vitest） | `-m unit` / `vitest run` | 无（sqlite/stub/jsdom） | 每 PR |
| L2 | 集成测试 | pytest `integration` 标记（conftest 既有机制） | docker 四容器 | 每日夜间 + 手动 |
| L3 | 端到端（API 全链） | `backend/tests/e2e/` 沿 `test_permission_e2e.py` 先例 | 真实 :8100 + 四容器 | 发版前 + 手动 |
| L4 | 浏览器模拟用户 | Playwright 双上下文（gui-test 手册 + gui-web-testing SOP） | :8010 后端 + Vite :5173 | 发版前必跑 |
| L5 | 安全专项 | 越权矩阵 / 认证绕过 / 注入面 / 密钥占位 / 供应链 | 视用例 | 发版前必跑 |
| L6 | 性能与故障注入 | 预算断言 + ES/Redis/MinIO/上游停机注入 | compose + 可停容器 | 每周 + 大改后 |
| L7 | 重构等价回归 | S-01/S-02 快照与特征化套件 | 无 | 随 L1 |

**known-failures 基线**（全程对照，任何层"无新增失败"以此为锚）：
di_wiring、wiki_routes 私有 import、prompt_registry_consistency、deepdoc golden ×3
（缺视觉模型缓存）、forgot_password ×3（需活 Redis）——共 6 failed + 3 error，
全部 a0987455/98a4cbfa 基线实证。

---

## 二、56 条 × 测试层覆盖矩阵（核心交付物）

图例：●=本方案新增用例；○=既有测试（随修复落地），列入回归执行清单；◇=既有+本方案加断言。

### 〇 提交前（2）

| 条目 | 层 | 载体 |
|---|---|---|
| B-01 | L4 | ○路由单测 + **G-1** 模型管理页旅程 |
| N-06 | L4 | ○test_video_narrative_owner + **G-8** 叙事生成严格提示旅程 |

### 一 高危（6）

| 条目 | 层 | 载体 |
|---|---|---|
| N-01 | L4+L1 | ○markdown 单测（攻击+不吞 lead）+ **G-3** XSS 渲染旅程 |
| N-02 | L2+L4 | ○test_refresh_token_family + **I-1** + **G-4** |
| N-03 | L2 | ○auth_security_fixes + **I-1**（三通道：refresh/HTTP/WS） |
| M-06 | L3+L2 | ○bad_payload_defense + **E-3** + **I-8**（真实 ES 面守卫） |
| M-07 | L3 | ○fuzz/span 等价 + 管道墙单测 + **E-3**（洪泛 <1s） |
| N-08 | L6+L3 | ○multipart floor + **P-1**（`;` 分隔未认证性能回归）+ **E-7** |

### 二 中危（9）

| 条目 | 层 | 载体 |
|---|---|---|
| N-04 | L3+L1 | ○global_exception_handler + **E-4**（真实 app 触发 DB 错） |
| N-05 | L1 | ○test_anthropic_stream_final_message |
| N-07 | L2+L3 | ○es_index_delete_before_write + **I-4**（ES 停机注入）+ **E-2** |
| H-05 | L2+L1 | ○per-call credentials（SENTINEL/交错）+ **I-9**（双用户并发转写无串 key） |
| M-04 | L2+L4 | ○update_user_old_password + **I-7** + **G-4** |
| M-05 | L5 | ○placeholder_coverage + **S-5** 进程级拒启脚本（占位 .env 起 app 必败） |
| M-19 | L2 | ○rerank_endpoint_detection + **I-5**（stub rerank 空结果→降级） |
| M-02 | L4+L2 | ○ws 连接管理/复查测试 + **G-7**（close 4401 帧证据）+ **I-1** |
| M-08 | L2 | ○test_qwen_render_clamp + **I-10**（超大 MediaBox PDF 上传走 vlm 策略被钳制不 OOM） |

### 三 低危（24）

| 条目 | 层 | 载体 |
|---|---|---|
| N-09 | L5 | ○Host 注入伪造测试 + **S-2** 认证绕过专项（豁免路径穷举） |
| N-10 | L1 | ○REPROCESS 永久错误用例（fail-safe 落地） |
| N-11 | L4+L1 | ○internalPath 单测 + **G-10** redirect 守卫旅程 |
| N-12 | L1 | ○startup_ddl_probe_logging + caplog 断言（找回密码 warning 不带 email） |
| N-13 | L2 | ○三态归因测试 + **I-11**（真实 ES 故障→归因不判 index_sync_missing） |
| H-03 | L2+L4+L3 | ○playback_ticket 12 例 + **I-2** + **G-2** + **E-8** |
| H-06 | L1 | ○test_anthropic_generate_translation |
| L-04 | L1+L2 | ○loader 归一测试 + **I-12**（可选：外接 MySQL+TLS 冒烟，标注跨主机前提） |
| L-05 | L1 | ○test_config_validator |
| L-07 | L2+L4 | ○login_throttle 测试 + **I-6** + **G-5** |
| L-08 | L3+L1 | ○human_message 测试 + **E-5** |
| L-10 | L3+L1 | ○quota classification + **E-6** |
| L-13 | L1 | ○test_asr_connection_probe |
| L-14 | L1+L2 | ○embedding 数量校验测试 + **I-13**（解析入库向量数=chunk 数断言） |
| L-16 | L1 | ○thinking 重试收口测试 |
| M-11 | L6+L1 | ○credential_guards + **P-3**（timeout=1 指向挂起上游→≈1s 失败非无限） |
| M-12 | L1 | ○base_model_invariants（含 max_connections≥2） |
| M-13 | L1 | ○test_retry_uses_instance_max_retries |
| M-14 | L1 | ○探针三档序列测试 |
| M-15 | L1 | ●**U-1** 合并缝合矩阵 + ○clamp 测试 |
| M-20 | L1+L2 | ○cache_signature_quirks + **I-14**（改 quirks 后改写缓存不串键，600s TTL 内对照） |
| M-21 | L4 | ○FakeXhr 单测 + **G-12**（网络 stub 非 JSON 响应→按钮不挂死、有文案） |
| M-24 | L1 | ○documentCompareCleanup（含 disposed 竞态） |
| M-25 | L4+L1 | ○evaluation-export 测试 + **G-9**（token 过期→导出自动刷新成功） |
| N-11 | L4+L1 | ○internalPath + **G-10** |
| N-12 | L1 | ○三处日志断言（caplog：对外静默+对内 warning；CancelledError 上抛） |

### 四 规范卫生（15）

| 条目 | 层 | 载体 |
|---|---|---|
| H-01 | L0 | ○lockfile 已升 + **S-7** `npm audit --omit=dev` 断言 0 漏洞 |
| H-02 | L0+L6 | ○分批升级 + **S-7** pip-audit 残余对照清单（43 条：filelock×safety 钉、soupsieve×bs4 钉） |
| X5 | L3+L6 | ○批次 A 回归 + **E-7**（starlette 1.x 全冒烟） |
| L-22 | L1 | ○exception_handlers 位置门禁 |
| L-24 | L0 | ○`.gitattributes` + **S-8** `git ls-files --eol` 无 i/mixed 断言 |
| L-27 | L1 | ○seam 门禁（删除后清单对齐） |
| L-29 | L0 | ○eslint no-v-html 负用例 + CI npm audit 步骤 |
| L-30 | L0 | ●**S-9** ci.yml 审计断言（SHA 钉扎 + permissions 块 + yaml 可解析） |
| X4 | L1 | ○no_tenacity_retry |
| M-10 | L3 | ○实体炸弹降级单测 + **E-3** 扩展（xlsx 实体放大器上传解析降级） |
| S-01 | L7 | ○去重+拆阶段两提交的全部既有测试 + **L7 执行清单** |
| S-02 | L7 | ○12 个快照测试（等价证明） |
| S-03 | L4+L0 | ○22 个 mount-smoke + **S-8** .vue 规模检查（>1600 行=0） |
| S-04 | L4+L1 | ○passwordPolicy 测试 + **G-11** 四入口强度提示一致性 |
| 死代码 | L1 | ○seam 门禁 |

> 矩阵校验：2+6+9+24+15=56 条全部有载体；其中 41 条已随修复落地既有测试（○），
> 15 个 ●/新增用例点分布在 L2/L3/L4/L5/L6/L7 与 L1 补缺节。

---

## 三、L1 单元测试补缺（7 项，全部新增）

| ID | 对象 | 用例与断言 |
|---|---|---|
| U-1 | anthropic `_resolve_thinking_value`（合并缝合体） | `"high"`+2048→budget 1536（档位映射生效）；`"low"`+512→None（钳制覆盖档位路径）；`True`+1025→1024；`"medium"`+1024→None（边界）；未知档位降级 debug |
| U-2 | anthropic generate_text 合并体 | thinking/stop/seed 进 kwargs；tool_choice 经 `_convert_tool_choice`；SDK 异常→翻译（H-06 在合并体生效）；源码 grep 无 tenacity（X4 不回潮） |
| U-3 | `_transcribe_video_audio_segments`（合并体） | 未启用→[]；启用未配 ASR→`PermanentProcessingError`（含「未配置 ASR 模型」）；启用已配→透传 `_transcribe_video_audio` |
| U-4 | `_merge_and_finalize_video` steps 段 | 启用未配 LLM→抛错；装配失败→上抛不跳过；源码 grep 无 `vlm_fallback` |
| U-5 | rerank/embedding 工厂 `_bounded_knob` | 默认 30/60 两线：None/0/越界/bool→回落默认；合法值直通 |
| U-6 | `_convert_tool_choice` | auto/none/required/函数字典/None → 五映射断言 |
| U-7 | conftest `_strong_security_keys` | 无 `.env` 裸环境 `create_app()` 不因密钥阻断（夹具生效，防 CI 漂移） |

前端 vitest 已覆盖：markdown 攻击/不吞 lead、internalPath 六例、FakeXhr、dispose 竞态、
export 三例、passwordPolicy 十例、playback 票据 api+组件七例、五组件 mount-smoke 22 例
——列入 L1 回归执行清单，不重复建设。

---

## 四、L2 集成测试（I-1～I-14，docker 四容器）

环境：四容器（`docker start novamind-mysql novamind-redis novamind-elasticsearch novamind-minio`）
+ 根 `.env` + `default.yaml`（缺一拒启）。标记：`integration`（conftest 既有机制，默认跳过）。

| ID | 链路 | 正/反用例 |
|---|---|---|
| I-1 会话吊销全链 | 注册 guitest→登录→refresh 轮换→改密→停用 | 改密后旧密码/旧 access/旧 refresh 全 401、新登录可用；停用管理员 refresh 401+WS 4403；ACTIVE 管理员正常使用不误伤 |
| I-2 播放票据 | 上传小 mp4→解析→签发→stream | 票据 200；stream 带 ticket 206；TTL 内 seek 二次 Range 复用；绑定不一致 401；伪造 401；无票据回落 `?token=` 通 |
| I-3 解析严格语义 | ①启用旁白不配 ASR；②空间不绑 embedding | 两例均 `PermanentProcessingError` 文案终判（「未配置 ASR 模型」「未绑定 Embedding 模型」），不重试白烧 |
| I-4 ES 停机注入 | 正常入库→stop es→重解析→start es | 停机重解析以「索引前清理失败」中止、旧 chunk 仍可检索（不半写）；恢复后重解析成功无重复 chunk |
| I-5 rerank 降级 | 检索命中→rerank 指向返回 `{"results":[]}` 的 stub | 保留原始结果 + warning；恢复后返回重排序 |
| I-6 限流与节流 | IP 6 次；账户错 5 次；停 Redis | IP 第 6 次 429+retry_after；换 IP 第 6 次仍拒（账户维度）且正确密码拒；清键恢复；Redis 停机 fail-open |
| I-7 改密凭证确认 | PUT self 提交 password | 无/错 old_password→401；正确→200 且旧 refresh 失效（与 I-1 联动） |
| I-8 文档守卫真实面 | 三格式炸弹经真实上传入口（伪装扩展名） | 4xx 拒收文案含「解压炸弹」，RSS 无尖峰 |
| I-9 DashScope 并发隔离 | 两用户 concurrently 提交转写（stub 网络层） | 各带各的 api_key/base_address，无串 key；`dashscope.api_key` 全程不被写 |
| I-10 超大 PDF 钳制 | 上传 8000pt MediaBox PDF 走 vlm 策略 | 解析不 OOM：渲染 dpi 被钳（产物像素≤预算），任务成功或明确文案 |
| I-11 ES 故障归因 | 停 ES→评测归因跑批 | 不判 `index_sync_missing`（三态 None 生效），evidence 含「直查不可用」 |
| I-12 DB TLS 冒烟（可选） | 外接 MySQL+TLS | 连接建立且流量加密（标注跨主机前提，本地跳过） |
| I-13 向量数量一致性 | ollama/openai 线解析入库 | 库中向量数==chunk 数（校验生效，无静默缺向量） |
| I-14 改写缓存隔离 | 同模型改 quirks.think→立即查询 | 不命中旧 quirks 缓存（600s TTL 内对照） |

---

## 五、L3 端到端 API（E-0～E-9，真实 :8100）

| ID | 流程 | 断言 |
|---|---|---|
| E-0 权限矩阵回归 | **既有 `test_permission_e2e.py` 34 例全量回归** | 全绿（水平/垂直越权、访客门控不回归——审计修复的回归网） |
| E-1 认证会话矩阵 | 注册→登录→业务→登出→改密→强制下线 | 全 token 生命周期；登出/强制下线后 refresh 不可用 |
| E-2 解析→检索→删除 | 上传 md→解析完成→检索命中→删除→停 ES 再删 | 检索含上传内容；删除后 ES 无残留；停机删除有告警不假成功 |
| E-3 恶意载荷 | zip 炸弹×3 格式伪装、实体放大器 xlsx、管道洪泛 md | 三入口 4xx「解压炸弹」类文案、服务 <5s 不挂死；洪泛 <1s；实体不展开 |
| E-4 异常脱敏 | 临时制造 OperationalError（锁表/删表） | 响应 `INTERNAL_ERROR`/「服务器内部错误」、无 SQL/参数；日志含完整异常 |
| E-5 网关错误出口 | /v1 指向无效上游 key | message 中文、无 endpoint/trace_id/key 片段 |
| E-6 额度分类 | 上游 mock 403 "insufficient permissions" | code 非 insufficient_quota；解析任务走重试不首败终判 |
| E-7 依赖升级冒烟 | SSE、/mcp 握手、multipart、urlencoded 登录、openapi | fastapi 0.168/starlette 1.11 全行为保持；schema 与基线一致 |
| E-8 票据过期 | 签发→TTL 过（调短配置）→访问 | 401 且可重新签发恢复 |
| E-9 `;` 分隔性能回归 | 无凭据 POST 1MB `;` 密度 urlencoded 打登录 | 401 且耗时 <1s（升级+floor 后线性）；`&` 对照正常 |

---

## 六、L4 浏览器模拟用户（G-1～G-12，双上下文 Playwright）

环境按 novamind-gui-test 手册 §一/§五（:8010+Vite :5173、gui-libs 注入、四容器先起）；
证据三类落盘 `gui-test-screenshots/audit-gui/shots/`；账号 `guitest-audit-*`，结束停用；
console 门禁每 context 各挂、合计计数、越权复现噪音归因。

| ID | 旅程 | 断言 |
|---|---|---|
| G-1 模型管理页（B-01） | 登录→模型管理 | 厂商目录**非空渲染**且配置列表并存加载；厂商下拉含目录项；console 零错误 |
| G-2 视频播放票据（H-03） | 视频详情→播放→seek→静置过 TTL | 网络断言：stream 带 `?ticket=` **不含 `token=`**；seek 二次 Range 复用同票据；过期后重签恢复 |
| G-3 XSS 回归（N-01） | 预置含 `$\notacommand <img onerror>$` 的 Wiki→浏览 | DOM 无存活 onerror（`<img src="x">` 形态）；console 无脚本执行错误；对照正常公式仍出 KaTeX |
| G-4 改密踢出（M-04/N-02） | 用户 A 双 context：A1 在线，A2 走**自助改密**（要求输当前密码） | A2 缺/错当前密码被 401 拦；改密成功后 A1 下一请求 401→自动跳登录（吊销 UI 面）；A1 重登恢复 |
| G-5 登录节流（L-07） | 同账户错 5 次→第 6 次正确密码→清键 | 第 6 次拒且提示节流；清 `login_fail:*` 后立即成功；登录页 console 干净（429 用 retry_after 助手） |
| G-6 上传解析冒烟+防护 | 上传 txt/md→完成→chunk→检索；上传伪装 docx 炸弹 | 正常流到「已完成」且检索命中；炸弹收到明确拒收文案、页面不挂死、任务终态 FAILED 有因 |
| G-7 通知 WS 吊销（M-02） | A 前端在线→admin 改 A 密码→观察 A | WS 收 close 4401、前端不自动重连（网络帧证据）；A 重登通知恢复 |
| G-8 叙事生成严格提示（N-06） | 未配叙事模型→点生成；配置后→生成→轮询 | 未配：提示「请先配置叙事合成模型」且**无入队请求发出**（网络断言）；配置后：入队 200+轮询到终态 |
| G-9 评测报告导出（M-25） | token 过期后点导出 | 401 自动刷新重放成功下载（文件落盘）；断言无「点击无反应」 |
| G-10 redirect 守卫（N-11） | 访问 `/login?redirect=//evil.example`→登录 | 登录后落在站内 `/home/spaces`，**不外跳**（URL 断言） |
| G-11 密码强度一致性（S-04） | 注册/改密/管理员重置三入口输入弱密码 | 三处提示文案一致（共享 passwordPolicy）；强密码全部通过 |
| G-12 上传错误兜底（M-21） | 网络 stub 上传响应=非 JSON body+JSON 头 | 弹窗按钮不复位转圈：出现默认错误文案（Promise settle） |

多浏览器：chromium 必测；firefox 一轮 G-1/G-3/G-4 冒烟（可选）。移动视口本轮不做（记录为后续）。

---

## 七、L5 安全专项（S-1～S-7）

| ID | 专项 | 内容 |
|---|---|---|
| S-1 越权矩阵 | 沿 E-0 既有 34 例 | 全量回归 + 新增端点（playback-ticket/narrative/model-providers）补入矩阵：未授权/跨空间/跨用户三态 |
| S-2 认证绕过 | 豁免路径穷举 | 强制改密门禁：伪造 Host（`Host: x/users/me`）→仍 403；真实豁免端点 200；`_PASSWORD_CHANGE_EXEMPT_PATHS` 每条正反 |
| S-3 注入面盘点 | v-html 四处、公式、内嵌 XML | 每处 v-html 输入源注入 `<img onerror>`/`javascript:` 链接 → 消毒/转义生效；xlsx 实体不展开 |
| S-4 会话固定/重放 | refresh 重放、family 连坐 | 已用 refresh 再用→401 且 family 连坐（既有语义回归） |
| S-5 密钥占位拒启 | 脚本化：占位 `.env` 起 app | 进程退出非 0、报错含「仓库公开占位值」；空 SECRET_KEY 同拒（M-05 进程级验证，不入 pytest） |
| S-6 敏感信息泄露面 | 响应体/日志扫描 | E-4/E-5 之外：全量 e2e 响应体 grep `SELECT `/`trace_id`/`http://internal`（零命中） |
| S-7 供应链审计 | npm audit `--omit=dev` = 0 漏洞（断言）；pip-audit 残余对照 43 条清单（filelock×safety 钉、soupsieve×bs4 钉——无新增即过） |

---

## 八、L6 性能与故障注入（P-1～P-4）

| ID | 场景 | 断言 |
|---|---|---|
| P-1 未认证解析性能 | 1MB `;` 密度 urlencoded × 20 并发（无凭据） | 全部快速 401（单请求 <1s）；服务健康检查全程 200（不被冻结） |
| P-2 并发票据签发 | 50 并发 playback-ticket | 全部 200 且票据互异；Redis 键数=50；无串绑定 |
| P-3 上游超时传导 | 模型 extra_config `timeout: 1` + 挂起上游 stub | 请求 ≈1s 失败（非无限挂起）；并发槽释放（后续请求可用） |
| P-4 停机注入矩阵 | 分别停 es / redis / minio | ES：解析中止不半写（I-4）；Redis：登录 fail-open、WS 握手拒绝、缓存降级；MinIO：上传明确失败文案、下载明确失败，无静默 |

---

## 九、L7 重构等价回归（S-01/S-02 专项执行清单）

- media/document_tasks/pipeline 三函数：S-01 拆分后全部既有测试（50/60/105 扩展集）+ 基线对照（4 预存失败不增减）。
- anthropic/gateway/excel：S-02 的 12 个快照测试逐字节断言。
- 全量 golden：deepdoc golden 因缺视觉模型缓存的 3 个环境失败豁免，其余 golden 对照基线。
- 执行入口：`uv run pytest tests/features/knowledge_space tests/shared/ai_models tests/engines/document/deepdoc -q`（对照 known-failures）。

---

## 十、环境与数据管理

1. **前置自检脚本**（每层入口调用）：四容器在位 → `docker ps`；`.env`/`default.yaml` 在位且密钥非占位 → 拒启即 fail-fast；:8010/:8100 端口占用检查。
2. **测试数据**：账号 `guitest-audit-*`（注册域禁 .test/.example）；种子 = 1 空间 + 1 KB + 1 md + 1 小 mp4 + 3 个恶意样本（zip 炸弹×3 伪装、实体 xlsx、洪泛 md——样本脚本化生成，不入库）。
3. **清理纪律**：结束停用账号（PATCH status=0）；清 Redis `login_fail:*`；MinIO 删测试对象；ES 索引删除；截图证据保留在 `gui-test-screenshots/audit-gui/`（已 gitignore）。

## 十一、CI 调度与准入准出

| 层 | 调度 | 准出 |
|---|---|---|
| L0+L1+L7 | 每 PR（并入现有 CI） | 全绿；known-failures 零新增 |
| L2 | 每日夜 + 大改后手动 | I-1/I-2/I-3 必绿；其余无新增失败 |
| L3+L5 | 发版前必跑 | E-0~E-3 全绿；E-4~E-8 至少一轮 |
| L4+L6 | 发版前必跑 | G 断言点全过 + console 门禁零非归因错误；P 断言达标 |

**覆盖率度量**（新增）：`pytest-cov`（目标：`src/core/auth`、`src/shared/ai_models`、
`src/features/knowledge_space/services` 三个修复热点 ≥85% 行覆盖）；vitest `--coverage`
（`utils/`、`api/` ≥80%）。数字进 CI 产物，不设全局硬门槛（避免为凑数写空转测试）。

## 十二、风险与对策

- 视频完整解析依赖云端 VLM/ASR 凭证：E2E/GUI 只走票据签发+拒签与严格提示路径，完整解析为凭证可用扩展项（I-2/E-8/G-2 不受影响）。
- 限流叠加：G-5/I-6 独立账户 + 测后清键。
- M-05 拒启：所有测试环境前置自检兜住（§十.1）。
- starlette 1.x 路由包装：新用例一律 `original_router.routes` 取 endpoint（本轮已示范）。
- GUI 截图目录已 gitignore：证据仍落盘但不再入库（历史 384 文件已移出，恢复命令 `git checkout 75141bc8 -- gui-test-screenshots`）。

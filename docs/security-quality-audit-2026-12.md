# NovaMind 安全与代码质量审计：已确认问题清单（2026-12-21 核验版）

> 本文件取代 2026-12-19 的原始审计报告，**只收录经核验确认存在的问题**。
> 原始全文未经确认、多条已被证伪或修正，已存档为 `security-quality-audit-2026-12.original.md`，仅供追溯，请勿据其修复。
>
> 共 56 条：核验中新发现 13 条（`N-01`…`N-13`），原审计条目 43 条（沿用原编号；其中 15 条的严重度、范围或数字相对原审计做了修正，条目内写明）。
> "状态"栏用于登记修复进度，当前全部未修复。

## 收录口径与核验方法

**什么算"确认存在"**——满足其一：

- **已复现**：经真实入口（真实路由、真实解析器、真实 SDK，只替换网络、数据库等外部依赖）实跑，观察到所述行为；
- **源码确证**：不依赖运行、读源码即可判定，且能说出具体后果。

表述与原审计不同但核心成立的，按修正后的说法收录。仅仅"写法不理想"而说不出后果的、默认配置下不可达的、注释写明是有意取舍且后果与其目的不悖的，一律不收录。

**怎么核验的**：22 个互不知情的独立 agent，分 9 个主题组，每组两个对立角度——一个负责实跑复现，一个专门找反证、补偿性防护和更优设计。agent 被禁止读取原审计与上一轮复核结论，并对其对话记录做了机械核查，确认未被污染。两个角度结论冲突时由主控重跑裁定。主控亲自重跑了 25 条的复现用例，并逐行核对了本清单引用的全部源码行。"证据"栏的标注：

- 【复现·主控】：主控亲自重跑得到；
- 【复现】：核验 agent 实跑得到，主控核对了引用的源码行；
- 【源码】：读码确证；
- 【主控核对】/【主控实测】：主控亲自用工具核对或实测得到（表格行使用）。

**没有验证到的范围**：未对真实厂商端点和真实存量数据库数据做验证；涉及 nginx 的结论来自配置审读和容器内实测，未在真实部署环境验证。各条自带的未验证前提就地标注。

**路径约定**：后端路径省略 `backend/src/`；`deepdoc/…` 指 `engines/document/integrations/deepdoc/…`；前端路径省略 `frontend/src/`。

---

## 〇、提交前必须处理（2 条）

两条都由**当前未提交的改动**引入。

### B-01 `GET /api/v1/user/model-providers` 必然 500（用了未导入的类）

- **位置**：`features/user/api/model_config_routes.py:48`
- **原因**：函数体使用了 `ModelProviderInfo`，但同文件 `:15-26` 的 import 块没有导入它（类定义在 `features/user/schemas/model_config_schema.py:278`）。
- **证据**：【复现】向真实应用发请求，该路由返回 500 `INTERNAL_ERROR`，同文件相邻路由返回 200；ruff 报 `F821 Undefined name ModelProviderInfo`。
- **影响**：任何已登录用户访问必 500。前端 `views/user/ModelConfigView.vue:155` 用 `Promise.all([getModelProviders(), getModelConfigs()])` 加载且没有 catch，一处 reject 让厂商列表与配置列表一起空白。该路由没有测试覆盖。
- **修复方向**：补 import；补一条调用该路由的回归测试。
- **状态**：未修复

### N-06 "生成章节文档"每次都入队一个必然失败的任务

- **位置**：`features/knowledge_space/tasks/video_narrative_task.py:45`；`features/knowledge_space/api/document_routes.py:1130`；`views/space/DocumentDetailView.vue:1024`
- **原因**：未提交改动把任务函数从"留空则取上传者默认 LLM"改成了严格模式（`if not llm_model: raise RuntimeError`），但契约没有同步：任务 docstring（`:20`）与路由参数描述仍写"留空=上传者默认 LLM"，唯一的前端调用点不传模型（`api/knowledge/document.ts:103` 发出 `llm_model: null`）。
- **证据**：【复现·主控】`git diff` 显示本次改动；实发请求 `llm_model=null` 返回 200"已入队"，任务函数随即抛 `RuntimeError: 视频叙事合成需配置 LLM 模型`。前端按钮未在浏览器中实测。
- **影响**：文档详情页的叙事文档生成每次都失败，用户只看到"合成失败"；接口却返回 200，参数描述会误导调用方。
- **修复方向**（需要产品决定）：恢复"留空取默认 LLM"；或保持严格模式，让前端传模型并同步修正 docstring 与参数描述。
- **状态**：未修复

---

## 一、高危（6 条）

### N-01 存储型 XSS：公式渲染失败时，原文在消毒之后回填页面

- **位置**：`utils/markdown.ts:93-96`（渲染失败时把原始 LaTeX 存入 `mathStore`）、`:143`（DOMPurify 消毒）、`:155`（消毒后回填占位符）
- **原因**：渲染流程是"提取公式 → marked → DOMPurify → 回填占位符"。公式让 KaTeX 抛错时，代码把未转义的原始 LaTeX 存起来等待回填，而回填发生在消毒之后，公式里的 HTML 不经过任何处理。注释写的是"渲染失败保留原文交 marked 正常处理"，与实现不符。
- **证据**：【复现·主控】

  ```
  输入  $\notacommand <img src=x onerror="alert(1)">$
  输出  <p>$\notacommand <img src=x onerror="alert(1)">$</p>     onerror 存活
  对照  <img src=x onerror=…>（不包在公式里）→ <img src="x">        正常消毒
  ```

  核验 agent 另在 jsdom 与无头 Chromium 中确认事件处理器实际执行。
- **影响**：内容里只要有一个让 KaTeX 抛错的公式（例如未定义的命令），公式内的 HTML 就原样进入页面。全站 4 个 `v-html` 中 3 个受影响：`components/common/MarkdownRenderer.vue:2`、`views/space/WikiBrowserView.vue:230`、`components/knowledge/WikiGraphPanel.vue:138`。输入来源包括 Wiki 正文（空间成员可写）、文档解析文本、LLM 回答；全仓没有 CSP。受害者（包括管理员）打开页面即执行脚本，可读取 localStorage 里的 access 与 refresh token（`api/index.ts:58-66`），导致账户接管。原审计 H-04 把问题归为"token 存 localStorage"，那只是放大器，真正的缺陷是这里的回填顺序。
- **修复方向**：渲染失败时不要生成占位符，把 `$…$` 原文交回 marked 与 DOMPurify 处理（或先做 HTML 转义再回填）；补回归用例（失败的公式内嵌 `<img onerror>`）。升级 dompurify 无效，绕过不依赖它的缺陷。
- **状态**：未修复

### N-02 改密不吊销 refresh token

- **位置**：`features/user/services/user_service.py:522,555,603,630,691,750,788`（自助改密、管理员重置、忘记密码三条路径都只调用 `blacklist_all_user_tokens`）；`features/user/services/auth_service.py:264-366`（`refresh_access_token` 不检查用户级黑名单）
- **原因**：用户级黑名单是时间戳机制，只拦截签发早于拉黑时刻的 access token。refresh token 的 jti 只在"强制下线"端点（`features/user/api/user_routes.py:477` 的 `logout_all_sessions`）才会被撤销；刷新路径只检查 jti 吊销与 family 轮换。只带 access token 登出时同理（原审计 M-01）。
- **证据**：【复现·主控】

  ```
  alice 自助改密成功；旧密码登录 401；旧 access 401
  攻击者用改密前窃取的 refresh 调 /refresh → 200，换到新 access → 以 alice 身份访问 200
  管理员重置、忘记密码两条路径结果相同
  ```

- **影响**："改密踢出入侵者"对 refresh token 无效。被盗的 refresh 每次轮换都重置 7 天有效期，可以无限续期，直到管理员对其执行强制下线。官方前端登出会携带 refresh token，不受 M-01 那条路径影响。
- **修复方向**：三条改密路径一并撤销该用户已登记的 refresh jti（复用 `logout_all_sessions`），或让刷新路径检查用户级黑名单。
- **状态**：未修复

### N-03 被停用的管理员可经 refresh 恢复管理权限

- **位置**：`features/user/services/auth_service.py:341`；`core/auth/dependencies.py:106`
- **原因**：两处状态检查都是"非活跃**且**非管理员才拒绝"，管理员角色豁免了活跃状态检查。停用操作只拉黑既有的 access token；refresh 换到的新 access 签发时间晚于黑名单时刻，又因角色豁免而通过状态检查。
- **证据**：【复现·主控】

  ```
  超管停用 adminuser 后：旧 access → 401
                         refresh → 200；新 access（role=admin）→ GET /api/v1/user/users → 200
  对照：普通用户停用后 refresh → 401；对 adminuser 执行强制下线后 refresh → 401
  ```

- **影响**："停用账号"对管理员角色不生效，对方只要持有未过期的 refresh，就能无限期恢复完整管理权限。`core/auth/dependencies.py:99-102` 的注释写明"非活跃仅系统管理员放行"是有意规则，但它适用于所有 admin 角色账号；是否收紧需要产品决定。
- **修复方向**：状态检查不再按角色豁免（如需保护超管，另加显式判断）；或停用时连带撤销该用户的全部会话。
- **状态**：未修复

### M-06 zip 解压炸弹守卫有缺口（不止 ofd）

- **位置**：`deepdoc/parsers/ofd.py:43`（无守卫）、`shared/document/readers/docx_reader.py:50`（python-docx 直接打开，无守卫）、`deepdoc/parsers/excel.py:593`（批注预读发生在 `:103` 的守卫之前）
- **原因**：`guard_office_zip`（`deepdoc/compat/compat.py:229`）只在 deepdoc 的 docx/ppt/epub 解析器与嵌套归档入口调用（`nested_archive.py:98`、`ppt.py:308`、`epub.py:70`、`excel.py:103`、`docx.py:383`），上面三个 zip 消费点都没有调用；上传入口只校验 PK 魔数。另外 `ofd.py:59` 的 `except Exception` 会吞掉 `MemoryError`，内存吃紧时静默产出空文档。
- **证据**：【复现·主控，真实解析入口】

  ```
  259KB zip 炸弹（内含 256MB XML）
    deepdoc docx 路径（有守卫）        → 拒收"疑似解压炸弹"，峰值 RSS 31MB
    默认 docx 策略的 DocxReader（无守卫）→ 解析成功，峰值 RSS 832MB
    xlsx parse_blocks                   → 守卫生效前峰值 RSS 已达 840MB
  ofd：713KB 样本 → RSS 超过 1.5GB，被看门狗终止
  ```

- **影响**：空间编辑者上传不到 1MB 的 ofd/xlsx/docx 就能让解析进程 OOM。默认 `task_queue.backend=arq` 下 worker 与 API 同进程，会连带 API。docx 的默认策略（`features/knowledge_space/schemas/knowledge_base_schema.py:164,239`，默认 `default`）走的正是无守卫的 `DocxReader`。原审计只点了 ofd 并定为 MEDIUM，范围与严重度都需要上调。
- **修复方向**：三处补 `guard_office_zip`（xlsx 要提到 `:593` 之前）；`ofd.py:59` 的异常捕获收窄，不吞 `MemoryError`；修正 `features/knowledge_space/services/document_file_types.py:53` 的注释（写的是"zip 结构守卫覆盖"）。按仓库规则补正反两用例。
- **状态**：未修复

### M-07 `.md` 表格正则立方级回溯，冻结整个进程

- **位置**：`deepdoc/parsers/upstream/markdown_parser.py:57,59`（另有 `:69`、`:101` 两个分组更少的同构模式）
- **原因**：`\|.*?\|.*?\|.*?\n` 这类模式在输入不匹配时，回溯量随长度立方增长。`re` 在 C 层回溯不释放 GIL，外层 `asyncio.to_thread`（`deepdoc/core/runtime_parser.py:196`）的隔离因此失效。
- **证据**：【复现·主控，真实解析入口】

  ```
  管道符 × N 且末行无换行：N=100 → 1.1ms；200 → 7.6ms；400 → 57ms；800 → 467ms（每翻倍约 ×8）
  377 字节的 zip 容器（内含 1600 个管道符的 evil.md）→ 解析耗时 7.5 秒
  回溯期间事件循环心跳最大间隔 3.55 秒（正常 0.10 秒）
  对照：正常文本与正常表格均为微秒级
  ```

- **影响**：几百字节的文件就能让整个进程冻结数秒；按立方外推，几十 KB 可达数小时，期间 API、健康检查、任务超时全部失效。默认配置即可触达：容器族（zip/eml/msg）的解析策略恒为 deepdoc（`features/knowledge_space/schemas/knowledge_base_schema.py:862-866`），成员里的 `.md` 会被送进该解析器。线程无法被取消，重复上传会占满默认线程池。原审计写的 `.html` 不经过这段代码，`:224-236` 在现有调用图中不可达。
- **修复方向**：把这几条正则改成逐行判定（同文件 `:201-221` 已有线性版 `_markdown_table_ranges`），或使用占有量词；vendored 文件做最小本地补丁。
- **状态**：未修复

### N-08 未认证请求即可触发超线性的表单解析

- **位置**：依赖 starlette 0.50.0（`request.form()` 对 urlencoded 体的 `max_fields` 不生效）与 python-multipart 0.0.21（`;` 分隔符的回落扫描）；触发点是所有带表单或文件参数的路由
- **原因**：FastAPI 在解析认证依赖之前先读取请求体表单；urlencoded 体不受字段数上限约束，`;` 分隔的内容会触发超线性解析。
- **证据**：【复现·主控，真实上传路由，不带任何凭据】

  ```
  ';' 分隔的请求体：0.5MB → 1.6s；1MB → 3.9s；2MB → 12.1s     全部返回 401（说明解析先于鉴权）
  '&' 对照（同字段数，3.1MB）→ 3.6s（线性）
  ```

- **影响**：未认证请求就能让单个请求占用约 12 秒 CPU。默认限流 100 次/分钟/IP 挡不住；nginx 对 `/api/` 没有 `limit_req`，`client_max_body_size` 为 2100m。默认部署可达。未实测项：对真实多 worker 部署的饱和程度（TestClient 下测得的是解析耗时）。
- **修复方向**：python-multipart 升到 ≥ 0.0.31，fastapi 与 starlette 联动升级（见 X5）；nginx 对 `/api/` 加 `limit_req`。
- **状态**：未修复

---

## 二、中危（9 条）

### N-04 数据库异常的 SQL 与绑定参数直出响应体

- **位置**：`core/middleware/base_exception_handler.py:289-290`
- **原因**：全局兜底处理器用 `getattr(exc, "code", None)` 判定"业务异常"，而 SQLAlchemy 的 DBAPI 异常带有类属性 `code`（`OperationalError` 是 `'e3q8'`、`IntegrityError` 是 `'gkpj'`、`ProgrammingError` 是 `'f405'`），被误判为业务异常，`str(exc)` 原样写进响应。
- **证据**：【复现·主控，真实应用】未捕获的 `OperationalError` → HTTP 500，`error.code='e3q8'`，`error.message` 含完整 SQL、绑定参数与数据库内部错误文本；对照 `RuntimeError` → `"服务器内部错误"`。
- **影响**：任何触发数据库错误的请求都会向调用方泄露 SQL 结构、绑定参数（可能含用户数据）与内网数据库信息；前端拦截器还会把 500 弹成 toast（原审计 L-18）。与同文件 `:331` 的注释"响应体永远不含内部错误详情"矛盾。同类问题见 L-08（模型调用的上游原文直出）。
- **修复方向**：`:289` 改为 `isinstance(exc, BaseAPIError)` 判定，其余一律走脱敏分支；底层异常文本只进日志。
- **状态**：未修复

### N-05 anthropic 流式输出的 `stop_reason` 恒为 None

- **位置**：`shared/ai_models/llm/anthropic_llm.py:799-801`
- **原因**：`AsyncMessageStream.get_final_message` 是协程函数，代码调用后没有 await，直接对返回的协程对象取 `stop_reason` 属性，恒得 `None`。
- **证据**：【复现·主控】上游 `stop_reason=max_tokens` 时，`generate_text_stream_structured` 末帧 `finish_reason='stop'`（应为 `'length'`），并伴随 `RuntimeWarning: coroutine … was never awaited`；对已安装的 anthropic 0.95.0 直接验证 `iscoroutinefunction(get_final_message) == True`。
- **影响**：网关的流式路径丢失截断语义，OpenAI 兼容客户端无法得知回答被 `max_tokens` 截断，可能把半句话当成完整结果。上方注释（`:797-798`）写明了截断语义的重要性，实现与之不符。
- **修复方向**：改为 `await stream.get_final_message()`。
- **状态**：未修复

### N-07 ES 删除失败被吞掉，"清理失败必须中止"的守卫成了死代码

- **位置**：`shared/storage/elasticsearch_client.py:397-415`；失效的守卫在 `features/knowledge_space/services/pipeline_steps.py:1316-1327` 与 `features/knowledge_space/tasks/document_tasks.py:320-344`
- **原因**：`delete_document_chunks` 用 `except Exception` 捕获一切错误并返回 0，调用方包在它外面的 `try/except` 永远不会触发。
- **证据**：【复现】注入抛 `ConnectionError` 的 ES 桩，`delete_document_chunks` 返回 0 且不抛错，调用方按"清理成功"继续；【源码】被调方没有任何抛错路径。
- **影响**：重建索引或重处理文档时如果 ES 删除失败，新分块照常写入、旧分块残留在检索结果里——正是守卫注释自己声明的"错误结果"方向。同一路径上还叠加了 N-10。现有测试 `test_es_index_delete_before_write.py` 没有让删除抛错的用例，保护路径从未被覆盖。
- **修复方向**：适配层区分"索引不存在"与"失败"——前者降级，后者抛出或返回带状态的结果；删除、取消等希望尽力而为的调用方显式捕获。
- **状态**：未修复

### H-05 DashScope 探针覆写进程级全局凭据与地址

- **位置**：`shared/ai_models/asr/dashscope_client.py:21-41`；写入点 `shared/ai_models/connection_testers/asr.py:153`、`engines/document/media/audio/audio_utils.py:1315`、`engines/document/media/ocr/qwen.py:284`
- **原因**：`configure_dashscope` 直接写模块级的 `dashscope.api_key` 与 `dashscope.base_http_api_url`，SDK 每次请求都读这两个全局值；空 key 不写入，于是沿用上一个调用者留下的值。
- **证据**：【复现·主控，真实 SDK，仅替换网络层】

  ```
  进程内残留 KEY_A 时，用空 key 探针 → 以 KEY_A 发出请求并返回"连接成功"（冷启动对照：No api key provided）
  探针写入的 base_url 一直残留：之后留空地址的转写，带着自己的 key 发往探针指定的主机
  ```

- **影响**：默认 arq 模式下探针与后台转写同进程。用户 A 的后台转写可能以用户 B（探针）的 key 提交并计费；任何用户在测试表单里填的 `base_url` 会永久改写全局端点，之后同进程里其他用户的转写、OCR 请求会带着各自的 key 与数据发往该端点。OCR 在标准百炼地址下逐调用传 key，不会被串 key，但地址全局共享。修正原审计：串的是计费与端点，不是数据本身。
- **修复方向**：`submit_transcription` / `await_transcription` 增加 `api_key`、`base_url` 形参并透传给 SDK（SDK 支持逐调用传参，已实测可行），三处写入点不再写全局；探针对空 key 直接报"未配置 API Key"。未验证项：服务端是否按凭据隔离任务。
- **状态**：未修复

### M-04 `PUT /users/{id}` 改密不验证旧密码

- **位置**：`features/user/api/user_routes.py:322-369`；`features/user/services/user_service.py:526-537`
- **原因**：该路由只要求"本人或管理员"，服务层对 `password` 字段直接哈希入库，全段没有旧密码校验；而自助改密的强路径 `change-password` 是校验旧密码的。
- **证据**：【复现·主控】`PUT /api/v1/user/users/1 {"password": …}` → 200；受害者原密码登录 401，攻击者所设密码登录 200。对照：`change-password` 旧密码错误 → 401；普通用户改他人 → 403；改超管 → 403。
- **影响**：持有他人有效 access token（30 分钟内，或未锁屏的会话）即可改其密码并把原主人锁出。修正原审计："永久接管"应为"直到管理员介入"——默认未启用 SMTP（`features/notification/services/email_service.py:41-46`），受害者无法自助找回。改密后被盗的 refresh 仍然可用（N-02）。前端 `views/user/UserProfileView.vue:297-298` 的注释已自述该风险，但只在推荐路径上规避，后端没有封堵。
- **修复方向**：非管理员经 `PUT /users/{id}` 提交 `password` 时要求 `old_password`，或只允许管理员携带该字段（管理员重置走专用端点）。
- **状态**：未修复

### M-05 `.env.example` 的占位值不被识别，照模板部署即公开全部凭据

- **位置**：`core/security/config_validator.py:38-49`；`.env.example:11,16,27,28,34`
- **原因**：`INSECURE_SECRET_PATTERNS` 只列了 `your-super-secret-key` 等值，不含模板实际使用的 `your-jwt-secret-key`、`your-aes256-encryption-key` 等；validator 全文没有对 `encryption_key` 的检查；`validate_security_config` 永远返回 `True`（`:257`），只告警不阻断。
- **证据**：【复现·主控】`SECRET_KEY=your-jwt-secret-key` 时诊断只有一条长度 WARNING、CRITICAL 为 0；用该值签发的 admin token 通过真实认证链（对照：换别的密钥 → 401）；库中密文可用模板值解密。
- **影响**：`.env.example:2-3` 指导 `cp .env.example .env`，照做后 JWT 密钥、加密密钥、管理员密码、MySQL 与 MinIO 凭据全是仓库里的公开值，任何人都能伪造管理员 token。首次启动还会直接以配置里的占位密码创建管理员（`features/user/api/startup.py:72-78`）。走 `deploy.sh` 时不触发，脚本会替换为随机值。
- **修复方向**：模板占位值加入检测清单；`SECRET_KEY` 为空或命中占位值时拒绝启动（与 `ensure_crypto_key` 对称）；`deploy.sh` 的 `ensure_env` 对已有 `.env` 检测占位值。
- **状态**：未修复

### M-19 rerank 返回空结果时绕过降级，检索结果被清空

- **位置**：`shared/ai_models/rerank/cohere_rerank.py:157-173`；调用方 `engines/rag/retrieval_engine.py:302-345`
- **原因**：客户端在响应缺少 `results` 键或 `results` 为空时直接返回 `[]` 而不抛错；上游的降级只对异常生效（`except Exception` → 返回原始结果），空列表被当成"重排结果"赋值。另外客户端不做异常翻译，缺字段时裸 `KeyError`。
- **证据**：【复现·主控，真实检索引擎】ES 命中 3 条：响应 schema 漂移（`KeyError`）→ 降级保留 3 条；响应缺 `results` 键或为空 → 返回 0 条，没有走降级分支。
- **影响**：rerank 服务返回空结果时，一次本应有结果的检索直接返回空，且只有 info 级日志，违背 `retrieval_engine.py:339` 注释声明的"失败降级返回原始结果"。异常不翻译导致连接测试给用户显示 httpx 英文原文或裸的 `'relevance_score'`。原审计提到的 `top_k=0` 在主链路不可达（schema 约束 `ge=1`）。
- **修复方向**：`results` 缺失或为空时显式抛错交给上游降级；HTTP 错误经 `translate_provider_error` 翻译；返回前在本地按 `top_k` 截断。
- **状态**：未修复

### M-02 通知 WebSocket 建立后不再校验

- **位置**：`features/notification/api/routes.py:122-135`
- **原因**：鉴权只在握手时做一次，`receive` 循环里没有重校验；`ConnectionManager` 没有按用户断开的方法，拉黑与停用操作也不触碰 WS 连接。
- **证据**：【复现】拉黑、停用、token 自然过期后，既有连接仍收到 `notification.new` 推送；同一 token 的新握手被拒（4401/4403）。
- **影响**：用盗取 token 建立的长连接在受害者改密或被停用后仍然有效，直到 TCP 断开；`docker/nginx.template.conf` 对 `/api/` 的 `proxy_read_timeout` 是 3600 秒，且有 ping 保活。影响面限于只读通知。
- **修复方向**：收到 ping 时重做黑名单与过期检查；拉黑、停用、改密时主动断开该用户的连接。
- **状态**：未修复

### M-08 PDF 逐页渲染没有应用级上限

- **位置**：`engines/document/media/ocr/qwen.py:123-125`；调用方 `features/knowledge_space/services/document_pipeline.py:1791`（VLM 线，144dpi）、`engines/document/media/ocr/connector.py:164`（OCR 线，按路由配置，300dpi）
- **原因**：`page.get_pixmap(dpi=dpi)` 之前没有按页面尺寸或像素总量钳制，全部页图同时驻留内存，也没有页数与字节数上限。MuPDF 有隐式上限（边长约 23040px），但远高于安全内存。
- **证据**：【复现·主控，真实渲染函数】

  ```
  520 字节 PDF：MediaBox 5760pt @144dpi → 渲染成功，峰值 RSS 860MB
                MediaBox 8000pt @144dpi → 1.2 秒内 RSS 超过 1.5GB，被终止
                MediaBox 2880pt @300dpi → 渲染成功，峰值 RSS 924MB
                MediaBox 5760pt @300dpi、14400pt @144dpi → MuPDF 报 "Overly large image" 拒绝
  ```

- **影响**：知识库的 PDF 策略设为 `vlm` 或 `external_ocr` 时，一个几百字节的 PDF 首页就能让进程 OOM。前提是非默认策略；默认的 deepdoc 路径不经过这里（那条路径另有 DPI 上限）。
- **修复方向**：渲染前按 `page.rect` 钳制 dpi，使像素总量不超过预算（可复用 `scan_zoom_cap` 的思路）；改为逐页"渲染 → 上传 → 释放"。上限按仓库规则做成配置项。
- **状态**：未修复

---

## 三、低危（24 条）

| ID | 位置 | 原因 | 影响（含前提） | 修复方向 | 状态 |
|---|---|---|---|---|---|
| N-09 | `core/auth/dependencies.py:46` | 强制改密门禁的豁免判断用 `request.url.path`，该值由请求的 Host 头拼出，不是真实路由路径【复现·主控】 | 把 Host 头伪造成 `localhost/users/me` 这类形态即可命中豁免清单，被强制改密的账号绕过门禁（实测 403 变 200）。前提是后端直接对外可达；默认 nginx 会拒绝这类 Host（agent 在容器内实测） | 改用 `request.scope["path"]` | 未修复 |
| N-10 | `features/knowledge_space/tasks/document_tasks.py:342-344` | 抛 `PermanentProcessingError` 时只传了一个位置参数，构造函数（`features/knowledge_space/exceptions.py:321`）要求 `document_id` 与 `error_message` 两个【复现·主控】 | 重处理前清理旧 ES 分块失败时，本应抛出的"永久错误"变成 `TypeError`，落入通用重试分支，错误信息也丢失。全仓只有这一处调用形态错误 | 按 `PermanentProcessingError(document_id=…, error_message=…)` 调用；该分支目前被 N-07 挡住而不可达，两处一起修并补用例 | 未修复 |
| N-11 | `router/index.ts:329`；入口 `views/auth/LoginView.vue:101` | chunk 加载失败的处理是 `location.replace(to.fullPath)`；`//evil.example` 形态的 redirect 参数以 `/` 开头，`router.push` 不会把它归一化成站内路径【复现】 | 发版窗口内（旧页面请求已被替换的 chunk）登录后可能被带到外部站点。触发依赖发版时机，攻击者无法主动制造。仅一个 agent 在 Chromium 中端到端复现，另一角度为源码审读 | redirect 参数只接受以单个 `/` 开头的值；`router.onError` 里先规范化路径 | 未修复 |
| N-12 | `features/user/services/user_service.py:186-187,204-207`；`features/user/api/startup.py:384-385`；`core/database/database.py:158-161` | 三处 `except Exception: pass` 不记任何日志：找回密码全链路、启动期迁移 DDL、连接断开时的 commit【复现】 | SMTP 未启用或数据库故障时，找回密码仍提示成功且无日志可查；DDL 失败后仍打印"迁移完成"；写入被静默跳过而调用方以为已提交（此处还会吞掉 `CancelledError`） | 前两处补 warning 日志并按错误类型收窄；commit 失败必须抛出 | 未修复 |
| N-13 | `features/evaluation/services/attribution_analyzer.py:319-321` | `_es_source_in_index` 捕获一切异常并返回 `False`，与"文档确实不在索引"无法区分【复现】 | ES 一旦故障，评测归因给出高置信度的"索引同步缺失"错误结论并进入运营待办 | 改为三态返回，只有"确认不在索引"才归入该分类，查询失败单列 | 未修复 |
| H-03 | `api/knowledge/document.ts:282-284` | `<video>` 标签带不了 Authorization 头，access token 被拼进 `?token=`；nginx 默认的 combined 日志记录完整请求行【源码】 | 30 分钟有效的 access token 进入容器访问日志，有效期内可调用任意 API。修正原审计：进 URL 的是短效 access token，不是"长效 JWT"；refresh token 放 URL 会被拒绝；不进浏览器历史与 Referer | 后端签发短时一次性的播放票据；或 nginx 对该 location 的日志掩码 `token=` 参数 | 未修复 |
| H-06 | `shared/ai_models/llm/anthropic_llm.py:401,472` | `generate_text` 与 `generate_text_stream` 直接裸调 SDK，同文件其余四个同类方法都经 `translate_provider_error` 翻译【复现】 | 调用方拿到英文 SDK 原文而不是中文提示（如 Wiki 生成失败的文案）。全仓没有调用方按异常类型捕获，无功能损失——原审计定为 HIGH 偏高 | 补上与同类方法相同的 try/except | 未修复 |
| L-04 | `core/database/database.py:77-79`；`setting/yaml_config/config.py:196` | 数据库连接的 `ssl` 默认 `False`，`.env.example` 与 `default.example` 都没有暴露这个开关【源码】 | 后端到 MySQL 的流量（含数据库口令）默认明文；跨主机部署时只能手改 YAML 才能开启 | 在模板中暴露开关，并在部署文档说明 | 未修复 |
| L-05 | `core/security/config_validator.py:138-142` | 对可能为 `None` 的管理员密码调用 `.lower()`【复现】 | 不带 `.env` 启动时 `create_app()` 抛 `AttributeError`，报错误导，其后的安全诊断全部跳过 | 先做 `password or ""` 兜底并告警 | 未修复 |
| L-07 | `core/middleware/rate_limit.py:56-62,210-213` | 登录限流只按 IP 计数（5 次/分钟），没有账户维度的失败计数【源码】 | 多个 IP 可以对同一个账户持续低速爆破。经 nginx 时来源 IP 不可伪造，缺口只在账户维度 | 增加按账户名的失败计数与退避 | 未修复 |
| L-08 | `shared/ai_models/errors.py:175,183`；出口 `features/agent_api/services/openai_gateway_service.py:55-58` | 上游错误原文截断后拼进 message（"服务商返回：…"），网关把 message 原样放进错误信封返回给 API 调用方【源码】 | 上游端点地址、trace_id 等内部细节泄露给持有 API key 的调用方；个别服务商的鉴权失败文案会回显脱敏后的 key 片段，也会一并透传。修正原审计："完整 key 泄露"不成立 | 网关出口只返回人类可读的前半句，原文仅进日志 | 未修复 |
| L-10 | `shared/ai_models/errors.py:123-132,148-151` | 额度判定是纯子串匹配，`insufficient`、`balance` 等词会命中权限类错误、瞬时的 400 限流、回显了提示词的错误 | 用户被告知"请充值"；文档任务把它当成永久错误，首次失败即终判、不再重试；网关返回 `insufficient_quota`【复现·主控】 | 优先读结构化错误码；词面匹配要求与计费词共现 | 未修复 |
| L-13 | `shared/ai_models/connection_testers/asr.py:137-143` | 除 401/403/5xx 外一律判为连接成功（注释写明是有意容忍 400） | "测试连接"是 ASR 配置唯一的验证闸门（保存时不验证），填错模型名也显示成功，到音视频解析时才暴露；与同模块的 LLM 探针、dashscope 分支都不一致【复现·主控】 | 按错误码区分：404、429 判失败；只对静音探测引起的 400 放行 | 未修复 |
| L-14 | `shared/ai_models/embedding/ollama_embedding.py:119,144` | 直接用 httpx 调用后不校验返回：单条时 `embeddings[0]` 裸 `IndexError`，批量时静默返回 `[]`（openai 线由 SDK 抛 `ValueError`）【复现·主控】 | 批量返回空列表时，整篇文档的分块没有向量就入库，且无告警。前提是服务端返回空数组，真实 Ollama 是否会这样未验证。同一函数显式传 `batch_size=None` 会抛 `TypeError`，而 openai 线回退默认值（原审计 M-16） | 空返回与数量不符时显式报错；两线统一 `batch_size` 语义 | 未修复 |
| L-16 | `shared/ai_models/llm/openai_compatible.py:402-410` | `enable_thinking` 受限后的第二次调用写在 except 块里，既不翻译异常也不记日志 | 业务侧 `generate_text` 的调用方拿到英文 SDK 原文；文档 worker 把额度错误从"首次即终判"变成照常重试。网关路径不经过这里【复现】 | 把第二次调用纳入同一个 try/except | 未修复 |
| M-11 | `features/user/services/model_config_service.py:649`；`shared/ai_models/base_model.py:87` | `extra_config` 是无校验的字典，`"timeout": null` 直达 httpx（读、写、连接池超时变为无限）【复现】 | 上游挂住时调用永不返回，并占满该模型的并发槽。需要管理员手工填入；"测试连接"不读 `extra_config`，测不出来 | schema 把 `timeout` 限定为正数 | 未修复 |
| M-12 | `shared/ai_models/base_model.py:206` | `"max_concurrent": 0` 生成 `asyncio.Semaphore(0)`，永不放行【复现，六条客户端线一致】 | 该客户端的所有调用在发请求前永久挂起，零请求零日志，改配置前无法自愈 | schema 把 `max_concurrent` 限定为正整数 | 未修复 |
| M-13 | 8 处 `stop_after_attempt(3)`（openai/ollama/embedding/rerank 线） | tenacity 的次数写死为 3，`self.max_retries` 只赋值、不读取【复现·主控】 | 用户设 0 仍然重试 3 次，设 10 无效。anthropic 线经 SDK 生效，但 SDK 的 `3` 表示总共 4 次尝试，语义与其它线相反 | `stop_after_attempt` 读取实例值并统一语义 | 未修复 |
| M-14 | `shared/ai_models/connection_testers/llm.py:120-131` | 探针没有声明约束、而服务商先报 thinking 错误时，"流式 + thinking"这个组合从未被尝试【复现，调用序列实录】 | 只有这一窄组合会把用户引向错误的配置方向；声明任一 quirk 即可通过 | 流式回退时带上 thinking | 未修复 |
| M-15 | `shared/ai_models/llm/anthropic_llm.py:313` | `budget_tokens` 有 1024 的下限；`max_tokens ≤ 1024` 且开启 thinking 时，发出的请求体违反 SDK 文档约束【复现请求体；服务端是否返回 400 未实测】 | 探针（预算常量 512）与网关请求可能因此失败 | 预算钳制在 `max_tokens` 以内，或此时关闭 thinking | 未修复 |
| M-20 | `shared/ai_models/base_model.py:199-201` | `cache_signature` 只含 base_url、model、extra，think/num_ctx 不在其中【复现，经真实改写路径串键】 | 600 秒内会拿到另一套 quirks 配置生成的改写结果（不落库） | 把影响输出的 quirks 并入签名 | 未修复 |
| M-21 | `api/index.ts:352` | 普通上传的 `JSON.parse` 没有 try/catch（分片路径 `:463-470` 有）【复现】 | 响应声明为 JSON 而 body 非法时，上传弹窗按钮一直转圈、没有任何提示。触发条件窄 | 照分片路径包一层 try/catch | 未修复 |
| M-24 | `components/knowledge/DocumentCompareView.vue:255-259` | `onBeforeUnmount` 是空的；API 层注释写"调用方负责 revokeObjectURL"（`api/knowledge/document.ts:202`），组件注释写"由 api 层管理"【复现，计数】 | 每打开一次对比预览泄漏一份整文件，直到刷新页面 | 卸载时 `revokeObjectURL` | 未修复 |
| M-25 | `api/knowledge/evaluation.ts:168-176` | 裸 `fetch` 不经过 request 封装，没有 401 刷新链；调用方的空 catch 以为拦截器会处理【复现】 | access token 30 分钟过期后点击导出没有任何反应；403/404/500 同样零提示 | 改用带认证的下载方法 | 未修复 |

---

## 四、规范与卫生（15 条，无运行时后果或后果很轻）

| ID | 位置 | 现状 | 影响 | 处理建议 | 状态 |
|---|---|---|---|---|---|
| H-01 | `frontend/package-lock.json` | `npm audit` 全量 3 critical + 12 high；只看生产依赖是 0 critical + 8 high【主控实测】 | critical 全部在构建链的开发依赖里；dompurify、`@vue/server-renderer` 等公告的触发条件本项目不满足。修正原审计：数字准确，但可达面比标题暗示的小 | 跑 `npm audit fix`（不带 `--force`）后回归；公告按"构建链 / 进产物"分档评估 | 未修复 |
| H-02 | `backend/uv.lock` | `pip-audit` 全量 398 条公告、涉及 27 个包，集中在 pillow、aiohttp、filelock、pypdf、pyjwt 等【主控实测】 | 多数包在本项目没有受影响的调用面（如 aiohttp 在应用代码中零 import，是无人使用的依赖声明）；有可达面的是 N-08（python-multipart）与 X5（starlette） | 分批 `uv lock --upgrade-package <pkg>` 并回归；移除 aiohttp 依赖声明；CI 加 `pip-audit` | 未修复 |
| X5 | `backend/uv.lock`：fastapi 0.128.0 约束 `starlette<0.51.0,>=0.40.0` | starlette 公告的修复版（1.0.1–1.3.1）都不满足这个上界，单独升级 starlette 必然冲突【主控核对】 | starlette 上的公告（含 N-08 相关）无法独立修复 | 联动升级 fastapi 与 starlette | 未修复 |
| L-22 | `features/knowledge_space/api/startup.py:72`；引用点 `core/middleware/exceptions.py:18-20` | 异常注册函数放在 `startup.py`，而仓库规范要求放 `api/exception_handlers.py`；其余四个 feature 都合规【源码】 | 无运行时故障；新增 feature 的异常处理器要手改 core | 函数原样搬到 `exception_handlers.py` | 未修复 |
| L-24 | `features/knowledge_space/models/document_task.py`、`document_task_batch.py` | 同一文件内 CRLF 与 LF 混用（已在 HEAD）【主控核对】 | 无功能影响；编辑器一旦归一化行尾就是整文件 diff，CI 拦不住 | 单独一个提交统一行尾 | 未修复 |
| L-27 | `features/user/models/user.py:119-129` | `check_password` 全仓零调用方，还引入了同步哈希原语【源码】 | 无现行后果；将来若在 async 路径被调用会阻塞事件循环 | 删除方法及其 import | 未修复 |
| L-29 | `.github/workflows/ci.yml:59-92` | 前端 job 没有 `npm audit`，eslint 未启用 `vue/no-v-html`【源码】 | 新增 `v-html` 点位（N-01 的攻击面）和新依赖公告都不会被拦下。修正原审计：升级 dompurify 对 N-01 无效，绕过不依赖它的缺陷；`WikiBrowserView.vue:99` 已手动转义，不在受影响面内 | 启用规则，并给现有 4 处 `v-html` 加基线豁免 | 未修复 |
| L-30 | `.github/workflows/ci.yml:17,20,25,65,68,100` | 4 个 action、6 处引用全部使用可变 tag，没有 `permissions` 限制【主控核对】 | tag 被篡改时恶意代码会进入 CI | 钉到 commit SHA，加 `permissions: contents: read` | 未修复 |
| X4 | `shared/ai_models/llm/anthropic_llm.py:335-340` | `generate_text` 上的 `@retry` 只匹配内建的 `ConnectionError`、`TimeoutError`、`OSError`，SDK 包装后的异常一次也不会触发【复现】 | 无运行时后果，但会让人误以为这一层有 tenacity 重试（实际重试来自 SDK 自身） | 删除装饰器，或改为匹配 SDK 异常 | 未修复 |
| M-10 | `deepdoc/parsers/excel.py:1195,1214,1276` | xlsx 内嵌的 XML 用标准库 `ElementTree` 解析，而仓库约定内嵌 XML 必须经 `safe_fromstring`（`deepdoc/compat/compat.py:196-218`）【源码】 | 属规范偏离：expat 已拦截经典实体炸弹，残余放大小于 100 倍，实际后果很轻 | 改用 `safe_fromstring` | 未修复 |
| S-01 | `features/knowledge_space/services/media_processing.py:792`（715 行）、`features/knowledge_space/tasks/document_tasks.py:169`（574 行）、`features/knowledge_space/services/document_pipeline.py:185`（561 行）【主控核对】 | 三个超 500 行的函数都存在不改变行为的等价简化：video 函数有 3 处重复调用和 1 处恒真条件，pipeline 函数有 6 处冗余守卫。修正原审计：可简化的集中在这三个，不是"387 个" | 维护成本，无运行时后果 | 先做无风险的去重，再提取阶段函数；`_run_evaluation` 没有测试覆盖，重构前先补 | 未修复 |
| S-02 | `shared/ai_models/llm/anthropic_llm.py:574`（7 层）、`features/agent_api/services/openai_gateway_service.py:354`（5 层）、`deepdoc/parsers/excel.py:558`（7 层） | 事件分派与状态更新挤在最深的分支里；已写出逐事件等价的平坦版本。修正原审计：实测深度是 7/5/7，不是 11/9/8【源码】 | 新增事件类型必须改在最深处 | 用分派表或 guard clause 压平 | 未修复 |
| S-03 | `views/space/WikiBrowserView.vue`（3169 行）等 5 个超过 1600 行的组件 | 27%–45% 的行是内联 scoped CSS；现有测试对这 5 个组件零覆盖【源码】 | 维护成本，无运行时后果 | 先补特征化测试；样式外置；按独立状态域拆子组件 | 未修复 |
| S-04 | `views/user/UserManageView.vue:619`、`views/user/UserProfileView.vue:248` | 密码强度正则与提示文案逐字重复；注册、重置、改密入口另有实现，其中两个只校验长度【源码】 | 前端规则与后端不一致（后端兜底，无安全后果） | 提取共享常量与规则对象 | 未修复 |
| 其它死代码 | `features/knowledge_space/services/pipeline_steps.py:741`（`generate_single_embedding`）；`features/knowledge_space/exceptions.py:507`（`RerankError`） | 全仓没有生产调用方 / 没有任何 raise【源码】 | 无现行后果 | 删除 | 未修复 |

---

## 附：原审计其余条目的去向

原审计共 76 个编号条目（B/H/M/L/S 及 §9 的 X 系列），去向如下：

- **43 条以原编号收录**在本清单。
- **7 条并入其它条目**：H-04 → N-01（真正的缺陷是回填顺序，token 存 localStorage 只是放大器）；M-01 → N-02；L-18 → N-04；L-21 → N-11；L-23 → N-06；L-03 → H-03；M-16 → L-14。
- **4 条被证伪**：M-17（复核未发现两条 embedding 线的异常类型不一致）、L-31（`parse_stream_consumer.py:187` 是后台任务被取消时的规范终止写法）、X1（`RerankError` 类存在，见"其它死代码"）、X2（`/users/me/permissions` 并未被豁免，实测 403）。
- **3 条属注释写明的有意设计，后果与目的不悖**：M-03（强制改密门禁只管交互会话，API key 通道按设计不受限）、L-01（`/health/detailed` 供运维诊断，匿名可读）、L-02（`/docs`、`/redoc` 常开，默认 nginx 只转发 `/api/`）。
- **其余 19 条事实成立但说不出可达的后果**（例如 SQL 拼接的值全部来自代码、`pickle.loads` 只作用于 Redis 内部数据）：M-09、M-18、M-22、M-23、M-26、L-06、L-09、L-11、L-12、L-15、L-17、L-19、L-20、L-25、L-26、L-28、X3、S-05、S-06、S-07。明细见归档原文。

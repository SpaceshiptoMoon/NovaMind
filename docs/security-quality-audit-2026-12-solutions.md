# NovaMind 安全与质量审计：根因分析与代码级修复方案（2026-12-21）

> 对应 `docs/security-quality-audit-2026-12.md` 的全部 56 条已确认问题。
> **本文只做根因分析与方案设计，未执行任何代码修改。** 行号基于当前工作区（含未提交改动）实测；实施时请以当时 diff 后的状态为准。
> 分析方法：五个独立核查通道逐条进入源码确认失败机制（覆盖全部 56 条、全部行号实测核对，个别条目做了实跑验证——M-07 补丁等价性、N-09 的 Host 注入路径、H-05 的 SDK 逐调用传参机制、X5/H-02 的 PyPI 元数据），在条目级根因之上归纳了十个跨条目的机制环。
> 全部方案遵守 AGENTS.md 硬规则：业务异常走 `BaseAPIError` + `register_module_exceptions`、补丁通用化（判据第一性原理、数值走配置并在 `.env.example`/YAML 模板暴露）、失败方向安全、engines 层零 features/setting import、CRLF/vendored 文件保持行尾与最小 diff。每条附**正反两用例**回归测试（触发场景 + 相邻正常场景不误伤）。

---

## 一、总体根因归纳：问题出在哪一环

56 条问题不是 56 个孤立失误，收敛为 **10 个机制环 + 3 个补充类**（第 1–10 类为机制环，11–13 为补充类；56 条每条恰归一个主类，跨类机制以括注标出）。修复时应以"类"为单位安排提交序列，而不是逐条打补丁——同一类上的多条往往共享同一处改动（如 N-02 的统一吊销入口一次性覆盖 M-02/N-03 的接线点）。

| # | 机制环 | 一句话根因 | 涉及条目 |
|---|---|---|---|
| 1 | **契约改动只改一头** | 契约变更时 docstring、路由描述、前端调用、TS 类型没有同步清单，也没有任何静态检查或测试拦截（ruff F821 可静态检出却没跑） | B-01、N-06（M-05 的清单漂移兼属 10） |
| 2 | **安全状态变更与会话吊销脱节** | "该用户全部凭证失效"这一语义拆在三套互不感知的机制里：iat 黑名单（access 侧）、jti 登记表（refresh 侧）、WS 连接注册表；改密/停用只调了其中一环 | N-02、N-03、M-02 |
| 3 | **管线顺序与所有权缺陷** | "消毒之后回填"的顺序使失败分支绕过消毒；blob URL 的释放契约只存在于 api 层注释，组件凭错误印象声明"无需清理" | N-01、M-24 |
| 4 | **守卫挂在错误的层** | zip 守卫只挂 deepdoc 解析器入口（shared readers 与 excel 批注旁路绕过）；渲染接口只认"精度"（dpi）不认"预算"（像素总量）；schema 对自由字典零数值约束 | M-06、M-08、M-11、M-12、M-15、M-20、L-04 |
| 5 | **失败被折叠成成功** | 存储适配层 `except → return 0/False/[]`，让上游"清理失败必须中止"守卫成死代码、归因给出高置信度错误结论；异常处理器用鸭子类型判定业务异常，第三方异常（带 `code` 属性）伪装成业务异常把 SQL 直出响应体 | N-04、N-07、N-10、N-12、N-13、M-19（M-06 的 ofd 吞 MemoryError 同型，主归 4） |
| 6 | **进程级全局状态承载每用户凭据** | dashscope SDK 的模块级 `api_key`/`base_http_api_url` 被探针、转写、OCR 三条多用户链路"先后写、共享读"，空值"不写入"使残留值成为静默回退源 | H-05 |
| 7 | **SDK/库 API 误用与依赖锁死** | async 协程漏 `await` 且 `getattr` 默认值把错误静默化；fastapi 0.128 的 `starlette<0.51` 上界锁死安全修复；tenacity 装饰器字面量与运行期实例字段从未建立联系 | N-05、N-08/X5、M-07、M-13、X4、H-01、H-02 |
| 8 | **前端封装旁路与注释失实** | 裸 fetch/XHR 双实现防护漂移绕过 401 刷新链与统一 toast；redirect 参数无守卫且 `push`/`replace` 对 `//host` 语义不同；组件注释与 api 注释互相矛盾 | M-21、M-25、N-11、H-03（M-24 主归 3） |
| 9 | **重复实现无单一出处** | 密码强度规则四处三套实现并逐份衰减（两处只剩长度校验）；异常翻译层逐方法手工包裹，最老的两个基座方法漏网 | S-04、H-06、L-16、L-13、L-14、M-14 |
| 10 | **CI/配置门禁缺口** | `v-html`、npm audit、pip-audit、action SHA 钉扎、占位值阻断全部无门禁；安全校验器恒返回 True 形同虚设 | M-05、L-05、L-29、L-30（H-01/H-02 主归 7） |
| 11 | **认证/门禁判定缺陷**（补充类） | 判定源或防护维度选错：用了可伪造的请求属性（Host 头拼出的 url.path）、少了凭证确认（持 token 即视为本人意愿）、防护缺账户维度轴 | N-09、M-04、L-07 |
| 12 | **错误出口与分类缺陷**（补充类） | 异常 message 未分内外受众直出网关；错误分类判据过粗且下游绑定"永久错误"放大误判代价 | L-08、L-10 |
| 13 | **结构与规范卫生**（补充类，无运行时后果或很轻） | 文件位置/行尾/死代码/超长函数与组件/规范偏离（内嵌 XML 绕开统一入口） | L-22、L-24、L-27、M-10、S-01、S-02、S-03、其它死代码 |

**贯穿性观察——失败方向不安全**是环 4/5 的共同底色：多处代码把"能力缺失"实现成了"错误结果"（守卫折叠成 0 → 旧 chunk 残留进检索；ES 查询失败折叠成 False → 错误归因进运营待办；吞 MemoryError → 静默空文档；rerank 空结果压平 → 检索被清空）。这与 AGENTS.md 补丁原则相反。修复这些条目时统一遵循：**宁可显式失败/拒收/告警，不可假成功**。

**产品决策点（2 处，方案给出推荐）**：N-03（管理员状态豁免是否移除——推荐移除，超管不可停用已是系统不变量）；M-04（`PUT /users/{id}` 改密是验旧密还是禁止——推荐验旧密）。N-06 的两个方向中推荐 B（保持严格模式，与当前变更集把测试也改成严格断言的意图一致）。

---

## 〇、提交前必须处理（2 条）

### B-01 `GET /api/v1/user/model-providers` 必然 500

- **位置**：`backend/src/features/user/api/model_config_routes.py:48`（使用 `ModelProviderInfo`），`:15-26` import 块缺失该类（类定义在 `features/user/schemas/model_config_schema.py:278-293`）；`frontend/src/views/user/ModelConfigView.vue:151-163`
- **影响**：任何已登录用户访问必 500（ruff 实测 `F821`）；前端 `Promise.all` 无 catch，一处 reject 让厂商列表与配置列表一起静默空白。
- **根因**：环 1——新增 schema 后 import 未同步，且该路由零测试、提交链未跑 ruff（F821 静态可检）。
- **方案**：
  1. 后端补 import（顺带修同文件 I001 排序）：
     ```python
     from novamind.features.user.schemas.model_config_schema import (
         AvailableModelsWithInfoResponse,
         ModelConfigAvailableModelsResponse,
         ModelConfigCreate,
         ModelConfigListResponse,
         ModelConfigResponse,
         ModelConfigUpdate,
         ModelProviderInfo,
         ModelProviderListResponse,
         ModelTestRequest,
         ModelTestResponse,
         SetDefaultModelRequest,
     )
     ```
  2. 前端改 `Promise.allSettled`，消除 unhandled rejection 且一处失败不拖垮另一处（错误提示仍归 axios 拦截器统一 toast，不在此重复）：
     ```ts
     const [providerRes, configRes] = await Promise.allSettled([
       userApi.getModelProviders(),
       userApi.getModelConfigs(),
     ])
     if (providerRes.status === 'fulfilled') providers.value = providerRes.value.items
     if (configRes.status === 'fulfilled') configs.value = configRes.value.items
     ```
- **回归测试**（`backend/tests/features/user/test_model_provider_catalog_route.py`）：正例——认证 override 后 GET 该路由 → 200 且 `items` 与 `list_provider_specs()`（`features/user/model_provider_catalog.py`）一致；反例——相邻路由 `GET /api/v1/user/model-configs` → 200 不受波及。测试基建参照 `tests/core/test_auth_security_fixes.py` 的 ASGITransport 挂路由模式。

### N-06 「生成章节文档」每次都入队必然失败的任务

- **位置**：`features/knowledge_space/tasks/video_narrative_task.py:43-49`（严格模式 `if not llm_model: raise RuntimeError`）；`features/knowledge_space/api/document_routes.py:1130`（描述仍写"留空=上传者默认 LLM"）；`frontend/src/api/knowledge/document.ts:103`（发 `llm_model: null`）；`views/space/DocumentDetailView.vue:1024`（不传模型）
- **影响**：详情页叙事生成 100% 失败；接口 200"已入队"误导调用方。
- **根因**：环 1——同一变更集把任务函数**和单测**（`test_video_narrative_owner.py:117-127` 已断言严格模式）改成严格模式，但 docstring、路由描述、前端三处未同步；且严格模式下前端没有任何通道把 KB 配置的 `narrative_llm_model` 带上。
- **方案（选项 B，推荐：保持严格模式，与变更集意图一致）**：
  1. 路由 schema 前置校验，缺参直接 422 而非 200-后-失败：
     ```python
     llm_model: str = Body(..., embed=True, min_length=1,
         description="合成用 LLM 模型（必填；取知识库视频解析配置的叙事合成模型）"),
     ```
  2. 前端从 KB 配置取模型传入（类型已存在：`api/types.ts:452` `VideoParsingConfig.narrative_llm_model?: string`）：
     ```ts
     let narrativeModel: string | undefined
     try {
       const kbConf = await knowledgeBaseApi.getConfig(spaceId.value, kbId.value)
       narrativeModel = kbConf.config.parsing?.video?.narrative_llm_model || undefined
     } catch { /* 配置读取失败不阻断；后端任务侧仍显式报错 */ }
     await documentApi.generateNarrative(spaceId.value, kbId.value, docId.value, narrativeModel)
     ```
     `document.ts:100-104` 的 `llmModel` 改必填参数、请求体 `{ llm_model: llmModel }`。
  3. 描述同步（**复核修正：实为 5 处**）：任务 docstring `:20`、路由 `:1130` description、`document.ts:99` jsdoc，另有同款"留空=默认 LLM"漂移注释 `frontend/src/api/types.ts:453` 与 `knowledge_base_schema.py:378`；选项 B 下前端 catch 注释写"后端路由 422 拒收"。
  4. 可选强化：`knowledge_base_schema.py:377` 加 model_validator——`narrative_synthesis=True` 时 `narrative_llm_model` 必填（把失败挡在保存配置时）；任务侧 `:45` 严格检查保留为后盾（解析完成自动入队路径不经路由）。
  - 备选项 A（恢复"留空取默认 LLM"，前端零改动）：`video_narrative_task.py` 恢复 `llm_model = await mcs.get_user_default_model_name(owner_id, "llm")` 兜底（`ModelConfigService.get_user_default_model_name` 服务仍在用），并把两处描述改为"留空=凭证归属用户默认 LLM，无默认则任务失败"。仅在产品希望保留隐式回退时选择。
- **回归测试**：路由缺参 422 用例；`test_video_narrative_owner.py` 严格模式用例保持；前端 Vitest 断言 `generateNarrative` 收到 KB 配置的模型。

---

## 一、高危（6 条）

### N-01 存储型 XSS：公式渲染失败时原文在消毒之后回填

- **位置**：`frontend/src/utils/markdown.ts`——`:74-80` `renderMath` 失败返回 `null`（签名谎称 string）；`:92-97` `put` 失败时把**未转义原始 LaTeX** 存入 store 并仍返回占位符；`:143-146` DOMPurify 消毒；`:155` 消毒后回填 `@@MATH_i_@@` 占位符
- **影响**：公式内 HTML 绕过 DOMPurify 进入页面；全站 4 个 `v-html` 中 3 个受影响（`MarkdownRenderer.vue:2`、`WikiBrowserView.vue:230`、`WikiGraphPanel.vue:138`；第 4 处 `WikiBrowserView.vue:99` 已手动转义不在受影响面）。输入来源包括 Wiki 正文、解析文本、LLM 回答；受害者 token 存于 localStorage（`api/index.ts:59-69`），可被读取导致账户接管。
- **根因**：环 3——管线顺序缺陷 + 失败分支违约。设计意图是"store 只装 KaTeX 自产可信 HTML，消毒后回填"，失败分支把不可信原文塞进了同一条"消毒后回填"通道；`:94` 注释（"保留原文交 marked 正常处理"）与实现不符。已核实 `mathStore` 是 `extractMath` 闭包内的每次调用局部数组，无外部消费方——修复是纯函数内局部改动。
- **方案（失败公式交回 marked + DOMPurify，结构性消除"消毒后注入不可信内容"通道）**：
  ```ts
  function renderMath(latex: string, display: boolean): string | null {
    try {
      return katex.renderToString(latex, { displayMode: display, throwOnError: true })
    } catch {
      return null
    }
  }

  // extractMath 内：
  const put = (latex: string, display: boolean): string | null => {
    const rendered = renderMath(latex, display)
    if (rendered === null) return null   // 失败原文绝不进 store——回填发生在消毒之后
    store.push(rendered)
    return `${MATH_TOKEN_START}${store.length - 1}${MATH_TOKEN_END}`
  }
  ```
  两个 replace 调用点改法不同（**复核修正：行内点不能简写为 `put(...) ?? m`**——会把 lead 捕获组吞掉，"有$x$公式"变"公式"）：块级 `put(latex, true) ?? _m`；行内 `const token = put(latex, false); return token === null ? m : lead + token`（lead 是 m 的前缀，失败返回 m 原文完整保留）。`:155` 回填点注释同步为"store 内容恒为 KaTeX 自产可信 HTML"；模块契约 `:34-37` 与 `renderMath` 上方 `:73` 行注释一并同步。
  - 备选：失败时先 `escapeHtml` 再入 store——可保持失败公式逐字不变，但保留了"消毒后注入"通道、依赖转义完整，不推荐为首选。
  - 行为影响：正常公式（渲染成功）路径完全不变；失败公式原文改经 marked 处理（LaTeX 语法可能被 markdown 吃掉——只发生在本就渲染失败的坏输入上，可接受）。升级 dompurify 对本条无效。
- **回归测试**（追加 `markdown.test.ts`）：攻击用例 `renderMarkdown('$\\notacommand <img src=x onerror="alert(1)">$')` 断言不含 `onerror` 且含 `<img src="x">`（行内 + 块级两版）；不误伤——现有 `:79-85`（失败无 HTML 公式仍显示原文）、`:51-62`（成功公式出 katex HTML）保持通过。

### N-02 改密不吊销 refresh token

- **位置**：`features/user/services/user_service.py:522,555,603,630,691,750,788`（七处安全事件只调 `blacklist_all_user_tokens`，只写 iat 时间戳墙）；`features/user/services/auth_service.py:264-366`（`refresh_access_token` 只查 jti 吊销 + family 轮换 + 用户状态，从不查用户级黑名单）；唯一撤销 refresh jti 的路径是 `user_routes.py:477` 强制下线
- **影响**：改密/管理员重置/忘记密码后，被盗 refresh 每次轮换重置 7 天有效期，可无限续期。
- **根因**：环 2——`check_auth_blacklists`（`core/auth/blacklist.py:107-151`）已能一次合并查 token 级 + 用户级黑名单，但 refresh 签发链没接入；"全部凭证失效"只挂在 access 侧。
- **方案（两层，都做）**：
  1. **主修复（消费点，一处覆盖全部写路径）**——`auth_service.py:291-300` 刷新路径接入用户级黑名单：
     ```python
     jti = payload.get("jti"); fam = payload.get("fam")
     user_id = payload.get("user_id"); iat = payload.get("iat")
     if jti:
         # 改密/停用拉黑后，签发早于黑名单时刻的 refresh 一并失效（N-02）
         try:
             token_revoked, user_blacklisted = await check_auth_blacklists(jti, user_id, token_iat=iat)
         except AuthBlacklistError as e:
             # 复核修正：保持既有 Redis 故障语义（401）——直调会把 401 变 500，违反 BaseAPIError 硬规则
             raise TokenInvalidError(f"检查 Token 黑名单失败: {e}") from e
         if user_blacklisted:
             return None
         if token_revoked:
             ...  # 原 family 连坐逻辑不动
     ```
     存量无 `iat` 的 token：`is_user_blacklisted(user_id, token_iat=None)` 语义为"键存在即拒"——失败方向安全；改密后重新登录的新 refresh（iat 晚于墙）不受影响。
  2. **次修复（签发面卫生，统一入口）**——新增 `AuthService.revoke_all_user_sessions(user_id)`：`logout_all_sessions`（撤全部已登记 refresh jti）+ `blacklist_all_user_tokens`（iat 墙）+ WS 断开（M-02 联动）；把 11 个 `blacklist_all_user_tokens` 调用点（`user_service.py:522,555,603,630,691,750,788`、`user_routes.py:402,438,480`、`startup.py:53`）整体替换（复核注意：`:477-480` 强制下线本身已调 `logout_all_sessions`，替换后该路由只调 `revoke_all_user_sessions` 一次、勿连调两次；合并条目 M-01 的"仅 access 登出"残余本方案不覆盖，落地时显式声明该残留或要求登出必带 refresh；附带收益：停用→重新激活后旧 refresh 因已逐 jti 拉黑不再复活）。
- **回归测试**（扩展 `tests/features/user/test_refresh_token_family.py` 假 store 模式）：正例——`create_refresh_token` → 改密拉黑 → `refresh_access_token` 返回 None；反例——拉黑后新登录签发的 refresh（iat 晚于墙）→ 刷新成功；附加——`revoke_all_user_sessions` 后全部 jti 已吊销且 `user_tokens:*` 记录已删。

### N-03 被停用的管理员可经 refresh 恢复管理权限

- **位置**：`auth_service.py:341` 与 `core/auth/dependencies.py:106`（两处"非活跃**且**非管理员才拒绝"）；**核查发现的同型第三处**：`core/auth/ws_auth.py:69-70`（WS 握手同样豁免 admin，应一并修）
- **影响**："停用账号"对 admin 角色不生效，持有未过期 refresh 即可无限期恢复完整管理权限。
- **根因**：环 2——"保护超管"被错误实现成"豁免所有 admin 角色账号"（粒度选错：应绑定 `is_super_admin` 标记而非角色码）；且停用只挂 iat 墙不撤 refresh（N-02 同根）。**支撑决策的关键事实**：超管本来就不可能被停用（`user_service._ensure_not_super_admin` 拦截对 `is_super_admin` 的停用/删除/改密），因此"INACTIVE 的 admin"唯一来源是被合法停用的非超管管理员——角色豁免没有正当场景。
- **方案（选项 A，推荐：状态检查不再按角色豁免）**：
  ```python
  # auth_service.py:341 / dependencies.py:106 / ws_auth.py:69-70 三处同改
  if user_status != UserStatus.ACTIVE:        # 去掉 and not is_admin
  ```
  注释同步：`dependencies.py:99-102` 改为"INACTIVE 一律拒绝；超管不可被停用由 `_ensure_not_super_admin` 守卫保证"。若未来确需"停用的超管仍可处理紧急事务"，届时按 `is_super_admin` 标记显式豁免，不按角色码。
  - 备选项 B（保留豁免、靠会话吊销兜底）：残余风险是 Redis `user_tokens` 登记缺失窗口内签发的 refresh 仍可经豁免复活 admin——防线不闭合，不推荐单用。
- **回归测试**（`tests/core/test_auth_security_fixes.py` 的 `_FakeResolver` 模式）：正例——INACTIVE + is_admin → refresh 返回 None / 认证抛 `AuthorizationError` / WS 握手 4403；反例——ACTIVE + is_admin 正常使用不受影响；INACTIVE 普通用户仍拒绝（现状保持）。

### M-06 zip 解压炸弹守卫有缺口（不止 ofd）

- **位置**：守卫本体 `deepdoc/compat/compat.py:229` `guard_office_zip(binary, format_name)`（失败抛 `MismatchedPayloadError`，压缩比阈值 0.01 与 Apache POI 同款）。三个未设防消费点：`deepdoc/parsers/ofd.py:43`（无守卫）、`shared/document/readers/docx_reader.py:50`（python-docx 直接打开）、`deepdoc/parsers/excel.py:593`（批注预读发生在 `:103` 守卫之前——预读是"与 openpyxl 解耦"的 zip 级旁路）。另有 `ofd.py:59` `except Exception` 吞 `MemoryError`（OOM 边缘静默产出空文档）。
- **影响**：不到 1MB 的 ofd/xlsx/docx 即可让解析进程 OOM（实测 713KB ofd → RSS>1.5GB；259KB docx 炸弹走 DocxReader → 832MB）；默认 arq 下 worker 与 API 同进程，连带 API。docx 默认策略（`knowledge_base_schema.py:164,239` 默认 `default`）正走无守卫的 DocxReader。
- **根因**：环 4——守卫只挂在 deepdoc 解析器入口，shared readers 绕过引擎层守卫体系；excel 批注预读是后加的 zip 级旁路落在同函数守卫之前；ofd 从未接入而 `document_file_types.py:53` 注释虚报"已覆盖"（注释与实现脱节）；异常收口过宽把内存故障静默化。
- **方案**（`guard_office_zip` 幂等只读可重复调用；注意 `excel.py` 与 `docx_reader.py` 是 **CRLF**，保持行尾最小 diff）：
  1. `ofd.py:41` 魔数检查后插 `guard_office_zip(binary, "ofd")`（`:9` import 扩为 `guard_office_zip, safe_fromstring`）；`:57-60` 异常收窄：
     ```python
     except (zipfile.BadZipFile, LxmlError):
         continue                    # 单页损坏仍跳页（能力缺失）
     except RuntimeError as exc:     # 复核补强：加密条目抛 RuntimeError，显式说清原因优于裸栈炸穿
         raise MismatchedPayloadError(f"ofd 包内条目无法读取（{exc}）", format_name="ofd") from exc
     ```
  2. `docx_reader.py`：`:36-45` 头检查改为一次读全量 `payload`，`Document(...)` 前插 `guard_office_zip(payload, "docx")`，改 `Document(BytesIO(payload))` 避免二次磁盘读。
  3. `excel.py:589`（`_parse_drawing_annotations` 之前）：
     ```python
     if raw.startswith(b"PK\x03\x04"):
         guard_office_zip(raw, "xlsx")
     ```
  4. `document_file_types.py:52-54` 注释修正为"zip 结构守卫于解析器入口覆盖"，与修复同提交。
- **回归测试**（参照 `tests/engines/document/test_bad_payload_defense.py:90-125` 炸弹 fixture 与 `test_email_ofd_parsers.py` 的 `_build_ofd()`）：反例——ofd/docx/xlsx 三种炸弹（8MB NUL 单条目 ZIP_DEFLATED）分别被三入口拒收 `MismatchedPayloadError`；monkeypatch `safe_fromstring` 抛 MemoryError → 上抛不被吞。正例——正常 OFD/docx/xlsx（含文本框批注）解析结果逐字节不变；CSV 字节流进 parse_blocks（无 PK 头）不受影响。

### M-07 `.md` 表格正则立方级回溯，冻结整个进程

- **位置**：`deepdoc/parsers/upstream/markdown_parser.py:57,59`（border 表）与 `:69,71`（no_border 表）的 `\|.*?\|.*?\|.*?\n` 同构模式；唯一真实入口 `parsers/text.py:69-75`
- **影响**：管道符 ×N 时不匹配回溯量立方增长（实测 N=800 → 437ms，每翻倍 ×8）；`re` 的 C 层回溯不释放 GIL，`asyncio.to_thread` 隔离失效——几百字节文件可冻结整个进程数秒到数小时。
- **根因**：环 7——vendored 上游正则以 `.`（可匹配管道）作单元格通配，三段惰性量词在管道字符上产生 N×N×N 组合；vendored 代码无本地补丁与上游差异记录机制。
- **方案（vendored 最小本地补丁，LF 保持；已实跑验证）**：
  ```python
  # :57-59（:69-71 同构：\S 后段同理）
  (?:\n|^)
  (?:\|[^\n|]*?\|[^\n|]*?\|[^\n]*+\n)
  (?:\|(?:\s*[:-]+[-| :]*\s*)\|[^\n]*+\n)
  (?:\|[^\n|]*?\|[^\n|]*?\|[^\n]*+\n)+
  ```
  ①管道间段 `.*?` → `[^\n|]*?`：惰性"找最近管道"语义不变，段内不越过管道——消除枚举组合；②行尾段 → `[^\n]*+\n`：占有量词（Python 3.11+）禁止回溯，span 不变；③分隔行内层受界回溯保持不动。**等价性已实跑验证**：18 个构造用例 + 3000×2 次模糊对照，原/新正则 match span 全等（0 mismatch）；恶意输入 n=800：436.72ms → 0.014ms（线性）。`replace_tables_with_rendered_html` 按 match span 拼接文本，span 一致即行为一致。
- **回归测试**：反例——`extract_tables_and_remainder("|"*2000)`（及 `"|-"*1000` 变体）断言 <0.1s 且 tables==[]；正例——既有表格提取用例 + 新增 3/4 列有边表特征化用例（内容逐字节等于输入、拼接文本 span 一致）。

### N-08 未认证请求即可触发超线性的表单解析

- **位置**：依赖层——`backend/uv.lock`：starlette 0.50.0（`request.form()` 对 urlencoded 的 `max_fields` 不生效）+ python-multipart 0.0.21（`;` 分隔符回落扫描超线性）；放大器——`docker/nginx.template.conf` 对 `/api/` 无 `limit_req`、`client_max_body_size` 2100m
- **影响**：不带凭据打任意带表单/文件参数的路由，`;` 分隔 2MB 体占用约 12 秒 CPU（解析先于鉴权，实测全 401）；默认限流 100 次/分钟/IP 挡不住。
- **根因**：环 7——fastapi 0.128.0 元数据约束 `starlette>=0.40.0,<0.51.0`，公告修复版（1.0.1–1.3.1+）全部不满足，单独升 starlette 必然无解；python-multipart 下界 `>=0.0.21` 把修复版（≥0.0.31）挡在外面；nginx 无速率兜底。
- **方案**（**PyPI 现状已解除死锁**：fastapi 最新 0.168.3 要求 `starlette>=1.6.0` 无上界；python-multipart 最新 0.0.37）：
  1. 批次 1（独立先行）：`pyproject.toml:36` → `python-multipart>=0.0.31`，`uv lock --upgrade-package python-multipart && uv sync`。
  2. 批次 2（联动）：`pyproject.toml:12` → `fastapi>=0.168.0`、`:82` → `starlette>=1.6.0`；`uv lock --upgrade-package fastapi --upgrade-package starlette`（sse-starlette 3.4.2 无上界兼容；slowapi/mcp 均无 starlette 约束）。回归点：multipart 上传、urlencoded 登录、SSE、slowapi 限流、OpenAPI schema、`test_error_handler_status_map.py`。
  3. nginx（`http{}` 内 + 两个 `/api/` location）：
     ```nginx
     limit_req_zone $binary_remote_addr zone=api_per_ip:10m rate=10r/s;
     # location /api/ 内：
     limit_req zone=api_per_ip burst=20 nodelay;
     limit_req_status 429;
     ```
     SSE/WS 长连接只计一次请求不受影响；2100m body 上限是视频功能需求，不动。
- **回归测试**：版本地板门禁 `importlib.metadata.version("python-multipart") >= (0,0,31)`（fastapi/starlette 同构）；可选 slow 标记行为用例——`;` 分隔 1MB urlencoded 打登录路由断言 401 且 <1s。

---

## 二、中危（9 条）

### N-04 数据库异常的 SQL 与绑定参数直出响应体

- **位置**：`core/middleware/base_exception_handler.py:288-297`——`error_code = getattr(exc, "code", None)` 鸭子判定；SQLAlchemy DBAPI 异常带**类属性** `code`（`OperationalError='e3q8'`、`IntegrityError='gkpj'`），被误判为业务异常，`str(exc)`（含完整 SQL + 绑定参数）进响应体
- **影响**：任何触发数据库错误的请求向调用方泄露 SQL 结构、绑定参数与内网库信息；与 `:331` 注释"响应体永远不含内部错误详情"矛盾。
- **根因**：环 5——鸭子类型判定。已核实 `BaseAPIError` 子类本就走 `base_api_error_handler` 的精确类注册路径（沿 MRO），鸭子分支现实服务对象只剩误判的第三方异常；门禁 `test_error_handler_status_map.py` 只测状态码解析、不触碰本分支，改动互不影响。
- **方案**：
  ```python
  if isinstance(exc, BaseAPIError):
      error_code = exc.code
      error_message = exc.message
  else:
      error_code = None        # 其余一律走脱敏分支，底层异常文本只进日志
  ```
  `status_code` 解析（`__dict__.get` 优先 + 后缀映射兜底）原样保留。
- **回归测试**（补进 `tests/core/test_global_exception_handler.py`）：正例——`class _FakeDBError(Exception): code = "e3q8"` + message 含 "SELECT" → 500 且 body 为 `INTERNAL_ERROR/"服务器内部错误"`、不含 "SELECT"；反例——`BaseAPIError` 子类（未声明 `http_status_code`）仍按 error_code 后缀映射 404（现有用例保持）。

### N-05 anthropic 流式输出 `stop_reason` 恒为 None

- **位置**：`shared/ai_models/llm/anthropic_llm.py:799-803`——`getattr(final_message(), "stop_reason", None)`，而 `AsyncMessageStream.get_final_message` 是**协程函数**（anthropic 0.95.0 `_messages.py:237` 实测），漏 `await` 拿到协程对象，属性恒 None → 截断语义丢失（`max_tokens` 被兜底成 `stop`）+ `RuntimeWarning`
- **根因**：环 7——SDK 同步/异步版同名方法迁移时漏 await；`getattr` 默认值把"属性不存在"静默化，掩盖了错误。流式路径零测试覆盖（现有测试只覆盖非流式与静态映射表）。
- **方案**：
  ```python
  final = await final_message()
  stop_reason = getattr(final, "stop_reason", None)
  ```
- **回归测试**（新建 `tests/shared/ai_models/test_anthropic_stream_final_message.py`）：正例——桩 `get_final_message = AsyncMock(return_value=SimpleNamespace(stop_reason="max_tokens"))` → 末帧 `finish_reason == "length"` 且无 `RuntimeWarning`；反例——`"end_turn"` → `"stop"`；无 `get_final_message` 属性的桩 → 兜底 `"stop"` 不炸。

### N-07 ES 删除失败被吞掉，"清理失败必须中止"守卫成死代码

- **位置**：`shared/storage/elasticsearch_client.py:397-415` `delete_document_chunks` `except Exception → return 0`；守卫在 `pipeline_steps.py:1316-1327` 与 `document_tasks.py:320-344`，被折叠值永远不触发。已核实 5 个调用方中 2 个"必须中止"（索引前清理、REPROCESS 前清理）、3 个"尽力而为"（均有显式 try/except + warning）
- **影响**：重建索引/重处理时 ES 删除失败 → 新分块照常写入、旧分块残留进检索（错误结果方向）；现有测试没有删除抛错用例，保护路径从未被覆盖。
- **根因**：环 5——适配层把失败折叠成成功值；"索引不存在"与"真失败"两种语义未区分。
- **方案**：适配层区分两态，尽力而为调用方显式捕获（三处已有 try/except，零改动自动从"永不触发"变为真正可观测）：
  ```python
  try:
      result = await self.es_client.delete_by_query(...)
      return result.get("deleted", 0)
  except NotFoundError:
      logger.info("删除文档分块：索引不存在，按无可清理处理", document_id=document_id)
      return 0            # 降级：能力缺失方向
  except Exception as e:
      logger.error("删除文档分块失败", document_id=document_id, error=str(e))
      raise               # 失败原样抛出，守卫依赖真实异常
  ```
  `pipeline_steps.py` 守卫零改动即刻生效；`document_tasks.py` 守卫配套 N-10 修调用形态。

  **复核补强**：①`delete_by_query` 的部分失败经响应内 `result["failures"]` 报告而非异常（conflicts 场景）——try 块内补 `if result.get("failures"): raise RuntimeError(f"delete_by_query 部分失败: {result['failures'][:3]}")`；②N-10 落地时同步修 `document_tasks.py:334-337` 注释——其"失败置 FAILED 可重试"与 `PermanentProcessingError` 终判语义矛盾、且与 pipeline_steps 同类故障（RuntimeError 可自动重试）不一致，推荐改注释为"终判 FAILED，可手动 RETRY"；③ES 9.x 的 `NotFoundError` 已不是 `TransportError` 子类（实测 MRO：NotFoundError → ApiError → Exception），只捕 `NotFoundError` 即可，勿顺手写 TransportError。
- **回归测试**（补进 `test_es_index_delete_before_write.py`）：正例——stub 抛 `NotFoundError` → 管道正常走完索引；反例——stub 抛 `ConnectionError` → `pytest.raises(RuntimeError, match="索引前清理旧分块失败")` 且 bulk 未被调用（计数为 0）。

### H-05 DashScope 探针覆写进程级全局凭据与地址

- **位置**：`shared/ai_models/asr/dashscope_client.py:21-41` `configure_dashscope` 直写模块级 `dashscope.api_key`/`base_http_api_url`（空 key 不写入 → 沿用残留值）；写入点 `connection_testers/asr.py:153`、`engines/document/media/audio/audio_utils.py:1315`、`engines/document/media/ocr/qwen.py:283-288`
- **影响**：arq 同进程下，用户 A 的后台转写可能以用户 B（探针）的 key 计费；任何用户在测试表单填的 `base_url` 永久改写全局端点，后续他人请求带着各自 key 发往该主机。
- **根因**：环 6——进程级全局单例承载每用户凭据。已实测 SDK（dashscope 1.25.19）机制：`Transcription.async_call/wait/fetch` 均有显式 `api_key` 形参；`base_address` 经 `**kwargs` 透传（`api_request_factory.py:44`），仅 None 才回退全局——逐调用传参完全可行，全局写入可整体去除。
- **方案**：
  1. 删除 `configure_dashscope`；`submit_transcription`/`await_transcription`/`await_transcription_async` 增加 `api_key`、`base_url` 形参并透传：
     ```python
     task_response = Transcription.async_call(
         api_key=api_key or None,
         base_address=resolve_dashscope_base_address(base_url), ...)
     ```
     新增地址归一化 helper（沿用现 `configure_dashscope` 的剥离 `/compatible-mode/v1`、补 `/api/v1` 逻辑）：
     ```python
     def resolve_dashscope_base_address(base_url: str | None) -> str | None:
         if not base_url:
             return None
         url = base_url.rstrip("/")
         if url.endswith("/compatible-mode/v1"):
             url = url[: -len("/compatible-mode/v1")]
         return url if url.endswith("/api/v1") else url + "/api/v1"
     ```
  2. 三个写入点删全局写：探针（`asr.py:145-164`）空 key 直接 `raise ValueError("DashScope 协议需要 API Key…")`，随后逐调用传参；`audio_utils.py` 与 `qwen.py:283-288` 改 per-call `api_key`/`base_address`（OCR 的 key 本已逐调用，只有地址改）。
- **回归测试**：正例——monkeypatch `Transcription.async_call` 捕获 kwargs，断言 `api_key`/`base_address` 逐调用出现、`dashscope.api_key` 全程未被赋值（SENTINEL 断言）；`resolve_dashscope_base_address("https://x.com/compatible-mode/v1") == "https://x.com/api/v1"`。反例——探针空 key 抛错；并发交错桩验证两用户转写各带各的 key 无串扰。

### M-04 `PUT /users/{id}` 改密不验证旧密码

- **位置**：`features/user/api/user_routes.py:322-369`（权限仅"本人或管理员"，敏感字段只挡 `{"is_admin","status"}`）；`features/user/services/user_service.py:526-537`（password 直接哈希入库，无旧密校验；对照强路径 `change_password:741` 有 `verify_password_async`）。前端 `UserManageView.vue:685` 的管理员重置**经此通道在用**，必须保留。
- **影响**：持有他人有效 access token（≤30 分钟）即可改其密码并锁出原主人；SMTP 默认未启用，受害者无法自助找回。
- **根因**：同一资源两条写通道强度不一致——自助强路径做凭证确认（验旧密），管理路径只做身份授权；"持 token = 本人意愿"对被劫持会话不成立。
- **方案（选项 A，推荐：非管理员提交 password 必须验 old_password，保留 API 能力）**：
  1. `user_schema.py` `UserUpdate` 增加：`old_password: str | None = Field(None, max_length=128, description="当前密码；非管理员经本接口修改密码时必填")`
  2. `update_user` 签名加 `operator_is_admin: bool = False`；`:526-537` 哈希前插入：
     ```python
     # 复核修正：必须同时豁免 allow_super_admin_reset——startup.py:47-51 的启动期重置只传
     # allow_super_admin_reset=True 不传 operator_is_admin，否则守卫要求 old_password 直接崩
     if not operator_is_admin and not allow_super_admin_reset:
         if not update_data.get("old_password"):
             raise AuthenticationError("修改密码需提供当前密码")
         target = await self.user_repository.get_user_by_id(user_id, use_cache=False)
         if not target or not await verify_password_async(update_data["old_password"], target.password_hash):
             raise AuthenticationError("当前密码错误")
     ```
  3. `user_routes.py:367` 传入 `operator_is_admin=is_admin`；管理员重置他人与启动期 YAML 重置（`allow_super_admin_reset=True`）不受影响。
  - 备选项 B：路由层直接禁止非管理员提交 `password`——更简单但牺牲 self-service API 通用性。
- **回归测试**：正例——非管理员带正确 `old_password` 改密成功；反例——缺/错 `old_password` → 401；不误伤——管理员不带 old_password 重置他人仍成功、只改非密码字段不需要 old_password。文档同步：`frontend/src/api/types.ts` `UpdateUserRequest` 加 `old_password?`。

### M-05 `.env.example` 占位值不被识别，照模板部署即公开全部凭据

- **位置**：`core/security/config_validator.py:38-49`（`INSECURE_SECRET_PATTERNS` 不含模板实际占位）、`:237-257`（`validate_security_config` 恒 `return True`，调用方 `app_factory.py:91` 忽略返回值）、全文无 `encryption_key` 检查；`.env.example:11,15-16,27,28,34`；`features/user/api/startup.py:71-78`（首启以占位密码建管理员，`default.yaml` 默认 `reset_password_if_exists=true` 还会重置已有管理员）；`deploy.sh:69-73`（`.env` 已存在则零检测）
- **影响**：`cp .env.example .env` 后 JWT 密钥/加密密钥/管理员密码/MySQL/MinIO 凭据全是仓库公开值，任何人可伪造 admin token（已实测占位密钥签发的 token 通过真实认证链）。
- **根因**：环 1+10——手写检测清单与模板无机制保持同步（漂移即失效）；校验器被"单一模式只告警不阻断"一刀切，未区分"仓库公开已知值"（必须阻断）与"弱值"（告警即可）；`encryption_key` 完全在检查范围外（与 `ensure_crypto_key` 对空密钥抛错不对称）。
- **方案**：
  1. 占位值单一来源 + 回归测试锚定同步：
     ```python
     TEMPLATE_PLACEHOLDER_VALUES = frozenset({
         "your-mysql-password", "your-minio-access-key", "your-minio-secret-key",
         "your-jwt-secret-key", "your-aes256-encryption-key", "your-admin-password",
     })
     ```
  2. 新增 `_check_encryption_key`（对称 `_check_jwt_secret`）；`_check_admin_password`/`_check_database_config`/`_check_minio_config` 各加占位值判断。
  3. 阻断面收窄为"公开已知值"：`validate_security_config` 仅当 SECRET_KEY/ENCRYPTION_KEY 为空或命中占位值时返回 False（**签名是 `tuple[bool, list[SecurityIssue]]`，写 `return False, issues`**）；`app_factory.py:91` 对 False 抛 `ValueError`（`ensure_crypto_key` 先例，启动期 fail-fast；弱值仍只告警，不扩大阻断面）。**复核修正（硬规则冲突，实施前必须二选一）**：AGENTS.md 明文「启动期安全诊断（弱密钥/占位符/通配 CORS）只告警不阻断」，本步与其正面冲突——(a) 同一变更修订 AGENTS.md + CLAUDE.md 规则文本为"弱值只告警；仓库公开已知值启动阻断"，或 (b) 阻断只放 deploy 期 `ensure_env` grep 与管理员创建守卫，validate 维持只告警；`app_factory.py:88` 的"只告警不阻断"注释随选择同步。
  4. 首启防线：`startup.py` `create_admin_user` 读配置后：
     ```python
     if not pwd or pwd in TEMPLATE_PLACEHOLDER_VALUES:
         raise ValueError("ADMIN_PASSWORD 为空或为模板占位值，拒绝以公开密码创建/重置管理员")
     ```
  5. `deploy.sh`/`deploy.ps1` `ensure_env` 对已存在 `.env` grep 六个占位串，命中报错退出。
- **回归测试**（新建 `tests/core/test_config_placeholder_coverage.py`，防清单再漂移）：正例——读仓库根 `.env.example` 解析全部 `KEY=your-*`，断言逐项产出 CRITICAL 且 SECRET_KEY/ENCRYPTION_KEY 阻断；反例——`secrets.token_urlsafe(32)` 强值不命中、`validate_security_config` 返回 True。

### M-19 rerank 返回空结果绕过降级，检索结果被清空

- **位置**：`shared/ai_models/rerank/cohere_rerank.py:157-183`——缺 `results` 键或为空时静默返回 `[]`；调用方 `engines/rag/retrieval_engine.py:302-345` 的降级只认异常（`:338 except Exception`），空列表被当"重排结果"赋值
- **影响**：rerank 服务异常/漂移时一次本有结果的检索直接返回空，仅 info 日志；违背 `:339` 注释声明的降级契约。缺字段时裸 `KeyError` 不经翻译，连接测试给用户显示英文原文。
- **根因**：环 5——数据面异常被压平成正常空返回值；复核勘误：**rerank 与 embedding 两线均未走 `translate_provider_error` 翻译**，"rerank 全库唯一"不成立（补丁主体不受影响；embedding 线见 L-14）（环 9）。
- **方案**：空结果/缺字段显式抛错交给上游降级；条目解析防裸下标；本地截断兜底：
  ```python
  if not results_data:
      raise ValueError(f"Rerank 服务返回空结果或缺 results 字段（model={self.model}），疑似响应 schema 漂移")
  for item in results_data:
      index, score = item.get("index"), item.get("relevance_score")
      if index is None or score is None:
          raise ValueError(f"Rerank 响应条目缺 index/relevance_score 字段: {item!r}")
      ...
  rerank_results = rerank_results[:top_k]
  ```
  方法体最外层包翻译：`except ModelProviderError: raise` / `except httpx.HTTPError as e: raise translate_provider_error(e, model=self.model) from e` / `except ValueError as e: raise ModelProviderError(str(e), model=self.model) from e`。`rerank()` 既有 `@retry` 只匹配网络异常，翻译后不触发、无相乘问题。
- **回归测试**（追加 `tests/shared/test_rerank_endpoint_detection.py` 的 `_FakeResp` 模式）：正例——桩返回 `{"results": []}` → 抛 `ModelProviderError`，接 retrieval_engine 桩验证 3 条原始结果保留；反例——正常结果超 top_k → 恰返回 top_k 条；阿里云嵌套格式正常解析不回归。

### M-02 通知 WebSocket 建立后不再校验

- **位置**：`features/notification/api/routes.py:122-143`（鉴权仅握手一次，receive 循环 ping→pong 无重校验）；`core/ws/connection_manager.py:17-85`（无按用户断开方法）；11 个 `blacklist_all_user_tokens` 调用点无一触碰 WS
- **影响**：被盗 token 建立的长连接在改密/停用后仍收推送，直到 TCP 断开（nginx `proxy_read_timeout 3600s` + 前端 25s ping 保活）。
- **根因**：环 2——WS 只在握手过认证链，吊销动作没有面向连接注册表的断开原语，两套机制互不感知。
- **方案**：
  1. `connection_manager.py` 新增：
     ```python
     async def disconnect_user(self, user_id: int, close_code: int = 4401) -> int:
         async with self._lock:
             conns = self._connections.pop(user_id, None)
         if not conns:
             return 0
         for websocket in list(conns):
             try:
                 await websocket.close(code=close_code)
             except Exception as e:
                 logger.debug("通知 WS 断开失败（连接或已死）", user_id=user_id, error=str(e))
         return len(conns)
     ```
  2. 吊销事件接线：N-02 的 `revoke_all_user_sessions` 尾部调用 `ws_manager.disconnect_user(user_id)`——11 个调用点一次接线覆盖改密/重置/停用/删除/强制下线全部事件（features→core import 合法）。
  3. ping 时轻量复查（不含 DB 查询，DB 状态由 (2) 主动断开覆盖）：`core/auth/ws_auth.py` 新增 `ws_recheck_blacklists(websocket)`（`ws_extract_token` + `decode_access_token` + `check_auth_blacklists`，失败返回 close code）；`routes.py:132-135` 收到 ping 先复查，非 None 则 `close` 并 break。前端 `notification.ts:53-54` 已按 4401/4403"不重连"处理，语义对齐。
- **回归测试**：`test_ws_connection_manager.py` 追加 disconnect_user 正反用例（全部断开/他人不受影响/未注册返回 0）；`test_ws_auth.py` 追加复查用例（拉黑/过期 → 4401，有效 → None）；routes 层 ping 复查 stub 用例。

### M-08 PDF 逐页渲染没有应用级上限

- **位置**：`engines/document/media/ocr/qwen.py:102-128` `render_pdf_page_images`——`page.get_pixmap(dpi=dpi)` 前无按页几何钳制，全部页图同时驻留列表；两条调用线（OCR 300dpi `connector.py:164`、VLM 144dpi `document_pipeline.py:1791`）共享该函数
- **影响**：几百字节 PDF（超大 MediaBox）即可让进程 OOM（实测 132MP 单页 → 860MB；8000pt@144dpi 1.2s 内 >1.5GB）；前提是 KB 策略为 `vlm`/`external_ocr`（非默认）。
- **根因**：环 4——渲染接口只有"精度"（dpi）参数没有"预算"（像素总量），两个调用方各选 dpi，无人按 `page.rect` 折算像素数。
- **方案**（判据第一性原理：`像素总量 = dpi²·(w_pt·h_pt)/72²` → `dpi_cap = 72·√(budget/(w·h))`；按实测 RSS≈6MB/百万像素折算；上限配置化，engines 经宿主注入不读 setting）：
  1. `qwen.py` 新增 `_clamped_render_dpi(page, dpi, max_page_pixels)`（面积 cap + MuPDF 单边 23040px cap 取 min）与流式生成器 `iter_render_pdf_page_images`（渲染一页→产出→释放）；列表版保留并加页图总量上限（默认 512MB，超限抛 `OcrFileInvalidError` 拒收）：
     ```python
     DEFAULT_MAX_PAGE_PIXELS = 40_000_000   # ≈ A2@300dpi 不降档；单页峰值 ≈240MB
     ```
  2. `connector.py` 改逐页拉取（`OcrRoute`/`OcrEngineConfig` 加 `max_page_pixels` 字段，`resolve_route` 透传）；
  3. `document_pipeline.py:1790-1807` 改流式渲染 + `_upload_vlm_page_images` 逐页上传释放（返回页数供日志与 truth_texts 对账）；
  4. 配置暴露：`config.py` `OcrConfig` 加 `render_max_page_pixels: int = 40_000_000` → `loader.py` → `default.example`：
     ```yaml
     # 单页渲染像素预算（防 OOM：按页面几何折算 dpi 上限）；0 = 不限（不推荐）
     render_max_page_pixels: 40000000
     ```
- **回归测试**：反例——fitz 构造 MediaBox 8000pt 页，断言产出像素 ≤ 预算且 DPI 被钳制；多巨页走列表版 → 拒收；正例——A4@300 不被钳制（尺寸等于等效像素）；既有 connector/pipeline 渲染 mock 用例继续通过。

---

## 三、低危（24 条）

### N-09 强制改密门禁豁免判断用 `request.url.path`

- **位置**：`core/auth/dependencies.py:46`。已实测锚定：starlette 0.50.0 的 `URL(scope=...)` 把 Host 头**原样内插**为 netloc——伪造 `Host: localhost/users/me` 使 `request.url.path` 解析回 `/users/me/api/v1/...`，剥前缀失败但 `startswith("/users/me/")` 命中豁免 → 强制改密账号 403 变 200。
- **根因**：依赖了错误的请求属性——`request.url` 是由 Host 头拼装的"展示值"，事实源应是路由实际匹配用的 `request.scope["path"]`。前提是后端可绕过 nginx 直连（本地调试/容器内/绕代理部署）。
- **方案**：`dependencies.py:46` 改 `path = request.scope["path"]`，其余匹配逻辑不动。
- **回归测试**（`test_auth_security_fixes.py` 追加）：正例——伪造 Host 请求非豁免端点 → 仍 403；反例——正常 Host 访问豁免端点 `GET /api/v1/users/me` → 200、非强制改密用户正常放行。

### N-10 `PermanentProcessingError` 调用形态错误（TypeError）

- **位置**：`features/knowledge_space/tasks/document_tasks.py:342-344` 只传一个位置参数；构造函数（`features/knowledge_space/exceptions.py:321`）要求 `document_id` 与 `error_message` 两个 → 本应抛"永久错误"变成 `TypeError` 落入通用重试分支。全仓确认仅此一处错误形态（其余 5 处全部关键字传参）。
- **根因**：调用形态无静态检查（异常构造不走类型门禁）；该分支当前被 N-07 挡住不可达——**N-07 修复瞬间激活，两处必须同 commit**，否则永久错误被白烧 max_tries-1 次重试。
- **方案**：
  ```python
  raise PermanentProcessingError(
      document_id=document_id,
      error_message=f"重处理前清理旧 ES 分块失败: {cleanup_err}",
  ) from cleanup_err
  ```
- **回归测试**（与 N-07 合并）：REPROCESS + ES 删除 stub 抛 `ConnectionError` → 断言抛出的是 `PermanentProcessingError`（非 `TypeError`）且 `exc.document_id` 正确；对照——ES 删除正常返回 → 管道继续（既有 `test_worker_reset_branches.py` 覆盖）。

### N-11 chunk 加载失败刷新可被 `//evil.example` 带到外部站点

- **位置**：`frontend/src/router/index.ts:329` `location.replace(to.fullPath)`；redirect 源头 `LoginView.vue:99-101`（全仓唯一 `route.query.redirect` 消费点）与 `guards.ts:31,48`（任意 fullPath 写入 redirect）
- **影响**：发版窗口内 chunk 404 时，`//evil.example` 形态的 redirect 经协议相对 URL 外跳。触发依赖发版时机，攻击者无法主动制造。
- **根因**：环 8——redirect 无白名单 + `push`（站内解析）与 `replace`（外跳）对 `//host` 语义缝隙。
- **方案**：新建 `frontend/src/utils/internalPath.ts` 全站单一守卫（`\` 在 WHATWG URL 解析中与 `/` 等价，一并拒绝）：
  ```ts
  export function isSafeInternalPath(target: unknown): target is string {
    return typeof target === 'string' && /^\/(?!\/)/.test(target) && !target.includes('\\')
  }
  ```
  两处接入：`LoginView.vue` redirect 不安全时回落 `'/home/spaces'`；`router/index.ts:329` `location.replace(isSafeInternalPath(to.fullPath) ? to.fullPath : '/')`。
- **回归测试**（`src/utils/__tests__/internalPath.test.ts`）：`'/home/spaces?x=1'` → true；`'//evil.example'`、`'/\\evil.example'`、`'https://…'`、`'javascript:…'`、非字符串 → false。

### N-12 三处 `except Exception: pass` 静默

- **位置**：`user_service.py:186-187,204-207`（找回密码链路——含外层连 DB 故障也吞）；`features/user/api/startup.py:382-385`（迁移 DDL 失败仍打印"迁移完成"）；`core/database/database.py:157-162`（commit 失败静默，且**吞 `CancelledError`** 破坏取消契约）
- **根因**：环 5——"不向用户暴露"被错误实现成"不记录"；`database.py` 把"客户端断开（无需补救）"与"数据没写进去（必须让调用方知道）"两种后果不同的事件用同一 except 归零。
- **方案**：防枚举语义保留（对外静默），对内补 warning 日志：三处改 `except Exception as e: logger.warning("…（对用户静默，防枚举）", error=…)`（忘记密码外层日志不带 email，防加重枚举侧信息）；DDL 处 warning 注明"不阻断启动、下次重试"（既有设计保留）。`database.py` 拆分异常：
  ```python
  try:
      await session.commit()
  except asyncio.CancelledError:
      raise                      # 取消语义必须传播
  except InterfaceError:
      logger.error("数据库 commit 失败（连接断开），本次事务未提交")
      raise                      # 失败方向安全：不得静默假装成功
  ```
  同步更新 `get_db_session` docstring（现注释写"需静默处理"，与代码矛盾）。
**复核边界标注**：HTTP 侧 FastAPI 依赖 teardown 在响应发送之后执行，`get_db_session` 上抛改变不了已发出的 200——本修复对 arq 后台任务完全闭合失败方向，对 HTTP 请求是把静默数据丢失变成有日志的数据丢失（彻底闭合需 handler 内显式 commit 契约，另行立项）。

- **回归测试**：user_service——注入抛错邮件 stub → 不抛且 caplog 有 warning；database——mock commit 抛 `InterfaceError` → 上抛、抛 `CancelledError` → 上抛（补一条：commit 期间到达 `CancelledError` → 上抛且不落 error 日志，锁死取消契约）；正常 commit 无异常无 error 日志。

### N-13 `_es_source_in_index` 捕获一切返回 False，ES 故障产生高置信度错误归因

- **位置**：`features/evaluation/services/attribution_analyzer.py:299-321`；**更深的折叠层**：ES 侧 `chunk_exists`（`elasticsearch_client.py:417-436`）自己 `except → False`（唯一调用方就是本函数），只改归因层不够
- **影响**：ES 一旦故障，评测归因给出高置信度 `index_sync_missing` 错误结论并进入运营待办。
- **根因**：环 5——三态信息（在/不在/查询失败）在存储层与消费层被双重折叠为两态布尔。
- **复核修正（必改）**：`_es_source_in_index` 有**两条探测路径**——数字来源走 `get_document_chunks`（`elasticsearch_client.py:523-526`，同样 `except → total=0`），只修 `chunk_exists` 修不掉核心危害（文档 ID 是评测主形态）。补归因专用抛错探针：`async def count_document_chunks(space_id, document_id) -> int`（count 查询；`NotFoundError → 0` 确认不在索引、其余异常原样抛出；不动 `get_document_chunks`——它有分页 UI 等降级型消费方），`_es_source_in_index` 数字分支改用它；回归测试 stub 两条路径都要覆盖（数字来源抛 `ConnectionError` 与 chunk_id 来源各一条）。
- **方案**：`chunk_exists` 改为 `NotFoundError → False` 降级、其余抛出（与 N-07 同款）；归因层三态 `bool | None`（`None`=探测失败），`_diagnose_pipeline` 加 `es_probe` 形参——仅"全部 COMPLETED → index_sync_missing"分支加门卫：`es_probe is None → return None`（不判 P4）；S1 兜底 evidence 在 None 时改为"索引直查不可用（ES 查询失败），暂不判定"。不新增归因类别（避免波及运营待办词表）。
- **回归测试**（`test_retrieval_failure_diagnosis.py` 的 `_FakeEsClient` 模式）：正例——ES stub 全抛 `ConnectionError` → COMPLETED 任务也不给 `index_sync_missing`；反例——probe=False + COMPLETED 仍给 P4（现状不误伤）、probe=True → `embedding_gap`。

### H-03 access token 拼进 `<video>` 的 `?token=`，进 nginx 访问日志

- **位置**：`frontend/src/api/knowledge/document.ts:280-285`；消费方 3 处（`DocumentOriginalPreview.vue:243-248`、`SearchView.vue:616-617`、`GlobalSearchView.vue:338-339`）；后端 `document_routes.py:897-975` stream 端点接受 query token；`docker/nginx.template.conf:41` combined 日志记录完整请求行
- **影响**：30 分钟全效 access token 进容器访问日志，有效期内可调任意 API（refresh token 放 URL 会被拒，不进浏览器历史/Referer）。
- **根因**：环 8——媒体标签"URL 携带凭证"的通行需求被满足成了"30 分钟全效 token 进 URL"，缺作用域收窄的中间凭证；前端单侧无法修复（`<video>` 子请求带不了 Authorization 头是硬约束）。
- **方案（三层，(1)+(2) 主修复、(3) 可先行）**：
  1. 后端新增 `POST /…/documents/{id}/playback-ticket`（`Depends(get_current_user)` 头鉴权 + 空间成员/KB 访问校验 + 视频类型），签发 `secrets.token_urlsafe(32)`，Redis `playback_ticket:{ticket} = "{user_id}:{document_id}"` TTL 120s。stream 端点优先解析 `?ticket=`（校验绑定 document_id 一致），无票据回落 `?token=`（过渡兼容）。**票据 TTL 内可复用**——`<video>` 拖进度条会发多次 Range 子请求，严格一次性会把 seek 全挂；即便如此暴露面已从"30 分钟全效 token"缩到"≤2 分钟、绑定单文档、仅限 stream 端点"。
  2. 前端 `getVideoStreamUrl` 改 async：先 `request.post` 取票据再拼 URL（`api/types.ts` 加 `PlaybackTicketResponse`）；三个消费方改异步装载，失败置 `videoLoadFailed` 提示（audio 侧 `getAudioClipBlobUrl` 走 blob + 头鉴权，不受影响）。
  3. nginx 日志掩码（纵深防御，可独立先行）：`map $request_uri $masked_request_uri` 对 stream 端点的 `token=` 参数掩码 + 自定义 `log_format main_masked`。
- **回归测试**：前端 mock `request.post` 断言产出含 `?ticket=` 不含 `token=`；反例——audio 分支继续走 blob 不受影响；票据请求失败 → `videoLoadFailed=true` 有提示。

### H-06 `generate_text`/`generate_text_stream` 裸调 SDK 不经异常翻译

- **位置**：`shared/ai_models/llm/anthropic_llm.py:401,472`；同文件其余四个发起 SDK 调用的方法均包了翻译，仅这两个最老的基座方法漏网（环 9——翻译层逐方法手工包裹）。
- **影响**：调用方拿到英文 SDK 原文（如 Wiki 生成失败文案）。**复核修正**："无功能损失"不成立——`generate_text` 是问生成/wiki/检索改写等生产路径入口（engines/question_generation、wiki_ingest_service、search_service、video_narrative、vlm_utils），anthropic 协议下额度错误保持原始 SDK 异常，`document_tasks.py:647` 的额度终判被旁路照常重试（与 L-16 同型后果，范围限 anthropic 线）。
- **方案**：对齐同文件 `generate_with_tools:533-537` 范式（warning + translate + `from e` 保因链）：
  ```python
  try:
      response = await self.client.messages.create(**kwargs)
  except Exception as e:
      logger.warning("Anthropic 文本生成请求失败", model=self.model, error=str(e)[:200])
      raise translate_provider_error(e, model=self.model) from e
  ```
  （`generate_text_stream` 是 async generator：`except Exception` 不会吞 `GeneratorExit`（BaseException），整块包裹安全。）
- **回归测试**：正例——桩 create 抛 403 文案 → `ModelProviderError` 且含中文"无权访问"；流式桩抛 429 → `ModelRateLimitError`；反例——正常返回与现有空 text 告警路径不回归。

### L-04 数据库连接 ssl 默认 False 且模板未暴露开关

- **位置**：`core/database/database.py:77-79`（读取点已有）、`setting/yaml_config/config.py:196`（字段已有）、两个 example 模板均未暴露。
- **影响**：后端→MySQL 流量（含口令）默认明文；跨主机部署只能手改 YAML。
- **根因**：环 4——配置模板缺旋钮（字段与消费点都在，唯独模板没暴露）；compose 内置 mysql 内网互通，默认 False 本身是合理值。
- **方案**：`default.example` database 段加 `ssl: "${DB_SSL:false}"`（loader 已有 `${VAR:default}` → bool 归一）；`.env.example` MySQL 段加注释化 `#DB_SSL=false`；部署文档同步一行。
- **回归测试**：loader 归一测试——模板写占位符、env 未设 → `ssl is False`；env `DB_SSL=true` → True（正反两用例，验证占位符→bool 归一不被引号破坏）。

### L-05 管理员密码为 None 时 create_app 抛 AttributeError

- **位置**：`core/security/config_validator.py:138`——`password.lower()`（`:153` `len`、`:163` 正则同命中）；`AdminConfig.password` dataclass 默认 "" 但 YAML `${ADMIN_PASSWORD}` 在 env 缺失时可解析为 None。
- **影响**：不带 `.env` 启动即崩且报错误导，其后安全诊断全部跳过。
- **根因**：校验器对配置缺省形态没有归一化（类型假设漂移）；同文件 `_check_jwt_secret:101-112` 已有空值分支先例。
- **方案**：`password = config.admin.password or ""`，空值显式落 CRITICAL「管理员密码未配置」并短路（与 JWT 分支对称；M-05 落地后该项随阻断逻辑生效）。
- **回归测试**：正例——`admin.password=None` → 不抛、产出 CRITICAL；反例——正常强密码 → 无 CRITICAL、复杂度检查照常运行。

### L-07 登录限流只按 IP，无账户维度失败计数

- **位置**：`core/middleware/rate_limit.py:49-61,210-213`（slowapi 键只有 IP/user_id）；登录路由仅 `RateLimits.LOGIN = "5/minute"`。
- **影响**：多 IP 可对同一账户低速持续爆破（经 nginx 来源 IP 不可伪造，缺口确在账户维度）。
- **根因**：限流维度模型缺"目标账户"轴——slowapi 键函数只有请求侧维度，爆破恰以账户为中心聚合。
- **方案**：新建 `core/auth/login_throttle.py`（INCR + 首次 EXPIRE 窗口；键 `username.strip().lower()` 归一化防大小写变体；Redis 故障 fail-open 告警放行——与 slowapi 的 in_memory_fallback 降级语义一致，避免 Redis 故障演变成全站无法登录，IP 限流仍在）：
  ```python
  async def is_login_throttled(username: str) -> bool: ...
  async def register_login_failure(username: str) -> int: ...
  async def clear_login_failures(username: str) -> None: ...
  ```
  配置：`SecurityConfig` 加 `login_fail_limit: int = 5`、`login_fail_window_seconds: int = 900`，`default.example` + `.env.example` 暴露。接线在 service（业务逻辑不进路由）：`login_user` 先查节流、`AuthenticationError` 时计数、成功清零（复用已注册 401 异常）。
- **回归测试**：正例——同用户名连续 5 次失败后正确密码也 401；不同用户名不受影响；反例——窗口内 2 次失败 <阈值 → 登录成功且清零；Redis stub 抛错 → 放行不阻断。

### L-08 上游错误原文截断拼进 message 并经网关直出

- **位置**：`shared/ai_models/errors.py:175,183,191`（`"…。服务商返回：{≤300 字符原文}"`）；出口 `features/agent_api/services/openai_gateway_service.py:55-62` 把 `exc.message` 原样放进 OpenAI 错误信封。
- **影响**：上游端点地址、trace_id 等内部细节泄露给持 API key 的外部调用方（"完整 key 泄露"不成立——截断 300 + 服务商自身脱敏）。内部消费方（连接测试 UI、任务失败详情）需要原文定位，**不能全局删拼接**，只在对外网关出口收口。
- **根因**：异常对象把"面向人的消息"与"排障原始证据"压进单一 `message` 字段，出口层没有内外受众的裁剪点。
- **方案**：`ModelProviderError.__init__` 加 `human_message: str | None = None`（None 时回退 message——内部直构实例默认完整可见）；`translate_provider_error` 构造时传 `human_message=human`（额度分支传固定中文文案）；网关信封改 `"message": exc.human_message`；流式 `:421-425` 分支补 warning 日志（原文进日志）。**复核修正**：`ModelRateLimitError`/`ModelQuotaError` 子类构造器不接受该形参——translate 的 429/额度分支改为**构造后补属性**（`err = ModelQuotaError(...); err.human_message = 固定文案; return err`），不动子类签名；`__init__` 内 `self.human_message = message if human_message is None else human_message` 保证直构实例有属性。
- **回归测试**：正例——含 endpoint/trace_id 的 403 → `human_message` 不含内部细节且含"无权访问"，网关信封同断言；反例——直构实例（human_message=None）回退完整 message，连接测试路径拿到的仍是含原文的完整消息（现有测试不回归）。

### L-10 额度判定纯子串匹配误判，文档任务首次失败即终判

- **位置**：`shared/ai_models/errors.py:123-151` `_is_quota_error` 单子串命中即定型（`insufficient` 命中权限类 403、`balance` 命中瞬时 400 限流、回显提示词误中）；终判消费点 `document_tasks.py:647`（`ModelQuotaError` 跳过全部重试）。
- **影响**：用户被告知"请充值"；本可重试的错误被首次终判；网关返回 `insufficient_quota`。
- **根因**：错误分类判据粒度过粗——词面在不同错误类别间碰撞无第二维校验，且分类结果被下游绑定为"永久错误"放大误判代价。
- **方案**：「计费名词 × 状态动词共现」第一性判据 + 强复合词直判（4xx 除 404 的门与 429 先行分支保留；厂商样例只作验证不作判据来源）：
  ```python
  _QUOTA_STRONG_PATTERNS = ("arrearage", "欠费", "余额不足", "免费额度")
  _QUOTA_BILLING_NOUNS = ("quota", "balance", "credit", "额度", "余额", "配额")
  _QUOTA_BILLING_STATES = ("insufficient", "exhausted", "exceeded", "depleted",
                           "used up", "run out", "top up", "recharge", "free tier",
                           "不足", "耗尽", "超限", "用尽", "充值")
  # 强词命中，或名词与状态词同时命中，才判额度错误
  ```
  现有五个正例（Arrearage/FreeTierOnly/insufficient balance/out of credit/账户已欠费）全部保持为真；`insufficient permissions`（无名词）、`invalid balance format`（无状态词）不再误判。保守方向安全：真额度错误漏判的代价是归为普通 `ModelProviderError`，远好于反向误判终判。
- **回归测试**（`test_quota_error_classification.py` 追加反例组）：上述 403/400/回显三例判 `ModelProviderError` 而非 `ModelQuotaError`；任务桩断言后者不再首败终判（重试分支被走到）。

### L-13 ASR OpenAI 探针除 401/403/5xx 外一律判成功

- **位置**：`shared/ai_models/connection_testers/asr.py:137-143`。ASR 保存时不验证、探针是唯一闸门；404（模型名/路径错）与 429 也判"连接成功"，到音视频解析才暴露。400 放行有依据（静音探测的已知副作用，注释写明），404/429 放行无依据。
- **根因**：环 9——"服务可达"与"配置可用"两层语义被压平成一层，与同模块 dashscope 分支、LLM 探针行为不一致。
- **方案**：补 404（"请检查模型名拼写与 Base URL"）、429（"触发限流"）两个失败分支，注释改写为"仅 2xx 与 400 视为可达"（复核补：注释同步范围含模块 docstring `asr.py:3`——那里也写着"2xx/4xx 均视为服务可达"）。
- **回归测试**（新建 `tests/shared/ai_models/test_asr_connection_probe.py`）：正例——200 与 400 不抛；反例——404/429 抛 `ValueError` 且消息含状态码；401/403/500 现有行为不回归。

### L-14 ollama embedding 不校验返回；两线 `batch_size` 语义不一致

- **位置**：`shared/ai_models/embedding/ollama_embedding.py:119`（`result.get("embeddings", [])` 后无校验）、`:143-144`（单条裸 `embeddings[0]` → IndexError）、`:146-147`（`batch_size: int = 20` 非 Optional，显式传 None 抛 TypeError；openai 线 None 回退构造器默认）。
- **影响**：批量返回空/数量漂移时整篇文档分块缺向量入库且无告警；配置显式填 null 会崩。
- **根因**：环 4/9——httpx 裸调后信任响应形状；同一基类接口两线签名语义漂移。
- **方案**：`_embed` 收口处加数量校验（判据：Ollama `/api/embed` 按输入列表逐条返回，`len(embeddings) == len(texts)`）：
  ```python
  if len(embeddings) != len(texts):
      raise ValueError(f"Ollama Embedding 返回数量与输入不符: 输入 {len(texts)} 条, 返回 {len(embeddings)} 条")
  ```
  构造器补 `batch_size: int = 20`，方法签名改 `int | None = None` 回退构造器值（本就是基类抽象方法契约 `base_model.py:500-508` 的形状——修复性质是履行接口；与 openai 线签名形状一致，构造器默认值仍不同 20 vs 32，行为保持）。

  **复核修正（必改，openai 线同孔）**：`embedding/openai_compatible.py:356-359` `_generate_batch` 对 `data: []` 同样**静默返回 `[]`**、`:231` 单条裸 `data[0]`；"SDK 抛 ValueError"只在响应缺字段（ValidationError）时成立，schema 合法的空数组两线同样静默。同提交在 `_generate_batch` 加同款数量校验：`len(batch_embeddings) != len(batch_texts) → ValueError`，正反用例与 ollama 线同款（桩 `embeddings.create` 返回 `data=[]`）。
- **回归测试**（桩 `AsyncClient.post`）：正例——N=N 通过、`batch_size=None` 用构造器默认不抛 TypeError；反例——空数组 → `ValueError`（不再 IndexError）、少 1 条 → 显式报错（不再静默 []）。

### L-16 `enable_thinking` 受限后的第二次调用写在 except 块里，不翻译不记日志

- **位置**：`shared/ai_models/llm/openai_compatible.py:397-410`——自适应重试分支的重试调用裸调；`:429-439` else 分支（翻译路径）对这条支路不生效。
- **影响**：业务侧拿到英文 SDK 原文；文档 worker 的额度归类被旁路（首败终判变照常重试）。网关路径不经过这里。
- **根因**：环 9——后加的兜底路径未纳入与主路径相同的 try/except 收口。
- **方案**：包住重试调用，对齐同函数 else 分支范式：
  ```python
  try:
      response = await self.client.chat.completions.create(**kwargs)
  except Exception as e2:
      logger.warning("强制 thinking 自适应重试失败", model=self.model, error=str(e2)[:200])
      raise translate_provider_error(e2, model=self.model) from e2
  ```
- **回归测试**（`test_unified_thinking_and_passthrough.py` 追加）：正例——第一次 400 限 thinking、第二次成功 → 正常返回（现有自适应用例不回归）；反例——第二次抛 429 → `ModelRateLimitError`（不再原始 SDK 异常）且日志含"自适应重试失败"。

### M-11 `extra_config` 无校验，`"timeout": null` 直达 httpx 变无限超时

- **位置**：`features/user/services/model_config_service.py:649-651`（`:733-735` vlm 工厂同款）——`dict.get("timeout", 120)` 在**键存在但值为 None** 时返回 None（默认值不生效）→ `httpx.Timeout(None)` 读/写/池全无限（仅连接 10s）；`base_model.py:87`。schema `model_config_schema.py:119-132` 对 `extra_config` 自由字典零数值校验；"测试连接"不读 extra_config 测不出。
- **根因**：环 4——schema 边界缺数值约束；`None` 与"键缺失"在 `.get` 语义下分道扬镳。
- **方案（双层：schema 第一道闸 + service 读取点防御）**：
  1. `_CredentialGuards` mixin 加 validator（三个带 extra_config 的请求模型自动接入，与 `_guard_declared_enum_values` 同机制）：
     ```python
     _EXTRA_CONFIG_RANGES = {"timeout": (1, 3600), "max_retries": (0, 10), "max_concurrent": (1, 100)}
     # bool 与非数值显式报错；越界报错（max_retries=0 合法表示禁用重试）
     ```
  2. service 读取点抽 `_bounded_knob(value, default, lo, hi)` helper（None/非法类型/越界回落默认）——**复核修正：读取点实为 5 处**（`:649-651` llm、`:733-735` vlm_image、`:751-753` vlm_video、`:784-786` embedding 默认 60、`:871-873` rerank 默认 30），5 处全部同改（default 按线传入）；只改两处会留下 embedding/rerank 两线 timeout=None。
- **回归测试**：正例——`{"timeout": 300, "max_concurrent": 8}`、`{"max_retries": 0}` 通过；反例——`{"timeout": None}`/`{"timeout": 0}`/`{"max_concurrent": 0}`/`{"timeout": True}` 全部 `ValidationError`；service 直喂 `{"timeout": None}` → 构造出的客户端 `timeout == 120`。

### M-12 `"max_concurrent": 0` → `asyncio.Semaphore(0)` 永久挂起

- **位置**：`shared/ai_models/base_model.py:203-207`（BaseLLM；BaseEmbedding `:480-484`、BaseRerank `:558-562` 同构）；六条客户端线首步 `async with self._get_semaphore()`，计数 0 永久等待、零请求零日志。openai 线另有 `max_connections=max_concurrent*2` 同样致命——兜底要在赋值处统一做。
- **根因**：环 4——构造层对"信号量合法域是正整数"缺不变量兜底（M-11 的 schema validator 是第一道闸，此处第二道）。
- **方案**：模块级 helper + 三个 `__init__` 统一：
  ```python
  def _sanitize_max_concurrent(value: int | None) -> int:
      return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else 1
  self._max_concurrent = _sanitize_max_concurrent(max_concurrent)
  ```
- **复核修正（必改）**：两处 `max_connections = max_concurrent * 2` 用的是子类构造器的**原始局部参数**而非兜底后的实例字段——`llm/openai_compatible.py:141` 与 `embedding/openai_compatible.py:174`。`max_concurrent=0` 时 Semaphore 兜到 1，但该请求永远等不到连接槽（`Limits(max_connections=0)`），挂起依旧；两处须改用 `self._max_concurrent * 2`（`super().__init__` 之后取兜底值），并补 `max_connections >= 2` 断言。
- **回归测试**（新建 `tests/shared/ai_models/test_base_model_invariants.py`）：正例——`max_concurrent=8` → semaphore._value == 8；反例——`0`/`-3` → `_value == 1` 且 `async with` 能正常进出（不挂起）。

### M-13 8 处 `stop_after_attempt(3)` 写死，`self.max_retries` 只赋值不读取

- **位置**：8 处装饰器（openai_compatible `:339,:724`、ollama_llm `:125`、embedding/openai `:205,:338`、ollama_embedding `:90`、cohere_rerank `:105`、anthropic `:336`——后者随 X4 删除）；`max_retries` 仅在 `base_model.py:193/459/546` 赋值、全库无读取点。
- **影响**：用户设 0 仍重试 3 次、设 10 无效；anthropic 线经 SDK 生效但语义差一（SDK `max_retries=3` = 总尝试 4 次，tenacity `stop_after_attempt(3)` = 总尝试 3 次）。
- **根因**：环 7——tenacity 装饰器在 import 期构建，字面量 3 与运行期构造注入的实例字段从未建立联系。
- **方案**：`base_model.py` 加共享 stop 条件（语义统一为"max_retries = 重试次数（不含首次），总尝试 N+1"，与 SDK 对齐消除差一；经 `retry_state.args[0]` 取 self）：
  ```python
  class InstanceRetryStop:
      def __call__(self, retry_state) -> bool:
          self_ = retry_state.args[0] if retry_state.args else None
          mr = getattr(self_, "max_retries", 0)
          if isinstance(mr, bool) or not isinstance(mr, int) or mr < 0:
              mr = 0
          return retry_state.attempt_number >= mr + 1   # tenacity 9.x 实测：mr=0→1 次、mr=3→4 次；原 > mr+1 是差一（多试一次）
  ```
  7 处 `stop=stop_after_attempt(3),` → `stop=InstanceRetryStop(),`。
- **回归测试**：正例——`max_retries=5` 恒抛网络异常 → 恰 6 次调用；反例——`max_retries=0` → 恰 1 次；anthropic 线（X4 后）由 SDK 桩断言同配置同总尝试数。

### M-14 探针回退序列未尝试"流式 + thinking"组合

- **位置**：`shared/ai_models/connection_testers/llm.py:108-131` `probe_with_ladder`——回退是单层的（thinking 错误 → 非流式+thinking；stream 错误 → 流式无 thinking），二维联合约束（服务商要求流式**且**thinking）没有落点，把用户引向错误配置方向。
- **根因**：环 9——quirks 单维声明 + reactive 回退只按单特征回退一维。
- **方案**：新增最末档组合探针 `_probe_stream_with_thinking`（`generate_text_stream` 签名已有 `enable_thinking` 形参，透传即可），两层回退各失败后按对方特征进入组合档；组合档异常直接翻译抛出不再回退（防循环）。与 M-15 联动：带 thinking 的回退一律用 `_PROBE_THINKING_MAX_TOKENS = 2048`（512 + thinking 会造违约请求体）。
- **回归测试**：正例——调用序列实录断言：`[{}, {enable_thinking:True}, {stream+enable_thinking:True}]` 三档被依次尝试；反例——普通 403 两档回退都不触达流式（现有断言保留）；组合档失败 → 中文翻译异常、无无限回退。

### M-15 `budget_tokens` 下限与 `max_tokens ≤ 1024` 组合违约

- **位置**：`shared/ai_models/llm/anthropic_llm.py:313` `budget_tokens = max(1024, int(max_tokens * ratio))`——Anthropic 硬约束 `budget_tokens ≥ 1024` 且 `< max_tokens`，`max_tokens ≤ 1024` 时两约束不可能同时成立；探针 `_PROBE_MAX_TOKENS = 512` + thinking 必造违约请求体。
- **根因**：环 4——组装层只保证下限、未校验与 `max_tokens` 的上界关系；1024 下限与小预算调用方的组合无人对账。
- **方案**：`_resolve_thinking_value` 在 `if not value` 之后插入（返回 None 已有"省略字段"既定语义，零新增语义；失败方向安全——能力缺失优于违约 400）：
  ```python
  if max_tokens <= 1024:
      logger.debug("max_tokens 不足以容纳 thinking 最小预算（1024），本次请求省略 thinking", ...)
      return None
  ```
  探针侧：`connection_testers/llm.py` 新增 `_PROBE_THINKING_MAX_TOKENS = 2048`（budget=1024 合规且留正文空间），`probe_with_ladder` 的 force_thinking 直探与 thinking 回退两处 `max_tokens` 改用之；普通探针 512 保持（省钱）。
- **回归测试**：正例——`_resolve_thinking_value(True, False, 2048)` → `{"budget_tokens": 1024}`；探针桩断言 thinking 调用 `max_tokens == 2048`；反例——`(True, False, 512) is None`；`(None, False, 4096) is None`（既有省略语义不回归）。

### M-20 `cache_signature` 不含 think/num_ctx 导致改写缓存串键

- **位置**：`shared/ai_models/base_model.py:199-201`——签名仅 `base_url|model|json(extra)`；quirks 中真正改变输出分布的 `think`/`num_ctx`/`thinking_budget_ratio` 不在内；消费点 `search_service.py:322` 查询改写缓存 TTL 600s。
- **影响**：同一 base_url+model 的配置行改 extra_config（如 `think: false → true`）后，600 秒内命中旧 quirks 生成的改写缓存（不落库、不报错）。
- **根因**：环 4——缓存签名的选取标准是"影响输出的构造级配置"，机制（`_cache_sig_extra`）存在但字段没注入。
- **方案**（`getattr(self, "quirks", None)` duck-typing 避免 base_model→llm 撞环，同 `resolve_capabilities` 先例；只注入影响输出分布的三个字段——`stream_only`/`use_max_completion_tokens`/`supports_*` 等不影响输出，不进签名，避免稀释缓存命中）：
  ```python
  quirks = getattr(self, "quirks", None)
  sig_extra = dict(self._cache_sig_extra)
  if quirks is not None:
      for name in ("think", "num_ctx", "thinking_budget_ratio"):
          value = getattr(quirks, name, None)
          if value is not None:
              sig_extra[f"quirks.{name}"] = value
  return client_cache_signature(self.base_url, self.model, sig_extra)
  ```
  （BaseEmbedding 无 quirks 属性 → getattr 得 None，零行为变化、存量向量缓存键不失效。）
- **回归测试**（新建 `test_cache_signature_quirks.py`）：正例——`think=False` vs `think=None` 签名不同、`num_ctx=4096` vs 默认不同；反例——只改 `supports_tools`/`auth_type` → 签名相同；无 quirks 的 embedding 签名与修复前一致。

### M-21 普通上传 `JSON.parse` 无兜底，按钮永久转圈

- **位置**：`frontend/src/api/index.ts:348-352`（`upload` 的 `xhr.onload` 内 `JSON.parse` 裸调 → Promise 永不 settle）；对照分片路径 `:461-470`（`uploadChunked` 有 try/catch）。
- **根因**：环 8——同文件双实现防护漂移，无单一解析出处。
- **方案**：对齐分片路径兜底：
  ```ts
  let payload: unknown
  try {
    payload = isJson && responseText ? JSON.parse(responseText) : responseText
  } catch {
    // 复核修正：置 responseText 而非 null——置 null 会让 2xx+非法 JSON resolve null；
    // 字符串在非 2xx 分支取 .error 得 undefined → 落默认文案，2xx 按原文 resolve，两头语义都对
    payload = responseText
  }
  ```
  配套 `:354-365` 类型收窄（payload 由隐式 any 变 unknown 后断言 errPayload 形状）。
- **回归测试**（`api/__tests__/index.test.ts` 加 `vi.stubGlobal('XMLHttpRequest', FakeXhr)`）：反例——500 + 非 JSON body 配 JSON 头 → reject 默认文案（不悬挂）；正例——200 + 非法 JSON → resolve 原文。

### M-24 对比预览 objectURL 泄漏

- **位置**：`frontend/src/components/knowledge/DocumentCompareView.vue:257-259`——`onBeforeUnmount` 空实现，注释声称"由 api 层管理"；而 api 契约（`document.ts:202`）写明"调用方负责 revokeObjectURL"，被引为"同款约定"的 `DocumentOriginalPreview.vue` 实际是调用方自释放的正面样板（`:281-287`）——组件注释双重失实。
- **影响**：每开一次对比预览泄漏一份整文件，直到刷新页面。需清理的只有 `leftSource` 一个 blob URL（`pageImages` 是后端预签名 URL 无需 revoke）。
- **根因**：环 3——blob URL 所有权契约无归属（只存在于 api 注释里），评审被失实注释误导放行。
- **方案**：
  ```ts
  onBeforeUnmount(() => {
    // leftSource 是本组件创建的 blob URL：契约是「调用方负责 revokeObjectURL」（document.ts:202）
    if (leftSource.value) {
      window.URL.revokeObjectURL(leftSource.value)
      leftSource.value = ''
    }
  })
  ```

  **复核补强（竞态兜底）**：`loadLeftSource` 串行 await 两个 API——用户在 blob 返回前关闭对话框时，URL 在 unmount **之后**才赋值、卸载钩子抓不到。补 `disposed` 标记：`onBeforeUnmount` 置位；`:149` 与 `:165-167` 两处赋值后紧跟 `if (disposed) { window.URL.revokeObjectURL(leftSource.value); leftSource.value = '' }`。

- **回归测试**（stub `URL.createObjectURL/revokeObjectURL`）：正例——mount 后 unmount，spy 以哨兵值被调用一次；反例——`leftMode === 'pages'`（仅预签名 URL）时不调用 revoke。

### M-25 评测报告导出裸 fetch 绕过 request 封装

- **位置**：`frontend/src/api/knowledge/evaluation.ts:162-191`——裸 `fetch`（无 401 刷新链、无统一 toast）+ 手取 `localStorage` token + 调用方空 catch 注释"handled by interceptor"（对裸 fetch 为假）。
- **影响**：access token 过期（30 分钟）后点导出零反应；403/404/500 同样零提示。
- **根因**：环 8——API 封装旁路（Blob 下载被误认为 `request.download` 覆盖不了，实际只差响应头）。
- **方案**：改走已导入的 axios 实例（获 401 静默刷新重放 + 统一 toast），从 Content-Disposition 解析文件名：
  ```ts
  const response = await instance.get<Blob>(`${BASE(...)}/tasks/${taskId}/export`, {
    params: { format }, responseType: 'blob',
  })
  const disposition = (response.headers as Record<string, string>)['content-disposition'] ?? ''
  // …filename 解析 → a.href = URL.createObjectURL(blob); a.click(); revokeObjectURL
  ```
  `KbEvaluationView.vue:1769` 注释改为与事实一致。
- **回归测试**（mock `instance.get`）：正例——断言 `responseType: 'blob'`、`params: { format }`、`a.download` 取自 disposition；反例——reject 时向上抛（交拦截器 toast）、无 disposition 时回退默认文件名。

---

## 四、规范与卫生（15 条，无运行时后果或后果很轻）

### H-01 `frontend/package-lock.json`：npm audit 全量 3 critical + 12 high（生产 0 critical + 8 high）

- **现状**：复测吻合。3 个 critical 全在构建链 dev 依赖（vite / cross-spawn / shell-quote）；生产 8 high 中直接依赖 axios（NO_PROXY 绕过）、dompurify（公告触发条件本项目均未使用，且 N-01 绕过不依赖它）、vue（经 @vue/server-renderer，需 SSR 本项目不满足）。
- **根因**：环 10——lockfile 长期未随公告刷新 + 无依赖审计门禁（L-29）。
- **方案**：`cd frontend && npm audit fix`（**不带 --force**，已核实 35 条公告全部 fixAvailable、无破坏性 major 跳变）→ 回归三件套 `type-check && test:unit && build`；提交物仅 `package-lock.json`；PR 描述按"构建链 / 进产物"分档评估。与 L-29 联动：合并后启用 CI audit 门禁防回潮。

### H-02 `backend/uv.lock`：pip-audit 398 条公告 / 27 包

- **现状**：多数包无可达调用面（aiohttp 应用代码零 import）；有可达面的是 N-08（python-multipart）与 X5（starlette）。
- **方案（分批，每批 `uv lock --upgrade-package <pkg> && uv sync && pytest -m unit` 单独 commit）**：批次顺序 pillow（图像解析测试）→ pypdf（PDF reader 测试）→ pyjwt（认证测试）→ filelock（低风险）→ 其余按公告密度。
- **aiohttp 修正**：`pyproject.toml:49` 直接声明可删；**但 uv.lock 内 `dashscope`（直接依赖、ASR/OCR 在用）硬依赖 aiohttp**——删声明后 aiohttp 仍留锁内，公告不会消失，收益仅是声明卫生；公告清零要等 dashscope 上游放开。
- **CI 加 pip-audit**（批次 1 落地即可加，先非阻断）：
  ```yaml
  - name: Dependency audit (pip-audit)
    working-directory: backend
    continue-on-error: true   # 长尾清零前观察模式；每批升级翻正为阻断
    run: |
      uv export --frozen --no-emit-project --format requirements-txt -o /tmp/reqs.txt
      uvx pip-audit --strict --progress-spinner off -r /tmp/reqs.txt
  ```

### X5 fastapi 0.128.0 约束 `starlette<0.51.0`，公告修复版全部不满足

- **方案**：与 N-08 批次 2 同一提交（联动升级）。PyPI 版本梯度实测：fastapi 0.133.0 是**首个放开 starlette 上界**的版本（`>=0.40.0` 无上界）；0.166+ 要求 `>=1.6.0`。推荐一步到位 fastapi≥0.168 + starlette≥1.6（lock 解析至 starlette 1.11.2，高于公告修复带）；lock 内 starlette 无其它带版本约束的反向依赖（sse-starlette/slowapi/mcp 均无 specifier），唯一硬约束来自 fastapi。pyproject 固化安全下界（`fastapi>=0.168.0`、`starlette>=1.6.0`、`python-multipart>=0.0.31`）防 lock 单独回退。回归验证点：异常处理器（直接消费 Starlette 类型）、SSE、`/v1` 网关与 `/mcp`、slowapi 穿透、multipart、WS 通知；复跑 pip-audit 确认 starlette 公告清零。

### L-22 knowledge_space 异常注册函数放错位置

- **位置**：`features/knowledge_space/api/startup.py:72-132` `setup_knowledge_space_exception_handlers`（50 项 status_map）；唯一外部引用 `core/middleware/exceptions.py:18-20`。其余四个 feature 都有合规的 `api/exception_handlers.py`。
- **方案（纯搬家，无行为变化）**：函数与 import 原样移入新建 `features/knowledge_space/api/exception_handlers.py`；`startup.py` 只留 `init_knowledge_space_components`；`core/middleware/exceptions.py:18-20` 改 import 路径。测试零引用（grep 确认）。
- **回归测试**：`test_global_exception_handler.py::test_dual_authentication_errors_both_resolve_to_401` 已断言完整装配链；可补一条 `inspect.getsourcefile(...)` 断言合规位置防回迁。

### L-24 `document_task` 两模型文件行尾混用（CRLF/LF 同文件混存，HEAD 即存在）

- **实测**：`document_task.py` 222 行中 184 行 CRLF、`document_task_batch.py` 97 行中 94 行 CRLF（`git ls-files --eol` 均 `i/mixed w/mixed`）；仓库无 `.gitattributes`。
- **方案**：单独一个提交统一为 LF：
  ```bash
  sed -i 's/\r$//' backend/src/features/knowledge_space/models/document_task.py \
                   backend/src/features/knowledge_space/models/document_task_batch.py
  ```
  **不要**全仓 `git add --renormalize`（deepdoc 多个解析器是刻意 CRLF）；可选在 `.gitattributes` 只钉这两个路径 `text eol=lf` 防回退。验证：`git ls-files --eol` 应为 `i/lf w/lf`，跑涉及 task 模型导入的用例。

### L-27 `User.check_password` 零调用方且引入同步哈希原语

- **位置**：`features/user/models/user.py:7,119-129`；全仓（src+tests）零调用；服务层全部用 `verify_password_async`。
- **根因**：模型层遗留便捷方法与"async 边界保持显式"规范冲突——零调用方的同步哈希原语是纯风险面。
- **方案**：删除 `:119-129` 方法段与 `:7` 的 `verify_password` import；无需新测试，跑既有 user 模型/服务测试确认无回归。未来需要时新增显式 async 方法，不恢复同步版。

### L-29 CI 前端 job 无 npm audit、eslint 未启用 `vue/no-v-html`

- **位置**：`.github/workflows/ci.yml:59-92`；`frontend/eslint.config.ts:21` 停在 `flat/essential` 层级（`no-v-html` 属 recommended）。现有 4 处 v-html 需基线豁免（`WikiBrowserView.vue:99` 已手动转义也一并豁免）。
- **方案**：
  1. eslint.config.ts 追加 `{ name: 'no-new-v-html', files: ['**/*.vue'], rules: { 'vue/no-v-html': 'error' } }`；4 个存量点位加 `<!-- eslint-disable-next-line vue/no-v-html -- 产物经 renderMarkdown 消毒；基线豁免，禁止新增裸点位 -->`（lint script 带 `--fix`，必须同提交内加豁免否则 CI 红）。
  2. ci.yml frontend job `npm ci` 后插 `npm audit --omit=dev --audit-level=high`——**先合 H-01 再启用**（当前生产即有 8 high 会立刻失败），或先 `--audit-level=critical` 起步。
- **回归验证**：本地 lint 通过（豁免生效）；临时加 v-html 验证 lint 报错（负用例）；CI 绿。

### L-30 CI 4 个 action、6 处引用全部可变 tag、无 `permissions`

- **方案**（SHA 已用 `git ls-remote` 解析，注释保留 tag 便于升级）：
  ```yaml
  permissions:
    contents: read          # 顶层，三个 job 都不需要写权限
  # uses 改为：
  actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683        # v4.2.2
  actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065    # v5.6.0
  astral-sh/setup-uv@0c5e2b8115b80b4c7c5ddf6ffdd634974642d182      # v5.4.1
  actions/setup-node@49933ea5288caeca8642d1e84afbd3f7d6820020      # v4.4.0
  ```
  可加 Dependabot `github-actions` 生态让 SHA 引用照常收升级 PR。推分支看三 job 全绿即可。

### X4 `generate_text` 的 `@retry` 只匹配内建异常，SDK 包装异常一次也不触发

- **位置**：`shared/ai_models/llm/anthropic_llm.py:335-340`——anthropic SDK 网络异常全部继承 `APIError`，不继承内建 `ConnectionError/TimeoutError/OSError`；装饰器实际是死代码。SDK 自身已按 `max_retries`（`:98` 传入）做指数退避并遵守 Retry-After。
- **方案评估**：改匹配 SDK 异常被**否决**——SDK 已重试，tenacity 叠加会相乘（3×3=9 次 HTTP；仓库在 embedding 线有明确先例注释为此把 SDK `max_retries=0`）。**采纳删除**：删 `:335-340` 装饰器与 import（`retry/retry_if_exception_type/stop_after_attempt/wait_exponential` 仅此一处使用），docstring 同步"重试由 anthropic SDK 按 max_retries 负责"。
- **回归测试**：桩 `messages.create` 计数恒抛 `APIConnectionError` → 恰好 `max_retries + 1` 次（4 次）且以翻译后异常抛出；内建 `ConnectionError` 直接穿透不被第二套语义吞掉。

### M-10 excel.py 内嵌 XML 未走 `safe_fromstring`（范围大于审计所列）

- **位置**：`deepdoc/parsers/excel.py`（CRLF）实测共 **6 处调用、3 处局部 import、6 处 except**（`:1214-1216` workbook/rels、`:1236` sheet rels、`:1276/:1284` drawing、`:1347/:1354` threaded comment/persons）。
- **根因**：环 9——批注/drawing 的 zip 级解析旁路绕开了 compat 统一 XML 入口的仓库约定（残余风险确轻：标准库 ET 本就不解析 DTD，属规范对齐）。
- **方案**：`:13-16` import 加 `safe_fromstring`；删三处局部 ET import；6 处 `ET.fromstring(...)` → `safe_fromstring(...)`；**6 处 except 必须同步** `ET.ParseError` → `lxml.etree.LxmlError`——否则 malformed XML 穿透 except，破坏"静默降级"契约（lxml 与 ET 在此 API 兼容：`tag` 同为 `{ns}local`、`.iter()`/`.get()` 一致，`_xml_local` 无需改）。
- **回归测试**：反例——workbook.xml 内嵌实体放大器的 xlsx → 不炸不抛、实体未展开；正例——既有含文本框/新式批注 xlsx 用例逐字节通过。

### S-01 三个超 500 行函数（两段式：先无行为变化去重，再拆阶段函数）

- **实测确认的可简化点**：`media_processing.py:792 process_video_document`（716 行）——`:1379-1383` 恒真条件三层（`:1371-1378` 已保证非空）、`describe_frame_sequence` 构造 ×2（`:1091-1101` 与 `:1136-1146` 逐字相同）、时间线组装循环 ×3（`:1071/:1106/:1262`）、`compute_parse_fingerprint` 重复计算 ×2（`:865` 与 `:1418` 实参相同）；`document_pipeline.py:185`——`isinstance(resume_meta, dict)` 冗余守卫 ×6（`resume_meta` 在 `:370` 已 `or {}` 定型恒为 dict）；`document_tasks.py:169 process_document_task`——重置判定被测试**逐行镜像**（`test_worker_reset_branches.py:39-55` 的 `evaluate_reset` docstring 自述"真实逻辑内联无法单独调用"），即拆分价值的直接证据。
- **方案**：
  1. **第一个 commit（无行为变化去重）**：删恒真守卫、抽 `_describe_frame_sequence(...)` / `_assemble_timeline(...)` 两个私有函数收敛重复、复用第一次 fingerprint；document_pipeline 6 处守卫直写 `resume_meta.xxx`。每处跑现有测试（8/5/4 个测试文件）。
  2. **第二个 commit（拆阶段函数）**：`process_document_task` → `_resolve_force_full_reset` / `_reprocess_full_reset`（含 ES 清理，N-07/N-10 修复顺带收进）/ `_download_document_to_tmp` / `_finalize_document_success`，except 分支留主函数；**拆完把镜像测试改为直调真实函数**；`process_video_document` 按配置解析/resume/ASR/抽帧/VLM 分派/归并六段拆；`execute_document_pipeline` 拆 `_load_pipeline_targets` / `_try_text_snapshot_resume` / `_run_text_parse_and_tail`。
  3. 拆分前补特征化护栏：REPROCESS + ES 删除抛错 → 永久终判（即 N-07/N-10 用例，先于拆分落地）。`_run_evaluation`（`evaluation_service.py:1062`）确认零测试覆盖，拆分**不在本批**——先补"任务加载失败/正常完成/单用例异常不中断"三态特征化测试，另立任务。

### S-02 三处深嵌套（实测 7/5/7 层）

- **方案（逐事件等价的压平方向）**：
  1. `anthropic_llm.py:574 generate_with_tools_stream`（7 层）——事件分派提为 `_TOOL_STREAM_HANDLERS` 分派表（每 etype 一个 handler 方法，共享状态收敛为局部 dict），最深 7→3 层，新增事件类型=注册一个 handler；
  2. `openai_gateway_service.py:354 stream_chat_completion`（5 层）——`event.type → OpenAI delta 帧`提为模块级 `_tool_event_to_delta` 映射，主循环只剩 done 状态机 + delta yield，5→3 层；
  3. `deepdoc/parsers/excel.py:558 parse_blocks`（7 层，**CRLF 保持**）——岛渲染提为 `_render_island`、行级三分支（转置/小计/巨格）提为 `_render_row`，`table_open/table_html/rows_in_window` 三个闭包变量收敛为 `_TableWindow` 状态对象（`ensure_open/append/maybe_close/close`），主循环 7→4 层。
  - 测试策略："先特征化后重构"——三个函数各补逐事件/逐行等价快照（桩事件序列→事件快照；样例 xlsx→blocks 快照），重构前后快照一致即为等价证明。

### S-03 五个超 1600 行组件（27.3%–45.1% 为内联 scoped CSS，零挂载测试）

- **实测**：WikiBrowserView 3169 行（CSS 45.1%）、KbEvaluationView 2687（27.3%）、DocumentDetailView 1879（44.3%）、WikiGraphPanel 1757（37.2%）、SearchView 1658（38.1%）。
- **根因**：环 10——单文件组件演进失控 + 无规模门禁。
- **方案（分阶段，不一次性大 diff）**：①先补特征化测试（每组件 mount-smoke：mock 全部 `@/api/*`，断言骨架节点与关键分支）；②样式外置（先例：`MarkdownRenderer.vue` 已把排版样式抽至 `src/assets/markdown.css`）；③按状态域拆子组件（WikiBrowserView：侧栏索引/搜索面板/阅读流；KbEvaluationView：测试集/任务列表/报告；DocumentDetailView：预览/chunk/复审；WikiGraphPanel：画布/抽屉；SearchView：结果/播放器/筛选），显式 props/emits、跨组件状态归 Pinia；④防回潮：CI 加超 1600 行 `.vue` 的 warning 自检（先警告后门禁）。

### S-04 密码强度规则四处三套实现、无单一出处

- **实测**：`UserManageView.vue:619` 与 `UserProfileView.vue:248` 正则逐字重复；`RegisterView.vue:139-155` 另一套逐类 validator；`ResetPasswordView.vue:78-80` 与 `ChangePasswordView.vue:90-92` **只校验长度**（依赖后端兜底报错）。后端权威规则：`features/user/schemas/validators.py:75-86`（8-30 四类字符各一）。
- **方案**：新建 `frontend/src/utils/passwordPolicy.ts` 单一出处（`PASSWORD_PATTERN`/`PASSWORD_RULE_MESSAGE`/`missingPasswordClasses()`/`newPasswordRule()` 返回 Element Plus 规则片段），四个视图接入——Reset/Change 两处由"仅长度"恢复完整强度校验（与后端对齐），Register 保留逐类提示风格但判定改用 `missingPasswordClasses`。
- **回归测试**（`passwordPolicy.test.ts`）：正例 `'Abc!1234'` 通过、missing 返回 `[]`；反例——`'abcdefgh'` → 三类缺失、7 位/31 位不通过长度项。

### 其它死代码：`generate_single_embedding` 与 `RerankError`

- **引用穷举**：`pipeline_steps.py:741-769` 生产零调用，唯一引用是 `tests/architecture/test_batch5b_model_config_seam.py:133` 的签名门禁清单项；`exceptions.py:507-514 RerankError` 无任何 raise，引用 4 处（`__all__:637`、`startup.py:41` import、`:120` status_map、`base_model.py:596` rerank 抽象方法 docstring 的 `Raises:` 失真声明——实际各实现抛 `ModelProviderError`）。
- **方案（删除清单）**：删函数本体 + seam 门禁清单项；删类 + `__all__` 导出 + startup import + status_map 项；`base_model.py:596` docstring `Raises:` 改为 `ModelProviderError`。
- **回归测试**：seam 门禁与 `test_global_exception_handler.py` 全绿；`pipeline_steps.generate_embeddings`/`generate_questions_for_chunks` 仍在清单中通过（确认删项未越界）。

---

## 五、实施顺序建议（按依赖关系与风险排列）

**提交前（随当前未提交改动一起处理）**
1. B-01（一行 import + 前端 allSettled + 1 个测试）
2. N-06 选项 B（路由 422 + 前端传 KB 配置模型 + 三处描述同步）

**第一批：高危独立小改（互不依赖，可并行）**
3. N-01（markdown.ts 失败公式交回 marked+DOMPurify——全清单收益/成本比最高）
4. N-09（一行 scope["path"]）
5. N-12（三处静默补日志/收窄）
6. M-07（vendored 正则补丁，已实跑验证 span 全等）

**第二批：会话吊销链（环 2，按依赖顺序一个提交序列）**
7. N-02（refresh 消费点接用户级黑名单 + `revoke_all_user_sessions` 统一入口）
8. M-02（`disconnect_user` + 吊销接线 + ping 重校验——依赖 7 的统一入口）
9. N-03（三处角色豁免移除——依赖 7 才能完整闭合；涉及产品决策，推荐选项 A）

**第三批：失败方向修正（环 5）**
10. N-07 + N-10 **同一 commit**（守卫激活依赖正确的异常构造形态，互为前提）
11. N-04（isinstance 判定）
12. N-13（chunk_exists 抛错化 + 三态归因）
13. M-19（rerank 空结果抛错 + 翻译）

**第四批：ai_models 异常族与配置边界（环 6/7/9，建议顺序）**
14. X4 先行（删 anthropic @retry，避免与 M-13 改造重叠）
15. M-11 + M-12 同一提交（schema validator + service 兜底 + base_model 不变量）
16. M-13（InstanceRetryStop，7 处装饰器）
17. L-08（human_message 字段）→ L-10（额度判据收紧）→ M-19 若未在第三批完成（同一异常族提交序列）
18. H-05（最大动作面：dashscope 形参化 + 三写入点切换）
19. N-05 / H-06 / L-16 / L-13 / L-14 / M-20 / M-15 + M-14（联动同提交）（相互独立可并行）

**第五批：文档引擎与资源守卫（环 4）**
20. M-06（三处守卫 + ofd 异常收窄 + 注释修正）
21. M-08（渲染预算 + 流式化 + YAML 旋钮）
22. M-10（safe_fromstring 对齐，注意 CRLF 与 except 同步替换）

**第六批：依赖升级（环 7，分批各一 commit）**
23. 批次 1：python-multipart ≥0.0.31（独立，直接消 N-08 的 multipart 线）
24. 批次 2：fastapi+starlette 联动（X5 + N-08 剩余）+ nginx limit_req
25. 批次 3：pip-audit 长尾（H-02）+ aiohttp 声明移除

**第七批：前端与门禁（环 3/8/10）**
26. H-01（npm audit fix）→ L-29（v-html 规则 + audit 门禁，随后启用）
27. N-11 / M-21 / M-24 / M-25 / S-04（局部小改，可并行）
28. H-03（后端票据 + 前端改造 + nginx 掩码，需前后端同批）
29. M-04（需产品确认选项 A/B）+ L-05 + L-07（账户维度节流）

**第八批：结构与卫生**
30. L-27 / L-22 / L-24 / L-30 / 死代码（纯删除与搬家）
31. S-01 / S-02 / S-03（两段式重构，先特征化测试后动刀）

---

## 六、验证状态与注意事项

- **本文件是方案，不是变更**：全部 56 条未执行任何修改；`security-quality-audit-2026-12.md` 的"状态"栏仍全部为未修复，各条修复落地后应回填。
- **行号时效**：所有 `file:line` 基于当前工作区（含未提交改动）实测；B-01/N-06 本身就是未提交改动引入的，修复它们时应与其余未提交改动一并整理提交。
- **行尾红线**：`deepdoc/parsers/excel.py`、`shared/document/readers/docx_reader.py` 是 CRLF；`markdown_parser.py` 是 vendored（最小 diff）；`document_task*.py` 按 L-24 单独提交统一。提交前 `git diff --stat` 出现整文件级变更即用 `git diff -w` 复核。
- **未验证前提**（沿审计口径）：未对真实厂商端点与真实存量库数据验证；nginx 结论来自配置审读；M-15 的服务端 400 行为未实测（违约本身确定）；H-02 的 dashscope→aiohttp 依赖需上游放开才能真正清零公告。
- **产品决策待定 2 处**：N-03（推荐移除角色豁免）、M-04（推荐非管理员验旧密）；N-06 推荐选项 B（严格模式）。
- **每条的正反两用例**都已在对应小节写明；实施时按仓库规则放在所覆盖 feature 旁，命名明确（如 `test_model_provider_catalog_route.py`）。

---

## 七、第二意见复核结论（2026-12-21，7 个按类复核通道）

> 按第一节的问题分类派出 7 个独立复核通道（互不知情），对全部 56 条做三项检查：**归类校验**（根因归属是否准确）、**方案复核**（真实性/完整性/有效性/硬规则）、**同类扫查**（56 条之外的同型遗漏）。多项结论经实跑验证：tenacity 停止条件实跑、M-07 正则两组独立 fuzz 共 26000+ 例 0 mismatch、PyPI/OSV 元数据与 starlette 1.11.2 wheel 内容下载验证、npm audit 复测、starlette 0.50.0 Host 内插实机复现。**全部方案修正已就地并入上文对应条目（标"复核修正/复核补强/复核边界"）**，本节记录总体结论、未就地展开的补强项与同类新发现。

### 7.1 总体结论

- **归类**：56 条归属全部经独立回码验证成立，无需调整（两处口径备注：N-04 严格说更接近"分类判据错误"，维持环 5 可接受；M-20 失败机制是"缓存签名选维缺失"，维持环 4、类 6 下括注）。
- **方案**：约 30 条按原文即可落地；**19 条经复核就地修正/补强**。其中属"按原文实施会产生错误行为或修不完整"的实质性错误 10 处：N-01 行内回调吞 lead 字符、M-13 重试次数差一、M-04 启动期重置崩溃、N-02 Redis 故障 401 变 500、M-11 漏 embedding/rerank 两个工厂、M-12 连接槽挂死未闭合、N-13 核心危害不闭合、L-08 子类构造链缺参、L-14 只修 ollama 半边、M-05 与 AGENTS.md 硬规则正面冲突。
- **独立实跑复核确认成立的关键论证**：M-07 span 全等与线性化（恶性输入 440ms→0.009ms）；N-09 Host 注入实机复现（**任意端点**均可豁免，比审计描述更强；LOW 定级因默认部署不可直连仍成立）；H-05 dashscope 逐调用传参（含"仅 None 回退全局"）；X5/N-08 的 PyPI 梯度（fastapi 0.133.0 首个放开上界、0.168.3 要求 starlette≥1.6.0）与 OSV 修复带；H-01 的 npm audit 数字（3C+12H 全量 / 0C+8H 生产）；L-10 新判据对五个既有正例全部保持为真。

### 7.2 补强建议（不阻塞，随对应批次实施）

- **H-02**：分批顺序把 cryptography（锁内 46.0.3，OSV 13 条——API key 加密原语）与 urllib3（2.3.0，16 条——ES/MinIO 链路）提到最前；批次 1 分支上实测 python-multipart 0.0.31+ 与 starlette 0.50.0 的 `import multipart` 兼容 shim。
- **H-05**：`audio_utils.py:1322` 还有一处日志读 `dashscope.base_http_api_url`——删全局写后改打 `resolve_dashscope_base_address(base_url) or "SDK 默认"`，否则日志恒显 SDK 默认值、失去诊断价值。
- **M-20**：注入 `thinking_budget_ratio`（默认 0.5 非 None、非 extra_config 可覆盖键）对签名零区分度，唯一效果是全部 LLM 改写缓存键一次性轮换（600s TTL 自愈）——写进 PR 描述；要最小失效面可只注 `think`/`num_ctx`。
- **L-29**：新规则块必须放在 `eslint.config.ts:29` 的 oxlint spread **之后**（否则被 oxlint 映射关闭）；类 10 方案真空档——ci.yml 还应补 **pip-audit 步骤**与**行尾 mixed 守卫**（`git ls-files --eol | grep i/mixed` 非空即失败，L-24 修复无防回潮门禁）。
- **L-22**：status_map 实测 **41 项**（原文写 50 项有误）；与死代码条目有交接——搬家后 `RerankError` 的删除落点变为新的 `exception_handlers.py`，同批执行注意先后。
- **L-27**：删除清单补 `:119` 的"密码验证"分节注释横幅。
- **S-01**：实测 715 行（口径差 1 行）；全库 ≥400 行函数第四名 `process_audio_document`（428 行）与 video 版同构，列入后续同一重构任务。
- **S-03**：`DocumentView.vue` 1583 行逼近阈值，CI 规模 warning 落地时列入观察名单。
- **类 9 收尾外延**：ollama LLM 线网络异常不翻译（`ollama_llm.py:190-194`，try 只包 `raise_for_status()`，httpx 网络错误裸抛）；ollama embedding 线缺 openai 线同款乱码清洗（`sanitize_text_for_embedding`）——建议并入 H-06/L-16 同一提交序列。

### 7.3 同类新发现（待核验，未收录进 56 条清单）

**高价值（建议尽快核验并补录审计）**
1. **自助改绑邮箱无凭证确认 → 持久接管链**：`user_routes.py:353-365` 本人可改 email（不在敏感字段白名单）+ `user_service.py:493-496` 改邮箱仅查唯一性、无旧密/邮件验证 + `:163-187` 忘记密码按新邮箱投递——持盗取 access token 改邮箱→重置链接发进攻击者信箱，完成持久接管（比 M-04 的"锁出"更强，且 N-02 修复不覆盖）。与 M-04 同型（类 11），建议同批处理。
2. **API key 通道游离于吊销链之外**：改密/重置/忘记密码不吊销 API key（`api_key_service.py:101-129` 仅查 is_active）；且持 30 分钟 access token 可创建**永不过期**的 API key（`key_routes.py:21-36` + `create_key` 无 TTL、无凭证确认）——被盗短效 token 可兑换永久凭证，N-02 修复不覆盖。模块 docstring 只承诺"禁用/删除语义一致"，是否属有意取舍需产品决策。
3. **deepdoc 默认路径 PDF 巨页无面积预算**：`deepdoc/parsers/pdf.py:1099` 文字页/矢量页 zoom=2/3，`scan_zoom_cap` 只对内嵌位图扫描页生效（`:1104-1112`），超大 MediaBox 纯矢量页 ≈441Mpx/页仅受 MuPDF 23040px 隐式上限——**默认策略即可达**，严重度不低于 M-08（docstring `:1268-1270` 已记录同型 OOM 事故 doc565）。建议作为 M-08 姊妹条目，复用同一 `_clamped_render_dpi` 判据，与第五批同组处理。

**中价值**
4. `elasticsearch_client.py` 的折叠是**系统性**的：`search` 分派 `:1194-1201`（其余 `Exception → warning + []`——mapping 漂移即全站检索静默为空）、`_execute_search:653-667`、`vector_search:636-637`、`all_bm25_search:1013-1014`、`get_document_chunks:523-526`（N-13 已涉及）。建议 N-07/N-13 修复后把该文件作为一个"两态/三态语义"单元一次过。
5. YAML 层数值键 None 陷阱（M-11 的 YAML 侧同型）：`loader.py:334,339,344`（web_search timeout）、`:364-365`（ocr `render_dpi`/`timeout`）、`:372`（mineru）——`ocr.timeout: null` → OpenAI 客户端无限超时；`render_dpi: null` → 静默按 72dpi；`web_search_factory.py:53,66,78` 的 `int(None)` 直接崩构造（响亮失败，轻档，可与 M-11 的 `_bounded_knob` 统一）。
6. API 进程整包下载读进内存：`document_routes.py:814/:1219/:1507` → `minio_client.py:371/:422` `response.read()`——2GB 级视频经下载/预览端点向 API 进程申请同尺寸内存（arq 模式下与 worker 同进程）；worker 侧已改分块写盘（`document_tasks.py:403-406` 注释自述教训），API 三端点未对齐。
7. "读入先行、校验事后"：分片上传 `document_routes.py:448` `chunk.read()`、评测上传 `evaluation/api/routes.py:99-104` `file.read()` 之后才查上限（内存峰值受 nginx 2100m 兜底）；对照单文件上传已用流式受限读取。
8. 检索页音频 clip 泄漏（M-24 同型）：`SearchView.vue:624-633`、`GlobalSearchView.vue:346-355` 的 `getAudioClipBlobUrl` 结果无 `onUnmounted` 释放，播放中切页即泄漏至刷新——同批补 `onUnmounted(stopClip)`。
9. MCP `kb_search` 工具体无 try/except（`mcp/server.py:57-63`）——框架把异常文本作为 tool error 返回外部调用方，含索引名等内部细节（低危，待实测 FastMCP 包装行为）。

**低价值 / 记录**
10. 3 个 ModelInstance 死类残留（`user/exceptions.py:188/:201/:254`，零引用零 raise、不在任何 status_map）——本次未提交改动删了同类 4 个中的 1 个，"删除改了一头"，并入死代码删除清单。
11. `frontend/src/api/user.ts` 孤儿 jsdoc ×3（:121/:126/:134 注释与函数错位）——随 B-01 一并清理。
12. 未消费的忘记密码重置 token 不随改密失效（30 分钟窗口，低）；agent_api 异常分流用 `request.url.path.startswith("/v1")`（`exception_handlers.py:79`，无门禁语义，与 N-09 一并改 `scope["path"]` 保持一致即可）。
13. `vlm_utils.py:164,186` `_OCR_PROXY_SINGLETON` 懒初始化无锁（良性竞态，建议补双检锁）；`delete_kb_documents`（ES client `:249-250`）折叠为 0 且全仓零调用方——归入死代码。
14. 管理员密码启动期强度检查弱于权威规则（`config_validator.py:135-172` 只查长度+大写）——M-05 邻域备查。

**核验为安全、非遗漏（反例确认）**：角色降权无需吊销（权限每请求从 DB 实时派生，`dependencies.py:104-105`）；`app_gate.py:35` 已用 `scope["path"]`；XFF 经 uvicorn 0.40 右向非信任解析不可伪造；`api/index.ts` 的 `refreshTokenRequest` 裸 axios 是防 401 刷新递归的有意设计；v-html 恰 4 处且全部有消毒/转义前置；createObjectURL 全仓 8 处所有权逐一核对（除 M-24 本体与新发现 8 外全部正确释放）；worker 侧视频抽帧/音轨/嵌套归档均有上限；`file_validator.py` 的 zip 条目读取有界。

### 7.4 对当前未提交改动的额外警示（复核期间发现，与 B-01 同级）

**4 个 CRLF 文件被本次未提交改动整文件翻转成 LF**（`git diff -w` 显示真实改动很小，diff 虚增正是 AGENTS.md 行尾红线要防的场景）：

| 文件 | raw diff | `git diff -w` 真实改动 |
|---|---|---|
| `backend/src/features/knowledge_space/services/search_service.py` | 966+/1004- | 41+/79- |
| `backend/src/features/user/exceptions.py` | 340+/355- | 15 删 |
| `backend/src/features/user/models/__init__.py` | 15+/17- | 2 删 |
| `backend/src/features/user/models/user_model_config.py` | 82+/91- | 2+/11- |

提交前必须还原这 4 个文件的原 CRLF（只留真实内容改动），否则 diff 虚增数千行且污染 blame。


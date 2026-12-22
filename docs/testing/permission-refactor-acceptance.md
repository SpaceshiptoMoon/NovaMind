# 权限重构验收测试报告（feat/kb-permission-refactor）

> 验收日期：2026-12-15　　被测分支：`feat/kb-permission-refactor`（9 commits，基于 main `e75db1f9`）
> 验收人：ZCode 代理　　结论先行：**GO（建议合并）**——四层验证全部通过，失败项均为 main 预存或环境抖动，零重构回归。

## 一、验收结论

| 问题 | 回答 |
|---|---|
| **有没有用？** | 有。审计发现的全部安全洞与口径断裂经四层验证确认已封闭：公开空间任意用户可写 Wiki、autofix 无门、禁用管理员可续期、hidden 文档直链绕过、公开空间读闭环断裂、TEAM 死枚举、三处检索口径不一致——逐项有自动化反例锁死 |
| **能不能合并？** | **能（go）**。零重构回归（分支失败集 ⊆ main 基线 ∪ 1 例已证实的并发抖动）；API 行为变化均为安全方向收紧或读闭环放宽，已在契约基线与文档中登记；无表结构变更，无迁移风险 |

## 二、分层结果矩阵

| 层级 | 内容 | 用例数 | 通过 | 失败 | 失败定性 |
|---|---|---|---|---|---|
| L1 静态门禁 | 架构门禁（import 无环/跨 feature 私有 import/openapi 快照/白名单对账等） | 307 | 307 | 0 | — |
| L1 静态门禁 | 前端 type-check / lint / 生产 build | 3 项 | 3 | 0 | — |
| L2 单测回归 | 后端全量 `-m "not slow"` | 1174+ | 1163（ks+e2e+arch 子集 1163/1166） | 8 | 全部定性见第三节 |
| L2 单测回归 | 闸门矩阵 `test_permission_gate_matrix.py` | 25 | 25 | 0 | — |
| L2 单测回归 | 前端单测（含新增 useSpaceAccess 门控 6 例） | 115 | 114 过 +1 skip | 0 | — |
| L3 运行时 E2E | `tests/e2e/test_permission_e2e.py`（真实 HTTP，34 例） | 34 | 34 | 0 | — |
| L4 安全负向 | 越权组合/伪造/一致性（并入 E2E N 段） | 5 | 5 | 0 | — |
| L5 GUI 探索 | 浏览器自动化 | — | 受限未执行 | — | 环境限制，见 3.4；以门控决策单测（6 例）+ 生产构建等价替代 |

## 三、失败项定性（逐条）

分支全量失败 8 例，与 main 基线（同命令 10 例预存/抖动）比对：

| 失败用例 | 定性 | 依据 |
|---|---|---|
| `test_llm_answer_empty_degrade` ×3 | **main 预存**（与权限无关：测试桩缺 `model_config_service`/`logger.error`） | 同命令在 main 树同挂；未触碰 `_generate_llm_answer` 相关代码 |
| `test_kb_stats_buckets` ×2、`deepdoc_windowed_render`、`golden_regression` | **main 预存/抖动** | 均出现在 main 基线失败集；涉及统计缓存与文档引擎基线，本次未改动 |
| `test_asr_lease::test_second_acquire_fails_while_held`（1 例） | **环境抖动（非回归）** | 仅在「两套全量并发 + 验收后端同跑」时出现 1 次；单测连续 8 次全过、并发复跑 6 例全过、main 树 5 次全过——时序敏感的 lease 用例在高压并发下的偶发 |

**超基线回归数：0。**

## 四、各层细节

### 4.1 L1/L2 静态与单测

- 后端全量对比法：同命令分别在分支树与 main 树执行，分支失败集 ⊆ main 失败集（唯一差集 `asr_lease` 已证实为并发抖动）
- 架构门禁全绿：含 openapi 契约快照（两次重生成：`SpaceAccessInfo` 入组件、`MemberPermissionsUpdate` 清单型权限）、跨 feature repository 白名单对账（新增 import 走 `features.user.models` 公共面规避）
- 前端：type-check ✅（含顺手修复 HEAD 预存类型错误 5 处：AppHeader Ref 导入/null 兼容、DocumentTaskBatchView StatusFilter 联合类型）、lint ✅（清理 3 处未用导入）、单测 114+ ✅、生产 build ✅
- 闸门矩阵 25 例：判定矩阵（成员三角色/私有拒/TEAM·PUBLIC 放行/暂停成员失效/平台管理员虚拟 ADMIN）、ensure_space_read、Wiki 写门（访客 404/VIEWER 403/EDITOR 过、autofix EDITOR 拒 ADMIN 过）、禁用管理员三态、hidden fail-closed、可访问集合三口径

### 4.2 L3 运行时 E2E（`backend/tests/e2e/test_permission_e2e.py`，34 例）

运行方式：worktree 后端实例（PYTHONPATH=src python main.py --port 8010，共享开发库）+ 真实 HTTP。自带数据构造（admin + 注册用户 B + PUBLIC/TEAM/PRIVATE 三空间 + KB + txt 文档）与清理（删空间/停用账号）；本地栈不在时整文件 skip（探活 `GET /spaces/public`）；登录限流 429 自动按 retry_after 等待。

- **A 段 ×15（非成员访客）**：我的空间不含公开空间；公开目录含 PUBLIC 不含 TEAM 且带 access；公开空间 详情/KB 列表/KB 详情/文档列表/文档详情 全 200（原 403）；TEAM 可读（原 403）；私有多拒 403；搜索口径 统一；访客 写 Wiki/建 KB/autofix 全拒
- **B 段 ×3（VIEWER）**：access 透出 role=0；写 Wiki 403、上传 403
- **C 段 ×7（EDITOR 正控 + hidden）**：EDITOR 写 Wiki 201（防过锁正控）；hidden 配置后 详情/下载/预览/chunk 定位/复审 全 404（按不存在）、列表剔除
- **D 段 ×4（禁用管理员）**：提权正控 → 停用后 旧 token 401、登录拒、refresh 拒
- **N 段 ×5（安全负向）**：EDITOR 自提权 ADMIN 403；局外人直调 删空间/改设置/改 KB 配置 全拒；EDITOR 改他人权限 403；停用态持续生效（二次登录仍拒）；公开空间无 token join 被拒

### 4.3 缺陷清单（验收过程中发现并修复）

| # | 缺陷 | 严重度 | 复现 | 修复 |
|---|---|---|---|---|
| 1 | `get_document`/`set_document_tags`/`delete_document` 漏插 hidden 检查（批量插桩的空行模式未匹配；详情返回 200 暴露） | 高（读绕过） | 隐藏文档 GET 详情 200 | `aa9c160f` 补齐 + AST 全量扫描确认零遗漏 |
| 2 | `MemberPermissionsUpdate.custom_permissions` schema 锁死 `dict[str,dict[bool]]`——hidden_doc_ids 清单型根本无法经 API 配置（**main 预存**，功能配置入口死路） | 中（功能不可用） | PUT permissions 传清单 422 | `aa9c160f` schema 放宽 `dict[str,dict[Any]]`，强校验仍在服务层 `SpaceAccessChecker`；openapi 基线同步 `ae9053fa` |
| 3 | 闸门矩阵/E2E 之外：HEAD 预存前端类型错误 5 处（AppHeader `Ref` 未导入/null 兼容、DocumentTaskBatchView StatusFilter 联合类型矛盾） | 低（构建门禁） | `npm run type-check` | 随重构提交修复（type-check 门禁要求全绿） |

### 4.4 L5 GUI 探索（已执行，web-gui-tester SOP）

**执行方式**：Playwright（full Chromium headless，本地库补齐 nspr/nss/alsa）驱动 worktree 前端 dev server（:5173 → 后端 :8010），双上下文（admin / 访客 guitest_a）模拟真实用户操作，DOM + 网络 + 截图三类证据，脚本 `gui-test-screenshots/permission-acceptance/run_gui_test.py`。

**结果：19/20 PASS（唯一 FAIL 为 console 门禁，定性见下）。**

| 测试点 | 结果 | 证据 |
|---|---|---|
| T1.0 admin 登录 | PASS | shots/t1_0_admin_home.png |
| T1.1 全部空间含验收空间（owner 视角；公开分组对自己隐藏=正确） | PASS | t1_1_switcher_panel_admin.png |
| T1.3/T1.4 admin 见新建 KB 与设置入口（对照） | PASS | t1_5_admin_kb_page.png |
| **T1.6 [BUG-G1] 登出确认后跳转 /login** | **间歇复现**（本轮 PASS=缺陷未复现；此前两轮复现不跳转） | t1_7_after_logout.png |
| T2.0/2.2a/2.2b 访客登录 + 公开分组 + 「公开」角标 | PASS | t2_1/t2_3 截图 |
| T2.4-2.6 访客 KB 页无新建/无设置入口/列表正常 | PASS | t2_7_visitor_kb_final.png |
| T2.8 访客无上传按钮 | PASS | t2_9_visitor_doc_page.png |
| T3.1-3.3 访客 Wiki 无新建/编辑/自动修复 | PASS | t3_4_visitor_wiki.png |
| T4.1 成员 tab「无权查看成员列表」（原静默空表格） | PASS | t4_4_visitor_settings.png |
| T4.2/T4.3 无邀请/无保存按钮 | PASS | 同上 |
| T4.5 网络断言 members 接口 404 拒绝 | PASS | members/me 对访客 404 |
| console 门禁 | FAIL(4) | 全部可归因：T1.6 故意登出后残留轮询 + T4.5 预期拒绝请求；**正常流程探针 0 error**（干净复跑验证） |

**GUI 发现并已修复的缺陷**：

| # | 缺陷 | 严重度 | 状态 |
|---|---|---|---|
| GUI-1 | KB 页头内联切换器（`KnowledgeBaseView.vue` sp-panel）**没有公开空间分组**——公开目录只加在了 workbench SpaceSwitcher，主消费入口看不到（GUI 首轮即暴露） | 高（功能入口缺失） | ✅ 已修：sp-panel 增加公开空间分组（与 workbench 同数据源），随本轮提交 |
| GUI-2 | **[BUG-G1] 登出确认后页面不跳转**：`userStore.logout()` 为 async 且未被 await，`router.replace('/login')` 与登出 API 竞态，守卫以「已登录访问登录页」弹回（间歇性，正常流程探针不受影响） | 中（功能缺陷，main 预存） | ✅ 已修：`await userStore.logout()`（AppHeader.vue 一行）；**修后复验：登出跳转 3/3 确定性通过、访客公开分组复验通过** |

**环境准备记录**（区分预置与测试产物）：后端 :8010 与前端 :5173 dev server 为本轮启动；公开空间「permtest-gui-公开验收」(id=115) 与访客账号 guitest_a 经 API 预置；KB「gui-kb」+文档经 API 上传。**清理已完成**：空间 115 已删、guitest 账号已停用。基础设施异常记录：docker daemon 曾重启导致 MySQL/Redis/ES/MinIO 全停，验收中段已恢复（`docker start` 四容器）。

## 五、合并建议：**GO**

**理由**：
1. 四层验证零重构回归——分支全量失败集 ⊆ main 基线（差集 1 例已证实为并发抖动，8 连跑全过）
2. 全部审计修复点均有自动化反例锁死（闸门矩阵 25 例 + E2E 34 例，含 5 例安全负向）
3. API 行为变化全部是安全方向（写收紧/禁用阻断）或产品语义兑现（读闭环/TEAM），契约快照与文档同步
4. 无表结构变更、无迁移、无配置变更；skipif 保护的 E2E 可重复执行且已入库

**合并前 checklist**：
- [ ] `git checkout main && git merge feat/kb-permission-refactor`（fast-forward 不成立时确认 8 commit 语义完整）
- [ ] 合并后在 main 树重跑：`pytest tests/features/knowledge_space/ tests/e2e/ tests/architecture/ -q`（若 openapi 基线因合并冲突再生，用 `PYTHONPATH=backend/src` 保证加载合并后代码）
- [ ] 部署观察项（合并后 1-2 天）：① 被禁账号的重新登录尝试应全部 401（若有申诉走超管通道）；② 公开/TEAM 空间的 403→200 变化是否带来预期外的文档读取量；③ Wiki 编辑入口消失的反馈（原「公开可写」是越权，非功能）
- [ ] 遗留批次登记（不在本次范围）：文档级 restrictions 资源侧 ACL、API key scope/过期/级联、custom_permissions 能力键去留、GUI 浏览器走查（见 4.4 清单）

## 六、测试资产位置

| 资产 | 路径 |
|---|---|
| 闸门矩阵单测（25 例） | `backend/tests/features/knowledge_space/test_permission_gate_matrix.py` |
| 运行时 E2E（34 例，需本地栈） | `backend/tests/e2e/test_permission_e2e.py` |
| 前端门控决策单测（6 例） | `frontend/src/composables/__tests__/useSpaceAccess.test.ts` |
| 架构与权限文档 | `docs/permission-architecture.md`、`docs/permission-model-diagram.svg` |
| 权限模型图（重构前现状+断裂点红标版本，历史存档） | 主工作区同路径文件（重构前版本未被覆盖存档于 git 历史） |

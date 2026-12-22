# 审计修复测试执行报告（2026-12-22）

> 对应方案：`docs/test-plan-audit-fixes-2026-12.md`（L0–L7 八层）。
> 执行方式：按类别 7 个 agent 分三波（L1/L7/L4/L5 并行 → L3 → L2+L6），
> main 分支工作区，除新增测试文件外零产品代码改动，全部测试文件未 commit（待用户决定入库）。

## 一、总判定

**两轮审计修复（56 条）在全部七个测试类别上通过验证，未发现修复本身的回归。**
执行中新发现 **2 个高危越权/泄露缺陷**（均非本轮修复引入，其中 1 个归属未合并分支）
与若干体验/治理项，明细见第四节缺陷账本。

| 层 | 结果 | 数字 |
|---|---|---|
| L0 静态与供应链 | PASS | ruff/eslint/vue-tsc 绿；npm 生产 0 漏洞；pip-audit 43 条与清单精确吻合 |
| L1 单元 | PASS | 新增缝合面用例 48/48；后端 `-m unit` 3114 passed；前端 vitest 190 passed |
| L2 集成 | PASS | 25/25（I-12 按计划 SKIP） |
| L3 端到端 | PASS | 新 e2e 19/19；S-1 矩阵暴露 main 两个高危越权面（见缺陷账本 D-1） |
| L4 浏览器 | PASS（1 部分） | 12 旅程 11 PASS + G-11 部分（文案不一致缺陷 D-5）；console 门禁零非归因错误 |
| L5 安全专项 | PASS | 46 后端例 + 16 前端注入例全过；无可利用 finding |
| L6 性能与故障注入 | PASS | P-1~P-4 全过（P-4 含 1 项缺陷 D-8）；四容器逐一恢复 healthy |
| L7 重构等价 | PASS | knowledge_space 856 passed 零失败；快照逐字节；三函数 <500 行 |

## 二、各层亮点（实测数字）

- **L2**：改密后旧密码/旧 access/旧 refresh 全 401；停 ES 重解析以「清理失败」中止且旧 chunk 仍可检索（不半写）；50 并发票据零串绑定；8000pt 巨页 PDF 走 vlm 策略峰值 RSS<2.5GB、页图 38.7Mpx≤40M 预算；`timeout:1`+挂起上游 1.01s 失败（非 30s）；DashScope 双用户并发零串 key 且 `dashscope.api_key` 全程未被写；改 quirks.think 后改写缓存轮换（M-20 生效）。
- **L3**：表锁触发 DB 异常 → 500 + INTERNAL_ERROR + 响应体零 SQL（N-04 生效）；三格式伪装炸弹全部「解压炸弹」拒收；`/mcp` 握手、SSE、multipart、openapi 基线一致性在 fastapi 0.168/starlette 1.11 下全过；票据 TTL 过期 401 后重签恢复。
- **L4**：厂商目录与配置列表并存渲染（B-01 修复的用户可见面）；视频 stream 全程 `?ticket=` 无 `token=`、seek 复用、过期重签；XSS 公式渲染为死 `<img src="x">` 且 `window.__xss` 未被设置；改密后另一 context 401 跳登录；叙事未配模型精确提示且零入队请求（N-06 修复的用户可见面）；`redirect=//evil.example` 登录落站内。
- **L5**：伪造 Host 8 形态全拦；billion-laughs 9 级链不炸不展开；公式墙倍增比 ≈1（线性）；会话 family 连坐全链；占位密钥进程级拒启 4/4；供应链残余恰为已记录 2 包（filelock×safety 钉、soupsieve×bs4 钉）。
- **L7**：S-01/S-02 等价成立；**基线 4 个预存失败（test_llm_answer_empty_degrade ×3 + wiki_record_reuse）在合并后已被修复消失**（验证非移除/跳过）。

## 三、known-failures 对照

最终态与基线锚严格对齐：di_wiring（存量扫描超基线 2 项）、wiki_routes 私有 import、
prompt_registry（wiki_semantic_* 孤儿模板 4 个）、deepdoc golden ×3（缺视觉模型缓存）、
forgot_password ×3（需活 Redis）。执行中确认的新增环境性项 1 个：
**kbstats 测试隔离缺陷**（`get_or_load("kbstats:*")` 写真实 Redis，有活 Redis 时全量跑
顺序依赖失败）——建议给该文件加清键夹具（治理项 G-9）。

## 四、缺陷与治理账本（本轮测试新发现，均只报告未修）

### 高（2，建议尽快立项）
| 编号 | 描述 | 归属 |
|---|---|---|
| **D-1** | 公开空间 Wiki 写门缺失：非成员访客可创建 Wiki 页（201）、调 lint/autofix（200）、VIEWER 成员也可写（201）。E-0 权限矩阵（`test_permission_e2e.py`，34 例中 12 fail + 6 error）**在未合并分支 `feat/kb-permission-refactor` 上**——矩阵断言即该分支的修复目标，main 当前真实存在此越权面 | 决策：合并该分支或将其写门修复 cherry-pick 到 main |
| **D-2** | `login_user`/注册的 catch-all 把 DB 基础设施异常吞成 401/400，message **携带完整 SQLAlchemy 语句/列清单/绑定参数**（表锁窗口实测复现）。绕过了 N-04 的通用 500 脱敏——同源问题，改法一致：catch-all 按 `isinstance(exc, SQLAlchemyError)` 分流走脱敏分支 | user_service 登录/注册异常处理 |

### 中
| 编号 | 描述 |
|---|---|
| D-3 | 全局检索 `POST /search` 对非 admin 400 `EMBEDDING_ERROR`：embedding 模型跨用户解析（解析到 admin 的配置）；UI 吞成空态无提示（L4 与 L3 双重复现） |
| D-8 | Redis 停机时仅认证链 fail-open，KB 检索/空间列表/详情/创建/模型配置等多条业务路径 500——缓存降级处置缺失面较大，建议统一 fail-open 或业务化错误码 |
| D-9 | ES 停机期间删除文档：DB 删除成功、响应仍 `success=true`（无 ES 清理失败提示），仅日志 warning——前端与调用方无感知 |
| D-10 | 停用用户 WS close code 契约偏差：文档承诺 4403，实际走黑名单分支返回 4401（功能等价，语义不一致） |
| D-11 | must_change_password 用户 UI 登录后弹回 /login（token 持久化与守卫竞态，复现 3 次；第二次登录可进） |
| D-12 | `/user/users` 列表 keyword 过滤失效（L4 清理误停 19 个历史账号的直接根因，已全部恢复 status=1） |

### 低 / 体验
| 编号 | 描述 |
|---|---|
| D-5 | 密码强度提示文案三入口不一致（判定已共享 passwordPolicy，message 各写各的） |
| D-6 | 登录页错误 toast 不透出后端 message（读 `err.response.data.message`，后端是 `{error:{message}}`）→ 节流文案用户永远看不到 |
| D-7 | iat 吊销墙同秒边界：同秒签发并吊销时旧 access 存活至自然过期（refresh 已被 jti 撤销，低危） |
| D-13 | P-3 超时以 500 INTERNAL_ERROR 信封返回（传导及时但分类偏泛） |
| G-9 治理 | kbstats 测试隔离缺陷（见 §三）；S-3 前端注入矩阵建议并入 `markdown.test.ts` 长期回归 |

## 五、交付物清单（均未 commit，待用户决定入库）

- **L1**：`backend/tests/shared/ai_models/test_anthropic_merged_semantics.py`、`backend/tests/features/knowledge_space/test_media_processing_merged_stages.py`、`backend/tests/features/user/test_model_factory_knob.py`、`backend/tests/core/test_conftest_security_fixture.py`
- **L2/L6**：`backend/tests/integration/` 下 15 个文件（`guitest_common.py` + 14 测试文件，`integration` 标记默认跳过）
- **L3**：`backend/tests/e2e/test_audit_fixes_e2e.py`（942 行 19 用例）+ `tests/e2e/conftest.py` + 从未合并分支恢复的 `test_permission_e2e.py`（未跟踪）
- **L5**：`backend/tests/security/` 三文件（S-2/S-3/S-4 共 46 例）
- **L4**：`gui-test-screenshots/audit-gui/`（脚本 + 70 份证据，已 gitignore）
- 产品代码仅 1 处收尾修正：anthropic_llm.py docstring 残留冲突标记清理（本轮发现，已验）

## 六、后续建议

1. **D-1/D-2 立即立项**（高危越权与泄露面）；`feat/kb-permission-refactor` 分支的合并决策提上日程。
2. G-9 治理包：kbstats 清键夹具、D-6 toast 透出、D-5 文案统一、D-12 keyword 过滤修复。
3. 新增测试文件入库建议：L1/L5/L2/L3 的测试随下个提交进 main（`integration`/`e2e` 标记默认跳过不影响 CI 主路径；`tests/e2e/test_permission_e2e.py` 需按分支合并决策处理）。
4. 第三轮修复候选不变：7.3 清单（邮箱改绑、API key 吊销、deepdoc 默认路径预算）+ 本报告 D-1/D-2。

---

## 十三、端到端模拟用户测试（GUI，2026-12-23 追加）

> 两个 Playwright agent 并行（端口组 A：8010/5173 权限模型专项；端口组 B：8020/5174 认证回归专项）。
> 覆盖：权限模型合并后的 UI 行为（三层闸门/hidden_doc_ids/角色显隐）+ 第三轮修复的用户可见回归
> （D-5/D-6/D-11/D-12 前端/D-3 UI）。证据：`gui-test-screenshots/audit-gui-r4{,b}/`（103 张截图 + 断言 JSON + results.log）。

### 13.1 修复回归验证（全部通过）

| 项 | 旅程结果 |
|---|---|
| D-11 强制改密直达改密页 | PASS：临时密码 UI 登录**直达 /home/change-password?forced=1 无弹回**；改密 200→自动登出→新密码重登正常 |
| D-6 登录节流文案 | PASS：第 6 次正确密码 toast **逐字显示「登录失败次数过多，请稍后再试」**（修复前恒「登录失败」）；清键恢复 |
| D-5 密码文案统一 | PASS：三入口弱密码提示**逐字等于权威文案**；注册逐类句式统一「密码还需包含：…」 |
| D-12 服务端 keyword | PASS：防抖后仅 1 次请求且携带 keyword、检索分页重置回第 1 页、清空重拉全量 |
| D-3 UI 错误透出 | PASS：非 admin 全局检索**内联红色 alert 逐字透出后端业务文案**（不再是空态） |

### 13.2 权限模型 UI 行为矩阵（合并后实测）

| 操作 | owner | EDITOR | VIEWER | 访客 |
|---|---|---|---|---|
| Wiki 读 | ✓ | ✓ | ✓ | ✓（公开空间读闭环生效） |
| Wiki 新建/编辑按钮 | 可见 | 可见 | **隐藏** | **隐藏** |
| API 直建 Wiki | 200 | 201 | 403 | 404（零落库） |
| 语义质检 | — | 触发 | 403+中文文案（按钮仍可见=已知 UX） | 404+文案，不崩 |
| 文档列表-隐藏篇 | 可见 | 可见 | **不含/详情 404**（fail-closed 生效） | 可见（口径差异见 13.4） |
| 批量处理按钮 | — | 显示 | VIEWER 亦显示（缺口 N-4a，403 兜底） | — |
| 设置页成员 tab | ✓ | — | 正常列表+邀请按钮隐藏（直接添加/移除按钮缺口 N-4b/c） | 「无权查看成员列表」 |

### 13.3 新发现缺陷账本（GUI 轮新增，均只报告未修）

**P1**
| 编号 | 缺陷 | 实测 |
|---|---|---|
| D-14 | **平台管理员访问 `GET /spaces/{id}/members/me` 500 裸崩溃**：ensure_space_member 为 admin 构造的虚拟成员未设 created_at，MemberResponse 校验 ValidationError 未捕获——admin 每次进空间页面必触发（console 10 条 + 后端 5 次 traceback） | dependencies.py:666-672 / member_routes.py:269 |
| D-15 | **批量处理前后端契约漂移**：202 响应 `{task_id,total,success,failed,skipped}` 无 `results` 字段，前端 `res.results.filter` 抛 TypeError → 成功 toast 不弹、轮询不启动，**列表停留「待处理」>3 分钟**（文档实际 30s 解析完成）；违反「改契约三处同步」 | document_schema.py:393 / types.ts:874 / DocumentView.vue handleProcess |
| D-16 | **文档行 kebab 菜单全角色不可达**：行点击未对操作列 `click.stop` → 点 ⋯ 直跳详情页，删除/重试/处理菜单永远打不开（GUI 层删除文档无任何路径；详情页与工具栏亦无删除入口） | DocumentView.vue:570 |
| D-17 | **WikiGenerationError 未走业务异常通道**：EDITOR 触发语义质检（未配 LLM）→ 未继承 BaseAPIError/未注册 → 500 无 CORS，前端误报「网络异常」——违反硬规则「业务异常继承 BaseAPIError 并注册」 | wiki_tasks.py:506 |

**P2**
| 编号 | 缺陷 | 实测 |
|---|---|---|
| D-18 | UI 写操作显隐缺口（后端 403 兜底已逐一验证，无越权写入）：「批量处理」按钮两处缺 `canEdit`（VIEWER 可见可点，403 后 AxiosError 未 catch 无 toast）、「直接添加/移除成员」缺 `canManage`（VIEWER 可见） | DocumentView.vue:91、SpaceSettingsView.vue:204/:238 |
| D-19 | 登录双限流文案并存易混淆：IP 429「请求过于频繁」与账户级 401「登录失败次数过多」并存，快速重试用户先见前者 | J5 实测 |

### 13.4 口径差异（需产品确认）

- **hidden_doc_ids 按设计仅约束显式成员**（document_permission_filter.py 注释明示"公开空间匿名访问不限制"）：公开空间访客仍可见/可读隐藏篇全文——与"隐藏=对非授权者不可见"的直觉不符；若需覆盖访客需改判定方向（注意 fail-closed 不可反转为 fail-open）。
- 访客可打开设置页（前端无路由守卫；只读、写操作 403 兜底）。
- 语义质检按钮无角色显隐（已知 UX；VIEWER/访客点击 403/404 + 中文文案、页面不崩）。
- 访客每页加载调 `members/me` → 404 console 噪音（建议 `access.is_member=false` 时跳过）。

### 13.5 console 门禁

两组合计非归因 console 错误 = **0**（全部归因到预期越权窗口或已上报缺陷）。

### 13.6 缺陷优先级建议（GUI 轮新增）

1. **D-14（admin members/me 500）+ D-16（kebab 菜单不可达）+ D-15（契约漂移）**——三个都是高频主路径，建议一个小修复批次优先处理（虚拟成员补 created_at、行点击 click.stop + 响应缺字段兜底、前端 results 防御或后端补 results）。
2. D-17（WikiGenerationError 收编 BaseAPIError）随 D-2 同法。
3. D-18 显隐缺口一批前端小改；D-19 文案口径产品确认。
4. hidden_doc_ids 访客口径——产品决策。

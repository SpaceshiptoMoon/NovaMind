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

# 权限体系架构说明

> 权威参考：本文档描述系统权限机制的设计与边界。代码改动涉及权限时，同步更新本文。
> 2026-08-30 按三级全局模型定稿重写（原三层调研版已被取代）。
> 2026-12-14 权限重构（feat/kb-permission-refactor）：空间资源面收敛为「单一可读性谓词 + 三层闸门」，
> TEAM 可见性兑现，文档级 hidden 清单接全读路径并 fail-closed，Wiki 写挂角色门，禁用管理员即阻断。

## 总览

```
┌─ 认证层：你是谁              → JWT 双 token（core/auth）
├─ 全局层：你在平台是什么身份  → 三级：超管 / 授权管理员 / 普通用户（features/user）
├─ 应用层：哪些应用对你开放    → deny-list 门禁（user_disabled_apps + AppGateMiddleware）
├─ 空间资源面：你能动什么资源  → 空间成员角色（features/knowledge_space）
└─ 对外集成：程序/外部身份     → API Key 已实现（features/agent_api：MCP / OpenAI 网关）；OIDC 未实现
```

各层只回答一个问题，不互相替代。一次请求的完整执行顺序：

```
认证（get_current_user / ws_authenticate）
  → 应用门禁（AppGateMiddleware：被禁应用的 HTTP/WS 直接 403/4403）
    → 平台权限码（require_permission：管理端点）
      → 空间角色（SpaceAccessChecker：空间资源操作）
```

## 认证层（core/auth）

- 双 token：access（30 分钟）+ refresh（7 天，轮换式，轮换后旧 refresh 立即失效）
- 双层黑名单：token 级（jti，登出/轮换写）+ 用户级（`user_blacklist:{uid}` 与 iat 比较，停用/删除/改密全量拉黑）
- 每个请求经 `get_current_user` 七步链：解码 → jti 黑名单 → 用户级黑名单 → 经 `UserService.get_auth_status` 取 DB 最新状态 → 删除/禁用检查 → 强制改密门禁 → 返回用户 dict
- WS 认证等价：subprotocol `bearer.<jwt>`（`core/auth/ws_auth.py`），失败 close 4401/4403

## 全局层：三级身份（features/user）

| 身份 | 载体 | 能做什么 |
|---|---|---|
| **超级管理员** | `users.is_super_admin = true`（YAML 配置的初始 admin 账号，startup 置位） | 一切；且不可被任何管理端点删除/停用/重置密码/改角色/强制下线（五处绝对保护，见 `UserService._ensure_not_super_admin` 等） |
| **授权管理员** | 被分配 `admin` 角色（`PUT /users/{id}/role`） | 平台全部管理操作 + 全部应用直通；可给其他用户授权/收回（含把别人提成管理员），但动不了超管 |
| **普通用户** | `viewer` 角色（注册默认） | 全部应用默认可用（可被管理员禁用具体应用）；空间操作看空间角色 |

要点：

- 超管与授权管理员的**唯一区别**是 `is_super_admin` 标记——授权管理员理论上可被另一管理员降级，超管不可。
- 超管角色只能通过改 YAML `admin` 配置变更，管理端点一律 403（`PermissionDeniedError`）。
- 权限码是封闭枚举（`core/authorization/permission_codes.py::SystemPermission`，2 个：user.manage / role.manage；skill.review / skill.config / agent.manage_system 已随 2026-11-15 工作台剥离移除），admin 角色短路返回全部。
- **editor 角色已废弃**（2026-08-30）：三级模型下无位置，存量用户由 `_deprecate_editor_role` 迁移至 viewer 后删除。
- 查询实现：`RbacPermissionService`（Redis 缓存 `rbac:user_perms:{uid}` TTL 5 分钟）。

## 应用层：deny-list 门禁

**语义**：默认全开放，管理员可禁用普通用户的具体应用；应用相互隔离（禁一个不影响其他）；未记录 = 可用。

**数据**：`user_disabled_apps(user_id, app_code, created_by)`，联合唯一 `(user_id, app_code)`。表通常接近空——新用户/存量用户零迁移天然全开。

**可门禁应用**（`core/authorization/app_codes.py::AppCode`）：

| 代码 | 应用 | 路由前缀 |
|---|---|---|
| （空） | 可门禁应用已随 2026-11-15 工作台剥离清空（qa/agent 等已删），门禁恒放行；机制保留供未来应用接入 | — |

**不进门禁**：知识空间（入口人人可见，内容由空间角色控制）、通知/个人设置（人人可用）。新增 feature 或改挂载前缀时同步更新 `GATED_APP_PREFIXES`。

**执行点**：`core/middleware/app_gate.py::AppGateMiddleware`（纯 ASGI，app_factory 注册于 CORS 内层）：

- 按 `scope["type"]` 分流：http 取 `Authorization` 头，websocket 取 `sec-websocket-protocol` 的 `bearer.` 前缀——router 级依赖的 `HTTPBearer` 会拒绝 WS 握手，这是选纯 ASGI 的原因
- 段边界匹配（`/api/v1/agentx` 不误命中）；CORS 预检直通
- admin claims 直通；无 token/解码失败直通（端点认证自会 401/4401）
- 命中禁用：http 403 `{"code": "APP_ACCESS_DENIED"}`，WS 握手拒绝（close 4403）
- 检查异常 fail-open 放行 + error 日志（门禁是可见性控制，安全边界在端点认证与空间成员表）
- 服务层：`AppAccessService`（Redis 缓存 `appgate:disabled:{uid}` TTL 5 分钟，空集也缓存；全量替换走 SAVEPOINT）

**管理端点**：`GET/PUT /users/{id}/app-access`（`user.manage` 守卫，PUT 全量替换被禁集合）；前端在 `/users/me/permissions` 的 `disabled_apps` 一次拉全。

**安全语义**：`role_code` 是 **DB 派生**（`get_auth_status` → Redis 快照 TTL 60s，全部用户写入口/角色变更主动失效），
非 JWT 断言——降级/禁用最迟 60s 生效（权限码缓存另加 ≤5min）。禁用（含管理员）在认证链无条件阻断
（2026-12-14 起删除 admin 豁免；应急通道由不可禁用的 `is_super_admin` 种子账号承担）。

## 空间资源面（features/knowledge_space）

独立于全局层与应用层。模型：**可见性只管读、写永远要显式角色、文档级清单只收窄读**——
三个机制各只有单向作用力，任何机制都不能被意外用来授予另一方向的权限。

### 角色与可见性

- `SpaceRole: VIEWER(0) < EDITOR(1) < ADMIN(2)`，空间 owner 天然 ADMIN（受保护：不可降级/移除，空间至少保留一名 ADMIN）
- `SpaceVisibility`：
  - **PRIVATE(0)** 仅成员
  - **TEAM(1)** 登录用户可读、可被检索，**不进公开目录**（GitLab internal 语义；2026-12-14 前 TEAM 无实现等同私有）
  - **PUBLIC(2)** 登录用户可读 + 进公开目录（`GET /spaces/public`）+ 搜索曝光；不做匿名读（自部署默认）
- 邀请机制：invite_token + 72 小时过期 + PENDING 状态流转；公开空间**没有**凭公开即可加入的路径

### 单一可读性谓词（2026-12-14 起）

`api/dependencies.py::resolve_space_access(space, user_id, db) → SpaceAccessContext{can_read, is_member, effective_role}`
是全站读判定的**唯一出口**，禁止第二实现：

```
can_read = ACTIVE成员 ∨ 系统管理员(虚拟ADMIN) ∨ (visibility ∈ {TEAM, PUBLIC})
```

三道闸门全部从它派生：

| 闸门 | 判定 | 消费面 |
|---|---|---|
| READ `validate_space_access` / `ensure_space_read` | 上述谓词 | 空间详情/配置、文档与KB列表详情、分块/下载/预览/媒体流、Wiki 读、空间内检索、全局检索、MCP |
| WRITE `validate_space_editor` | 成员 ∧ role≥EDITOR | 上传/删文档、建/改/归档 KB、KB 配置、**Wiki 写（建/改/删页/回滚/重建/issue 状态）** |
| ADMIN `validate_space_admin` | 成员 ∧ role=ADMIN | 改/删空间、成员管理、**Wiki autofix** |

可见性放行的非成员在 READ 闸门返回 `member=None`（访客形态）。

### 文档级权限（hidden_doc_ids）

- 挂在成员行 `custom_permissions.documents.hidden_doc_ids`（deny 清单）：成员按自身清单收窄读；
  **TEAM/PUBLIC 空间的非成员访客按该空间全部 ACTIVE 成员清单的并集收窄**（2026-12-23 起
  访客=最严格读者口径，fail-closed；平台管理员豁免全见，`document_permission_filter.py`）
- **全读路径生效**（2026-12-14 前只在检索层，文档列表/详情/下载可绕过）：文档列表（查询层 exclude）、
  详情/分块/下载/预览/图片/音频/解析文本/页面/抽帧/chunk 定位/复审状态/视频叙事/流式播放/kb-id 反查——
  隐藏文档一律按「不存在」处理（404，不确认存在性）
- **fail-closed**（原实现 fail-open，违反失败方向规则）：清单判定不可得时——读端点拒绝（`SpaceAccessDeniedError`）、
  检索丢弃该空间全部结果；均 error 告警。实现见 `services/document_permission_filter.py::get_hidden_doc_ids_strict`

### 前端同源（UI=API）

- `SpaceResponse.access: {can_read, is_member, effective_role}`（`resolve_space_access` 判定结果透出）
- 前端 `composables/useSpaceAccess.ts` 是按钮/入口渲染的唯一依据：`canEdit`（≥EDITOR）门上传/建库/Wiki 写，
  `canManage`（≥ADMIN）门空间设置/成员管理/autofix/删库；平台管理员在前端短路为 ADMIN（与后端虚拟成员一致）
- 公开空间目录：侧栏空间切换器「公开空间」分组（`GET /spaces/public`，剔除已加入），点击即访客进入

### 管理端点现状说明

- 空间名搜索（`GET /spaces/search`）与全局检索、MCP 的可访问集合与读谓词**同源**（成员 ∨ TEAM ∨ PUBLIC，`SpaceRepository.get_accessible_spaces` / `_accessible_space_ids`）
- `SpaceAccessChecker` 的能力型覆盖键（`knowledge_bases.manage` 等 6 键）**未接线**：路由闸门走纯角色比较，
  不读 `custom_permissions` 能力布尔——管理 UI 配了不生效（虚假契约）。除 `hidden_doc_ids` 外勿配置能力键；
  后续批次决定「砍键」或「接线」（业界对标：角色模板/资源 ACL，见权限重构评审 2026-12-14）

## 命名消歧（2026-08-30 收口）

| 类名 | 位置 | 职责 |
|---|---|---|
| `RbacPermissionService` | `features/user/services/permission_service.py` | 平台权限码查询（Redis 缓存） |
| `SpaceAccessChecker` | `features/knowledge_space/services/permission_service.py` | 空间成员角色访问检查 |
| `AppAccessService` | `features/user/services/app_access_service.py` | 应用禁用查询/替换（deny-list） |

**"admin" 三语义提醒**：系统 `admin` 角色 / `users.is_super_admin` 超管标记 / 空间 `SpaceRole.ADMIN`，三者互不相通。

## 前端权限控制

- `stores/permission.ts`：登录后拉 `/users/me/permissions`（含 `disabled_apps`）；`hasPermission()` 与 `hasApp()` 都对 `isAdmin` 短路全过
- 路由守卫：`meta.requiresAuth` / `meta.requiresPermission`（`meta.requiresApp` 分支已随 2026-11-15 剥离删除——可门禁应用清空后无消费方）
- 导航过滤：当前无可门禁应用，`hasApp` 保留在 store 供未来接入（现行导航无按应用过滤的入口）
- 用户管理页：「应用权限」勾选弹窗（勾=可用，提交转被禁集合）、「设为角色」弹窗；超管行打标签且危险操作按钮禁用
- 前端权限只是展示层优化，强制执行在后端依赖链与中间件

## 对外集成现状

**API Key 通道已实现**（2026-11-16 起，`features/agent_api`）：外部程序持 API key（`nvm_` 前缀，加密存储）代表创建者用户访问，权限链与创建者完全一致（空间成员资格、文档可见性按创建者校验）。两个消费面：

1. **MCP server**（`POST /mcp`，Streamable HTTP）：门禁只认 `X-API-Key` 头，按次鉴权
2. **OpenAI 兼容网关**（`/v1/chat/completions`、`/v1/models`）：`Authorization: Bearer nvm_...` 优先，回落 `X-API-Key`

key 管理走站内 JWT（`/api/v1/agent-api/keys` CRUD）。契约细节见 `docs/agent/api-reference.md`。

仍未实现：OAuth/OIDC/LDAP/SSO（企业 IdP 身份联邦）、PAT 细粒度授权、服务间认证。OIDC 的既定方向：OIDC 登录 + `external_identities` 映射表，映射不到按注册流程建 viewer。

在 OIDC 等机制落地前，不要给外部系统共享用户密码。

## 范围外（已决策未实施）

- **空间治理旁路**：系统管理员查看全部空间/转移所有权/回收——后续批次
- **文档级 restrictions 资源侧 ACL**（Confluence 语义：资源上收窄清单，替代成员行 deny）——设计占位，后续批次
- **API key scope/过期/创建者禁用级联**——后续批次
- **custom_permissions 能力键去留**（砍键或接线为角色模板形态）——产品决策待定
- **viewer → member 改名**：无功能价值，不做

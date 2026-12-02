# 系统级 RBAC 鉴权 Implementation Plan

> **状态（2026-10-07 回填）：已实施并合并进 main。** 代码证据：`features/user/models/role.py`（Role/Permission/RolePermission 三表 + `User.role_id`）、`core/authorization/`（PermissionCheckerPort / require_permission / permission_codes）、`features/user/api/role_routes.py`（角色管理 API）、前端 `stores/permission.ts` + `directives/permission.ts` + 路由 `requiresPermission` meta。本计划的 checkbox 未逐项勾选，实施细节以代码与 git 历史为准；设计定稿见同目录 [`2026-08-26-system-rbac-design.md`](2026-08-26-system-rbac-design.md)，权限双层模型定稿见 `docs/permission-architecture.md`。

**Goal:** 用可自定义角色 × 权限矩阵替代 `is_admin` 二值，新增系统级 RBAC + 前端权限层，space 域资源级 RBAC 保持现状。

**Architecture:** 新增 `Role`/`Permission`/`RolePermission` 三表 + `User.role_id`（删 `is_admin` 列，从 role 派生）；`core/authorization` 定义 `PermissionCheckerPort` 端口 + `require_permission(code)` 依赖，`features/user/services/permission_service.py` 实现端口（查 ORM + Redis 缓存）；现有 `require_admin` 端点改为 `require_permission`；JWT payload 加 `role_code`、`is_admin` 派生；前端 permission store + `v-permission` 指令 + `requiresPermission` 路由 meta + 角色管理 UI；AST 门禁扫描写端点漏鉴权。

## 任务清单（11 个 task 标题，正文细节见 git 历史）

1. Task 1: Role/Permission/RolePermission ORM 模型与建表注册
2. Task 2: User 模型改造（加 role_id，删 is_admin 列，is_admin() 派生）
3. Task 3: 权限码枚举 + 预置角色/权限 seed + 数据迁移
4. Task 4: PermissionCheckerPort（core）+ PermissionService（features）+ 装配
5. Task 5: require_permission 依赖 + require_admin 改造 + get_current_user 加 role_code
6. Task 6: JWT payload 加 role_code + is_admin 派生 + create_user/register_user 改 role
7. Task 7: 现有 require_admin 端点改 require_permission + skills/validate 补依赖
8. Task 8: 角色管理 CRUD 后端（service/repository/routes/schema + manifest 注册）
9. Task 9: 前端 permission store + usePermission + v-permission 指令 + 路由守卫
10. Task 10: 角色管理 UI + 现有 UI 改造 + 路由注册
11. Task 11: AST 鉴权覆盖门禁测试

## Self-Review 结果（要点）

- **Spec coverage**：数据模型 → Task 1/2；权限矩阵 → Task 3（seed）+ Task 7（端点映射）；后端校验 → Task 4/5；JWT/is_admin 迁移 → Task 6；角色管理 CRUD → Task 8/10；前端权限层 → Task 9/10；测试门禁 → 各 task TDD + Task 11；非目标（资源级通用化/tenant/custom_permissions）不在 plan，spec 已声明。
- **Placeholder**：Task 11 的 AST 解析逻辑标 "..." 占位是分两步实现的正常拆分，非空洞 TBD；其余 task 给签名+核心逻辑，执行者按现有代码对齐细节。可接受。
- **Type consistency**：`require_permission`/`PermissionCheckerPort`/`get_permission_checker_dep`/`RoleService`/`hasPermission`/`fetchPermissions` 跨 task 名称一致；`create_token_pair` 改 `role_code` 后与 Task 8 无调用冲突。
- **风险**：Task 2 删 `is_admin` 列 + Task 6 改 `create_user` 签名会破坏现有 `test_user_register.py`（Task 2 Step 6 登记、Task 6 Step 5 修），执行顺序 Task 2→Task 6 不可跳；Task 5 `get_permission_checker_dep` core 占位 + startup override 是依赖铁律关键点，执行时验证 `test_unidirectional_dependency_gate.py` 通过。

---

> 本文件已压缩为存根：任务级测试代码骨架与实现细节已删除；全文见 git 历史（本文件自 `docs/superpowers/plans/` 改名并入本目录前的历史）；设计定稿见同目录 `2026-08-26-system-rbac-design.md`；现行权限架构权威见 [`docs/permission-architecture.md`](../../permission-architecture.md)。

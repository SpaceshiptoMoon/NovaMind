# NovaMind 前端

NovaMind 前端是一个基于 Vue 3 + TypeScript 的应用，为知识空间、知识库管理、检索评测、知识运营与通知中心提供用户界面。

## 技术栈

- Vue 3
- TypeScript
- Vite
- Pinia
- Vue Router
- Element Plus
- Vitest
- ESLint + oxlint + Prettier

## 主要页面域

当前前端主要包含这些区域：

- `auth`：注册、登录、忘记密码、重置密码
- `space`：空间列表、知识库、KB 配置、文档、任务批次、检索、评测、Wiki、知识运营（ops）、空间设置；文档详情含视频叙事文档区块（按需生成/查看章节化连贯叙事）；另有加入空间入口
- `search`：跨空间全局检索（`src/views/search/GlobalSearchView.vue`）
- `user`：个人资料、通知、修改密码、模型配置、API 密钥、用户管理

## 目录结构

```text
frontend/
|- public/
|- src/
|  |- api/           # API 封装和共享请求类型
|  |- assets/        # 本地资源
|  |- components/    # 复用 UI 组件
|  |- composables/   # Vue composables
|  |- directives/    # 自定义指令（如 permission.ts 权限指令）
|  |- layouts/       # 页面布局
|  |- router/        # 路由定义和守卫
|  |- stores/        # Pinia 状态管理
|  |- types/         # 本地 TypeScript 类型
|  |- utils/         # 工具函数
|  `- views/         # 路由级页面
|- package.json
`- vite.config.ts
```

知识库相关 UI 主要集中在：

- `src/views/space/`
- `src/components/knowledge/`
- `src/api/knowledge/`

## 环境要求

- Node.js `^20.19.0 || >=22.12.0`
- 与当前 Node 版本兼容的 npm

## 本地开发

```bash
cd frontend
npm install
npm run dev
```

默认开发地址：

- `http://localhost:5173`

在常规本地全栈联调模式下，前端默认请求运行在 `http://localhost:8100` 的后端。

## 质量检查

```bash
cd frontend
npm run type-check
npm run test:unit -- --run
npm run lint
npm run format
```

## 构建

```bash
cd frontend
npm run build
npm run preview
```

## 关键路由

主要路由组包括：

- `/`、`/login`、`/register`、`/forgot-password`、`/reset-password`
- `/home` — 个人资料、通知、修改密码、模型设置
- `/home/search` — 跨空间全局检索
- `/home/settings/api-keys` — API 密钥管理
- `/home/admin/users`、`/home/admin/roles` — 用户管理与角色授权（管理员）
- `/home/spaces` — 空间、知识库、KB 配置、文档、任务、评测、检索
- `/403` — 无权限页

## 前端协作约定

- Vue 组件和页面优先使用 `PascalCase` 命名。
- Store 保持小而聚焦，避免一个 store 承担过多业务。
- 新增工具函数、store 行为和关键交互时，优先补测试。
- 如果 UI 改动影响根文档中的截图、流程或说明，请在同一个 PR 里一起更新文档。

## 相关文档

- 项目总览：[`../README.md`](../README.md)
- 后端说明：[`../backend/README.md`](../backend/README.md)
- 文档总入口：[`../docs/README.md`](../docs/README.md)

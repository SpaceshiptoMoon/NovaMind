# 前端开发计划（2026-05 Stage 0-9 / 2026-07 审计）——存根

> 原文件编码损坏（UTF-8 BOM 包裹 GBK 误解码的双重转码乱码，2026-12-03 整理时确认不可还原），由本存根替代；原文全文见 git 历史。

**结论**：2026-05 制定的 Stage 0-9 前端计划已全部完成；2026-07 审计的 8 个严重问题与 6 个缺失功能已全部修复/实现（状态已逐项核实于现行代码）。技术决策（经对乱码有损回转解读确认，均已体现于现行代码与 frontend/AGENTS.md）：

| 决策项 | 选择 |
|---|---|
| SSE 流式实现 | 原生 `fetch` + `ReadableStream`（非 Axios，POST 不支持 EventSource） |
| Token 刷新 | Axios 拦截器 401 自动刷新 + 请求队列 |
| 状态管理 | Pinia（Composition API） |
| UI 组件库 | Element Plus |
| Markdown 渲染 | `marked` + `highlight.js` |
| 文件结构 | 按功能模块分目录（api / stores / views / components） |

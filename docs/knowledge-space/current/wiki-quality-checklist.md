# Wiki 质量问题清单（26 项全量目录）

> 目标：每个问题要么被代码机制防护（写入侧不变量），要么质检（lint）能精准检出，要么补齐数据面后可检出。
> 状态口径：`防护`=写入侧机制阻断产生；`lint 已覆盖`=run_lint 既有检测；`lint v2 新增`=本次扩展检测；
> `语义 lint`=抽样语义校验（LLM 判定，非机械规则）；`数据面+检测`=先补字段再检测。
> 检测入口：`GET /wiki/lint`（机械全量）、`GET /wiki/lint/semantic`（抽样语义；2026-12-22 起需 EDITOR——以 KB 创建者凭证耗 LLM 配额）。
> 机器可读清单（覆盖门禁）：`backend/tests/features/knowledge_space/wiki_quality_manifest.py`。

## A. 链接与引用类

| ID | 问题 | 场景 | 发生条件（可判定） | 状态 |
|---|---|---|---|---|
| A1 | 断链 | 目标页被删/归档后 `[[slug]]` 悬空；生成时 slug 打错 | wikilink 目标 ∉ live slug 集合 | 防护（生成白名单+finalize 剔除）+ lint 已覆盖（broken_link，含自指）+ **lint v2 新增 content_dead_link（正文级扫描，捕获 out_links 列与正文脱同步的残留）** |
| A2 | 重命名级联遗漏 | 改名/合并只改了部分引用；批量外部编辑绕过 rename 流程 | rename 事件后存在旧 slug 引用未改写 | 防护（系统内 slug 不可变；改名工具自动改写全库入链）+ **lint v2 新增 content_dead_link 捕获残留** |
| A3 | 链接语义漂移 | 目标页大改后，入链页的引用句不再成立 | 目标页结构 diff 超阈值 且 入链页未同步 | **语义 lint 新增 semantic_drift**（引用句 vs 目标页 LLM 相似性判定，抽样） |
| A4 | 单向引用/导航死角 | A→B 但从 B 不可达 A | 无 B→A 且 A、B 无公共邻居 | **lint v2 新增 unidirectional_link**（info，封顶 50 条防噪音） |
| A5 | 主题重复页 | 两次生成产出同题两页；人工撞题 | 标题/别名归一化相同或高相似 | 防护（三层 dedup：预筛/exact-title/LLM 语义 + 引文期 reclaim）+ lint v2 新增 alias_conflict 辅助捕获（同名标题映射 ≥2 slug） |
| A6 | 别名歧义 | 两页共用别名，linkify 解析碰运气 | 同一别名（含标题）映射 ≥2 slug | **lint v2 新增 alias_conflict**（warning，封顶 50） |

## B. 内容时效类

| ID | 问题 | 场景 | 发生条件 | 状态 |
|---|---|---|---|---|
| B1 | 源变更 → 页面过期 | 文档重解析/更新后页面还讲旧行为 | max(source doc.updated_at) > page.updated_at | 防护（reparse 自动重触发 + refs 同文档替换合并）+ **lint v2 新增 stale_content**（warning，页级去重）+ F2 新鲜度展示 |
| B2 | 源文档删除 → 出处悬空 | 文档删除后 source_refs 死信 | source_refs doc_id ∉ live 文档 | 防护（墓碑双检查点 + retract 对账：唯一来源软删/多来源剥除）+ lint 已覆盖（stale_ref，autofix 剥除） |
| B3 | 覆盖空洞 | 新文档入库未进 wiki（生成失败/截断） | live 文档 updated_at > 最近成功 ingest 且无页面引用 | **lint v2 新增 coverage_gap**（warning，挂在 index 页，封顶 50） |
| B4 | 跨页事实冲突 | 两页对同一实体写不同取值 | 同实体键属性值不一致 | **语义 lint 新增 fact_conflict**（LLM 抽取声明比对，抽样枢纽对） |

## C. 图结构类

| ID | 问题 | 场景 | 发生条件 | 状态 |
|---|---|---|---|---|
| C1 | 孤儿页 | 生成未建互链或邻居全删 | out+in links = 0 | lint 已覆盖（orphan_page，warning）+ 图谱孤儿开关 |
| C2 | 中枢过载 | 枢纽吸走绝大多数边，长尾截断 | top-10% 节点占边 > 60%（页数 ≥ 10） | 防护（graph 截断提示+加载全部）+ **lint v2 新增 hub_overload**（warning，逐枢纽页） |
| C3 | 聚合缺位 | 大分量全是 entity/concept 无聚合层 | 连通分量 ≥ 15 页且无 synthesis/comparison | **lint v2 新增 aggregation_missing**（warning，挂 index 页） |
| C4 | 自链 | 生成把页面链自己 | slug ∈ out_links | 防护（extract_wiki_link_slugs 去自指）+ lint 已覆盖（broken_link 自指分支） |

## D. 生成过程类

| ID | 问题 | 场景 | 发生条件 | 状态 |
|---|---|---|---|---|
| D1 | 生成失败残留/混合代次 | LLM 故障部分页失败，库里新旧批次混杂 | 存在 FAILED/CANCELLED 履历且库内已有产出 | 防护（draft→publish 不见半成品、阶段提交崩溃可见）+ **lint v2 新增 failed_ingest**（warning，挂 index 页） |
| D2 | 幻觉/无出处内容 | 生成内容超出引文支撑 | 页面声明与 cited chunk 语义偏离 | 防护（无引文不写页 + 正文只用已标注 chunk）+ **语义 lint 新增 weak_grounding**（页级接地复核，抽样） |
| D3 | slug 跨代次不稳定 | 重生成换命名，全库入链断 | 重生成后 slug 变更且有入链 | 防护（prompt 喂旧 slug + 句柄表防抄错 + rename 自动改写入链）+ lint v2 content_dead_link 捕获残留 |
| D4 | 分类漂移 | 跨代次 entity↔concept 变类型 | page_type 变更且内容特征不符 | **语义 lint 新增 type_mismatch**（LLM 判类型一致性，抽样） |

## E. 人机协作类

| ID | 问题 | 场景 | 发生条件 | 状态 |
|---|---|---|---|---|
| E1 | 人工修改被重生成合并/冲掉 | 用户改完页，管道重写 | 页存在 user/agent revision 且当前 last_edit_source=pipeline | 防护（合并更新：existing content 喂回 LLM 集成）+ **lint v2 新增 manual_edit_consumed**（info，提示复核） |
| E2 | 并发编辑丢更新 | 两人同时编辑同页 | 两个 revision 基于同一 base version | 防护（update_page_with_lock 乐观锁 409）——本次补测锁定行为 |
| E3 | 问题台账积压 | lint/登记长期待处理 | pending issue created_at > SLA（7 天） | **lint v2 新增 stale_issue**（warning，聚合计数挂 index 页） |
| E4 | 权限边界 | 非授权成员编辑/触发重生成 | 操作者缺权限位 | 防护（路由 Depends + EDITOR+ 校验；kb-permission 分支在建）——超出本清单范围，走权限专项 |

## F. 规模与信任类（信号回路）

| ID | 问题 | 场景 | 发生条件 | 状态 |
|---|---|---|---|---|
| F1 | 高频页过期 → 信任崩塌 | 人人要读的枢纽页过期（20/80 法则） | 页面热度 top-N ∩ stale_content | **数据面+检测**：Redis 热度计数（wiki_heat，get_page 埋点）+ **lint v2 新增 hot_stale**（error，热度∩过期的页） |
| F2 | 新鲜度不可见 | 读者无法判断页面是否仍有效 | 阅读页无 源更新时间/复核信号 | **数据面+展示**：page API 新增 sources_last_updated/stale_days（v2），前端页头展示 |
| F3 | 信任无分级 | AI 生成页与人工复核页无差别 | 页面无 自动生成/人工编辑 标识 | 数据面已有（last_edit_source 进列表+详情）+ 前端展示角标（本次补） |
| F4 | lint 噪音淹没 | 告警数爆炸，问题抽屉失效 | 待处理 issue 数超阈值且无排序 | lint 已覆盖（severity 分级）+ issues 台账按 severity/时间排序（前端既有）；持续观察项 |

## 与健康分的关系

HealthScore 公式保持 WeKnora 原样（孤儿占比/死链/空页扣分），v2 新增类型**不参与扣分**，避免引入噪音改变既有语义；hot_stale（error）作为人工处理优先级信号而非扣分项。

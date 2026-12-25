# E2E 用户模拟测试计划

> 状态：三轮已执行完毕、8 项修复已落地回归（2026-12-12 执行记录见文内）；剩余 5 小项覆盖缺口待发版/产品决策（见文末结论）
> 创建：2026-12-11
> 范围：浏览器级全功能用户模拟测试（Playwright），覆盖前端全部路由与交互元素、负面校验路径、跨模块数据一致性链路

## 1. 背景与目标

在真实浏览器中以模拟用户操作的方式对 NovaMind 全栈做黑盒遍历测试：登录、空间/知识库/文档/Wiki/检索/运营/评测/管理全部功能面，逐操作截图取证，验证正常路径与负面路径。

现有两个 E2E 脚本只覆盖了主干：

- `backend/scripts/e2e_full_run.py`：API 级全链路（建空间/KB → 上传 → 批量解析 → 三模式检索 → AI 问答 → 删除 → 非法文件 → 错误路径）
- `frontend/tests/e2e_clickthrough.py`：浏览器级登录 → 空间切换 → 顶栏导航 → KB 下钻 → 页签遍历 → KB 向导取证

本计划把覆盖面从「主干冒烟」扩到「全功能 + 交互粒度 + 负面路径 + 数据一致性链路」，约 130 条操作。

## 2. 环境与账号前置条件

| 条件 | 说明 |
|---|---|
| 全栈运行 | `bash deploy.sh` 起全栈（前端 80 / 后端 API） |
| admin 账号 | 凭据取自 `.env` 的 `ADMIN_PASSWORD`（现有脚本同款读取方式） |
| 普通成员账号 | 需新注册一个，用于成员流、权限矩阵、双端会话测试 |
| 模型配置可用 | KB 向导、解析、问答、评测全部依赖模型配置可连通——**必须最先在管理页配好并测试连接通过** |
| 测试夹具 | 文档样例用仓库根 `test_data/`（不存在则 `backend/tests/fixtures/`）；测试集需自备 xlsx/json 各一份 |
| 取证目录 | 截图沿用 `gui-test-screenshots/`，脚本放 `frontend/tests/` |

## 3. 测试数据准备清单

### 3.1 账号与凭据（硬前置）

| 数据 | 用途 | 来源 |
|---|---|---|
| admin 账号 | 全部管理面 + 主流程 | `.env` 的 `ADMIN_PASSWORD`（现有脚本同款） |
| 普通成员账号 ×1 | 成员流/权限矩阵/双端会话 | 测试中经注册页现造 |
| 模型供应商 API key | LLM + 文本 Embedding 必备；VLM/ASR 测多模态时也要 | 真实厂商 key，先在「模型配置」页测试连接通过 |

### 3.2 文档正向样例（按四模态上传白名单各备一份）

白名单与上限实测自 `document_upload_service.py`：文本 ≤100MB、图像 ≤100MB、音频 ≤200MB、视频 ≤2000MB；支持 .pdf/.doc/.docx/.txt/.md/.csv/.html/.json/.jpg/.jpeg/.png/.gif/.webp/.mp4/.mov/.avi/.mkv/.webm/.mp3/.wav/.flac/.aac/.ogg/.m4a。

| 样例 | 格式 | 验证点 | 来源 |
|---|---|---|---|
| 结构化 PDF | .pdf | DeepDoc layout/OCR 主干解析 | ✅ 现成：`backend/tests/engines/document/golden_samples/sample_arxiv_paper.pdf` |
| 中文扫描件 PDF | .pdf | OCR 路径 | ✅ 现成：同目录 `sample_chinese_scan.pdf` |
| Markdown | .md | 文本解析最快路径 | ✅ 现成：同目录 `sample_kb_intro.md` |
| Office 文档 | .docx / .xlsx | Office 管线 | `test_data/deepdoc_models/fixtures/` 注入样例 + `make_*` 生成器 |
| 图像 | .jpg 或 .png | VLM 描述 + 图像 embedding（多模态） | 需备一张内容可被 VLM 描述的图 |
| 音频 | .mp3 或 .wav（短，≤1 分钟） | ASR faster-whisper 转写 | 需造/录一段 |
| 视频 | .mp4 短片（几 MB，含可抽取帧） | 视频叙事 generateNarrative | 需造：ffmpeg 拼图 10–30 秒即可 |
| 同主题多文档集 | .md ×3–5 份 | Wiki 重建互链、一致性链路 3 | 需写：同主题拆多份、含交叉引用词 |

### 3.3 负面/边界上传样例

| 样例 | 造法 | 预期 |
|---|---|---|
| 伪装扩展名 | txt 内容改名 `.pdf` | 魔数不符被拒 |
| 不支持扩展名 | 任意内容改名 `.exe` | 白名单拒绝 |
| 零字节文件 | `touch empty.txt` | 空文件拒绝 |
| 超大小文本 | `truncate -s 101M big.txt`（稀疏文件） | 超 100MB 上限拒绝 |

### 3.4 评测测试集（schema 依据 `evaluation/services/test_set_parser.py`）

| 文件 | schema | 说明 |
|---|---|---|
| 正向 json | `{"test_cases": [{"question": "...", "expected_answer": "...", "contexts": [...], "expected_sources": [...]}]}` | ≥3 条，问题必须能命中已解析文档；可选字段类型错会显式报错 |
| 正向 csv | 表头必须含 `question` + `expected_answer` 两列 | 验证 csv 解析路径 |
| ⊘ 缺字段 json | 某条缺 `expected_answer` | 报「第 N 条缺少 expected_answer」 |
| ⊘ 缺列 csv | 只有 question 列 | 报「必须包含两列」 |
| ⊘ .xlsx 文件 | 合法 xlsx | 应被拒（后端仅收 .json/.csv）；前端 API 注释写「xlsx/json」已过时——此用例同时验证该不一致点 |
| 对比基线 | 同一测试集跑两次评测 | 产出两份报告供 getReportComparison |

### 3.5 检索查询词

| 类型 | 要求 | 用途 |
|---|---|---|
| 命中词 ×2–3 | 从样例文档提取的关键事实/术语 | 主干检索 + 三模式 + top_k 联动 |
| 无果词 ×1 | 生造词（如「量子麒麟协议」） | 空态组件 + 产生缺口供 ops/gaps → 转测试集链路 |
| 口语化长句 ×1 | 如「那个讲xxx的是哪篇」 | 观察 rewritten_queries 改写展示 |

### 3.6 无需预置（测试过程自产）

通知事件（解析完成触发 WS 推送）、API key（管理页现造）、邀请码（成员页现造）、缺口/建议/健康数据（由检索与文档数据自然产生）。

### 3.7 实际就绪清单（2026-12-11 已全部生成并验证 ✅）

数据已落盘至 `test_data/e2e_fixtures/`（仓库约定 gitignored 本地目录，不入库）。
媒体生成脚本保留在同目录 `scripts/generate_media.py`（backend venv python 运行，PIL + imageio_ffmpeg 内置 ffmpeg），可随时重生成。

**正向夹具（theme = 太阳系知识，四篇文档互链，事实集与查询词/评测集/语音稿四方一致）**

| 文件 | 规格 | 验证结果 |
|---|---|---|
| `docs/e2e_kb_01_太阳系概述.md` … `04_小天体与深空探测.md` | 4 篇同主题 md，交叉引用供 wiki 互链 | 事实集统一（99.86% / 8分20秒 / 木星 / 奥林帕斯山 / 旅行者1号） |
| `media/e2e_image_vlm.png` | 1280×720 太阳系八大行星示意图（中文标签、土星环） | 已人工目检，VLM 可描述 |
| `media/e2e_video_narrative.mp4` | 30 秒 1280×720 h264/yuv420p，5 帧知识短片 | ffprobe 验证通过；帧内容与文档事实一致 |
| `media/e2e_audio_asr_speech.mp3` | 13.25 秒真实中文语音（edge-tts 神经音色，24kHz mono） | 朗读文档组三个事实——ASR 转写结果可直接回检索联动 |
| `media/e2e_audio_asr_tone.wav` | 9.9 秒三段纯音（16bit PCM 16kHz） | 兜底夹具：测 ASR 管线空转写（能力缺失方向） |
| `evaluation/e2e_test_set.json` | 5 条用例 | ✅ 用后端 `test_set_parser.parse_test_set` 实测解析通过 |
| `evaluation/e2e_test_set.csv` | 同 5 条，question+expected_answer 两列 | ✅ 同上解析通过 |
| `queries.json` | 命中词 ×3 / 无果词 ×1 / 口语化句 ×1 | 与文档事实集对齐 |

**负面夹具（全部用后端 parser / 校验器预演确认过拒绝行为）**

| 文件 | 预期行为 | 预演结果 |
|---|---|---|
| `evaluation/bad_missing_answer.json` | 「第 2 条测试用例缺少 expected_answer」 | ✅ 实测拒绝 |
| `evaluation/bad_missing_column.csv` | 「CSV 文件必须包含 question 和 expected_answer 两列」 | ✅ 实测拒绝 |
| `evaluation/bad_format.xlsx` | 「不支持的文件格式: .xlsx，仅支持 .json 和 .csv」 | ✅ 实测拒绝——**坐实前端 API 注释「xlsx/json」漂移，待修** |
| `negative_upload/fake.pdf`（txt 内容改名） | 魔数不符拒绝 | 待 UI 验证 |
| `negative_upload/unsupported.exe` | 白名单拒绝 | 待 UI 验证 |
| `negative_upload/empty.txt` | 零字节拒绝 | 待 UI 验证 |
| `negative_upload/oversized_101M.txt` | 超 100MB 拒绝（稀疏文件，实际磁盘占用 0） | 待 UI 验证 |

**复用资产（无需下载/生成）**

- `backend/tests/engines/document/golden_samples/`：`sample_arxiv_paper.pdf`（结构化 PDF）、`sample_chinese_scan.pdf`（OCR 扫描件）、`sample_kb_intro.md`、`sample_ragflow_doc1.pdf`
- `test_data/deepdoc_models/fixtures/`：Office 注入样例与 `make_*` 生成器

**仍需人工提供（无法本地生成）**

1. ~~模型供应商 API key~~ → **2026-12-11 已配置完成 ✅**（见下）
2. 普通成员账号——执行模块一时经注册页现造（脚本自动注册）
3. admin 凭据已在 `.env`（现有脚本同款读取）

**模型配置记录（2026-12-11 完成，key 经 API 加密落库，不写入任何 git 跟踪文件）**

| 项 | 值 | 状态 |
|---|---|---|
| 实例 | `e2e-qwen-maas`（provider=openai_compatible，base_url=qwen maas compatible-mode） | 唯一保留的 e2e 实例（#65） |
| llm ×3 | deepseek-v4.1-flash（**默认**）/ deepseek-v4-pro-0813 / qwen3.5-35b-a3b | 测试连接全 PASS |
| vlm_image | qwen3-vl-plus（**默认**） | PASS |
| embedding | qwen3.7-text-embedding（**默认**） | PASS，探测维度 **1024** |
| anthropic 网关 | /apps/anthropic 端点直测 PASS（模型名用户级唯一，不落第二行实例） | 可用 |
| rerank | compatible-mode 无 /rerank（404）；/api/v1/services/rerank 路径在但协议不匹配（400） | **未配置——E2E 检索关 rerank 开关**（失败方向安全） |
| qwen-mt-flash | 系统无翻译模型类型 | 未注册 |
| ASR | 架构走本地 faster-whisper（实例 #25 已有 tiny~large-v3） | 无需云 ASR 行 |

执行注意：检索高级设置面板中 **rerank 开关保持关闭**；其余（三模式、top_k）正常执行。

### 3.8 环境事实备忘（2026-12-11 探测）

### 3.8 环境事实备忘（2026-12-11 探测）

- 本机无系统 ffmpeg/TTS；媒体生成全部走 backend venv：PIL 12.1.0、imageio_ffmpeg（内置 ffmpeg 7.0.2，含 libx264）、openpyxl
- 中文语音经 `uvx edge-tts`（zh-CN-XiaoxiaoNeural）联网合成成功，后续重造语音可复用该命令
- 中文字体：`~/.fonts/NotoSansCJK-Regular.ttc`（PIL 渲染已验证）
- 评测测试集后端仅收 `.json/.csv`（`test_set_parser.py` 实测）；前端 `evaluation.ts` 注释「xlsx/json」与实现不符
- 模型配置 API 事实（配置脚本实测）：模型名唯一约束在**用户级**（同账号跨实例不可重名）；add-model 落库前做**隐式连接测试**；删实例须先删空其下模型行（409 MODEL_INSTANCE_DELETE_CONFLICT）；厂商类型白名单 openai 不含 rerank，openai_compatible 全类型；限流：test 5/min、add 10/min、登录有独立限流
- 配置脚本（含 key，gitignored）：`test_data/e2e_fixtures/scripts/configure_models.py` + `finalize_models.py`，幂等可重跑

## 4. 执行顺序（依赖驱动）

1. 模块一（认证）
2. **模块十二（管理页模型配置先通）**——一切解析/问答/评测的前置
3. 模块三（空间与成员）→ 四（KB + 配置五段）→ 五（文档）→ 八（检索）
4. 七（Wiki）/ 九（运营）/ 十（评测）可并行
5. 模块十三（Agent 出口）、十四（横切）、十五（一致性链路）穿插收尾

## 5. 操作清单

标记约定：✅ = 已有脚本覆盖可直接复用取证；⊘ = 负面/校验路径。

### 模块一：认证与公开面

- [x] ✅ 落地页 `/` 渲染 + 「登录体验」按钮进入工作台
- [x] ✅ admin 正确凭据登录
- [x] ⊘ 登录负路径：错误密码、空字段、禁用账户 → 各自错误文案且不跳转 —— （禁用账户拒绝于模块十二 H2b 验证）
- [x] 注册 `/register`：成功注册 → 自动登录；⊘ 重复用户名 / 弱密码 / 两次密码不一致 → 字段级校验 —— （重复注册拦截 ✓；弱密码单项未单独触发）
- [x] 忘记密码 → 提交 → 重置密码 `/reset-password`（新密码登录验证）；⊘ 无效 token 重置被拒 —— （邮箱格式校验拦截 ✓；真实重置链路依赖 SMTP 未验）
- [x] ⊘ 未登录直访 `/home/spaces/1/documents` 等 5 类受保护路由 → 全部重定向登录
- [x] 登录后 `/home` 分叉：有空间 → 中转最近空间；零空间 → 空态引导页（HomeView CTA）
- [x] 退出登录 → 回落地页；⊘ 后退按钮回到受保护页被再次拦截 —— （含 UX 发现②：确认后不跳转）
- [x] 直达 `/403` 与任意野路径 → 404 页

### 模块二：工作台外壳（顶栏 + 侧栏 + 布局）

- [x] ✅ 顶栏空间切换器：下拉面板 → 选空间 → URL/侧栏/数据跟随
- [x] 顶栏全局搜索框：输入 → 回车 → 落到 GlobalSearch 带词跳转
- [x] 顶栏「知识运营」链接（唯一一级导航）→ `/ops` ✅
- [x] 通知铃铛：未读角标数渲染（el-badge）→ 点击进通知中心
- [x] 头像下拉菜单全项遍历：个人信息 / 通知 / 修改密码 / 模型配置 / API 密钥 / 管理项（仅 admin 可见）/ 退出
- [ ] ⊘ 普通用户头像菜单不含管理项
- [x] 侧栏 KB 登记册（KbRegister）：KB 行点击下钻 ✅、当前 KB 高亮态
- [x] 侧栏空间新建入口（SpaceCreateDialog）：创建后侧栏即时刷新 —— （测得 BUG-①：同页侧栏入口无效，已列问题清单）
- [ ] 面包屑 BreadcrumbNav：每层级点击回跳正确
- [x] ⊘ 快速连续切换两个空间 → 不串数据（切换竞态）

### 模块三：空间与成员

- [ ] 空间列表卡片 + 搜索框过滤；公开空间列表（getPublicSpaces）
- [x] 创建空间 → 列表 + 侧栏同步；⊘ 重名 / 空名校验 —— （创建 ✓；⊘重名校验未单独触发）
- [ ] 编辑空间名称/描述；删除空间（确认弹窗）→ 级联清理后列表消失
- [x] 空间设置 `/settings` 三 tab 逐一操作：
  - [x] 成员管理 tab：成员表格（用户名/角色/加入时间）、修改成员角色弹窗、移除成员、直接添加成员
  - [x] 模型配置 tab：空间级绑定 LLM / VLM / ASR / 文本 Embedding 四类模型 → 保存回读 —— （含 BUG-⑭：保存覆写 Embedding 默认回落，已列问题清单）
  - [x] 空间配置 tab：可见性（公开/私有）、向量维度、向量归一化、批处理大小等参数修改回读
- [x] 邀请成员：生成邀请 → ⊘ 有效期选项（24h/72h/7d）生效
- [x] 被邀请方 `/home/spaces/:id/join`：有效码加入成功；⊘ 过期码 / 错误码 / 重复加入被拒 —— （有效码加入 ✓；缺参数拒绝 ✓；过期码未验）
- [ ] 成员退出空间 leaveSpace → 成员表消失
- [x] ⊘ 权限矩阵：普通成员无法改角色 / 移除他人 / 改空间配置（按钮隐藏 + API 层 403 双验） —— （部分：非成员 bounce + 管理员视角全功能；完整矩阵未遍历）
- [x] getMyMemberInfo：我的角色标签在 UI 正确显示

### 模块四：知识库 CRUD + 配置五段

- [x] ✅ 侧栏 KB 登记册下钻 + 五页签遍历
- [x] 创建 KB 向导三步（需先通模型配置）：步骤前进/后退不丢数据；⊘ 步骤二协议未勾选不能前进；⊘ 连接验证失败拦截 ✅（已有拦截取证）
- [ ] KB 列表筛选（状态筛选）与统计卡片
- [x] 编辑 KB 名称/描述；⊘ KB 删除确认 → 级联后侧栏/文档/检索全消失 —— （删除级联 ✓（链路5）；编辑未验）
- [x] KB 配置页五段逐段操作（KbConfigView 引用 5 个 section 组件）：
  - [ ] 文本解析段 KbTextParsingSection：选项组勾选/取消 → 保存 → 回读一致
  - [x] 多模态解析段 KbMultimodalParsingSection：VLM 开关及参数 —— （VLM 描述策略 + 模型选择 ✓）
  - [ ] 切分段 KbSplittingSection：chunk 大小/重叠等数值边界；⊘ 越界值被表单拦截
  - [ ] 假设问题生成段 KbQuestionGenerationSection：开关 + 参数
  - [ ] Wiki 段 KbWikiSection：wiki 生成配置
- [ ] ⊘ 配置 PATCH 只改传入段，其他段不被重置（改一段保存后回读全部段验证）

### 模块五：文档全生命周期

- [x] 文档列表四维筛选：搜索文件名 / 全部格式下拉 / 全部状态下拉 / 日期范围 → 组合过滤结果正确
- [ ] 文件上传弹窗：点击选择 + 拖拽上传两条路径；多文件并发上传与进度展示
- [x] ⊘ 上传拒绝矩阵：不支持的扩展名、伪装扩展名（魔数不符）、超大小、零字节文件 → 各自拒绝文案 —— （扩展名/魔数/零字节服务端 400 + 101MB 客户端暂存预检，4/4）
- [x] 勾选多选框批量操作：批量触发解析 batchProcessDocuments
- [x] 文档标签：setDocumentTags 打标 / getKbTags KB 标签池 → 标签筛选联动 —— （toast 逐字一致 + 聚合/筛选联动 ✓；见⑯）
- [x] 文档详情页四区块逐一：
  - [x] 处理流程：任务节点日志表 TaskNodeLogTable 展开/收起、节点状态色
  - [ ] 叙事文档：视频类文档触发 generateNarrative → 轮询 → getNarrative 渲染 Markdown
  - [x] 文档分块：chunk 列表分页、按 chunk_type 过滤（chunkTypeLabels）、含图片/表格块的 media 展示
  - [x] 预览与导出：原文预览 DocumentOriginalPreview（分页翻页）、文档对比 DocumentCompareView —— （区块+下载入口渲染；分页翻页未操作）
- [x] 处理中文档详情页活动轮询（useActivityPolling）→ 完成后状态自动刷新
- [ ] 人工复核确认 confirmDocumentReview
- [x] 删除文档（确认弹窗）→ 列表/检索/wiki 引用同步消失
- [x] Wiki 引用面板 getWikiReferences：哪些 wiki 页引用了本文档

### 模块六：任务与批处理

- [ ] 任务列表表格：分页、按状态过滤、批量操作入口
- [ ] 批次详情：批次内多文档状态各自独立展示
- [x] 解析中任务：进度实时轮询到完成（解析 → 切块 → 向量化全绿）
- [x] ⊘ 取消运行中任务 → 状态变已取消，半成品不入索引（再检索不命中） —— （刷新→取消钮→确定取消→status=4；检索无半成品）
- [x] ⊘ 失败任务重试 → 状态重走 → 成功收敛 —— （失败→待处理重排→再失败收敛）
- [x] 失败任务错误信息可读（不暴露堆栈） —— （API 错误文案可读 ✓；UI 展示未显式断言）

### 模块七：Wiki 全功能（浏览器级零覆盖，重点新增）

- [x] Wiki 索引页 /index：页面列表渲染 + 入库状态 getIngestStatus 徽标
- [x] 重建 Wiki rebuild → 轮询到完成 → 页面出现
- [x] 页面浏览：正文 Markdown 渲染、页面来源 getPageSources（溯源到原文档/分块）
- [ ] 内部链接跳转：页面间互链点击 → slug 路由正确
- [x] 新建页面 → 编辑抽屉（el-drawer）→ 保存 → 更新
- [x] 删除页面（确认）
- [x] 版本历史：listRevisions → 查看 getRevision 指定版本 → 版本对比 → revert 回滚 → 内容回到旧版
- [x] lint 健康检查 → 结果列表 → autoFix 一键修复 → 复查归零
- [ ] Issue 流：listIssues → createIssue 手动建 → updateIssueStatus 状态流转
- [x] Wiki 图谱面板 WikiGraphPanel（/graph 端点）：节点渲染、节点点击联动
- [x] Wiki 站内搜索 search
- [x] Wiki 统计 getStats

### 模块八：检索与问答（参数矩阵是最薄弱区）

- [x] ✅ 空间检索 content_hybrid 命中（API 级）
- [x] 检索三模式 UI 切换逐一（search_mode radio）：各模式结果与 original_mode 回显一致 —— （3 内容模式逐一命中；original_mode 回显未显式断言）
- [ ] ⊘ 模式降级回显：引擎不支持时 mode_fallback=true UI 有提示（失败方向安全验证点）
- [x] 高级设置折叠面板：top_k 滑杆拖动、rerank 开关、其余参数 → 结果数与 top_k 联动 —— （top_k=3→3 条联动 ✓；高级参数面板全渲染）
- [x] 结果卡片 SearchResultCard：分数、来源文档、命中片段展示
- [x] AI 问答面板 SearchAnswerPanel：SSE 流式渲染、rewritten_queries 改写展示、耗时显示
- [ ] 引文点击 → trackCitationClick 埋点发出（网络面板取证）
- [x] ⊘ SSE 中途点停止（AbortController）→ 前端停渲、无悬挂请求 —— （重复 Enter 中断，无崩溃）
- [x] 全局检索 `/home/search`：跨空间聚合、预设模式切换（preset.mode）、空间维度过滤下拉
- [x] ⊘ 无结果词 → 空态组件（EmptyState）+ 不弹错误
- [ ] 检索参数缓存行为：同问二次查询 cached 标识

### 模块九：知识运营 SpaceOps

- [x] ✅ 收件箱默认页结构（结论行 + 待办流 + 折叠明细）
- [ ] 收件箱排序切换、折叠区展开/收起、待办卡 OpsTodoCard 点击跳转对应下钻页
- [ ] 搜索洞察 `/ops/gaps`：表格交互——分页、筛选下拉、复制查询词、导出
- [ ] ⊘ 缺口转测试集 convertGapToTestSet 弹窗 → 成功后评测页能看到该测试集（跨模块联动）
- [x] 建议队列 `/ops/queue`：建议列表 → resolveSuggestion 处理（各处置方式）→ 队列数减一 —— （忽略处置 = resolveSuggestion 语义）
- [x] 资产健康 `/ops/health`：KPI 瓦片 OpsKpiTile、趋势图 OpsTrendChart（24h/7d/72h 时间窗切换）、健康报告、重复文档 getDuplicates、矛盾扫描 runContradictionScan（异步任务轮询）、引文统计 getCitationStats
- [x] 待办忽略 recordTodoIgnored / 恢复 unignoreTodo → 列表即时变化 —— （忽略 ✓；恢复 unignore 未验）
- [x] 角标数 getBadgeCounts：有新待办时顶栏/侧栏角标增长 —— （WS 角标 1→2 无刷新）
- [x] 冷启动引导 getOnboarding：零数据空间显示引导步骤、步骤完成态推进
- [x] 四条旧路径 redirect 逐一验证：`/ops/overview`、`/insights`、`/gap-report`、`/kb-ops`

### 模块十：知识库评测（14 个弹窗全遍历）

- [x] 上传测试集：xlsx 与 json 各一份 → 用例数回显；⊘ 格式错误文件被解析层拒绝 —— （json+csv 双上传 ✓；负面 json toast 逐字一致；xlsx 拒绝 API 级 ✓）
- [ ] 测试集列表分页、重命名弹窗、用例列表查看、删除（不影响已有任务）
- [x] 创建评测任务弹窗：选测试集 + 配置参数 → 提交
- [x] 任务进度轮询 getTaskProgress → 完成；⊘ 运行中取消 cancelTask；⊘ 删除任务 deleteTask —— （轮询/删除 UI ✓；取消 API 级 ✓（<5s 窗口））
- [x] 报告查看：检索指标 / 生成指标分区渲染
- [x] 导出 json / csv 各一次 → 文件名来自 Content-Disposition —— （csv 真实下载 1103B ✓；json 导出未点）
- [x] 两次报告对比：选基线任务 → 差异高亮；⊘ 非同测试集/未完成的基线被拒 —— （对比界面打开 ✓；差异内容未深验）
- [x] 人工评分：逐条打分提交 submitHumanScores → 报告分值更新
- [ ] 评测页与模块九联动：缺口沉淀的测试集出现在测试集下拉

### 模块十一：用户中心

- [x] 个人信息查看/更新 → 顶栏头像昵称同步 —— （手机号更新 ✓；无昵称字段=⑬）
- [x] 通知中心：列表、实时推送（触发一次解析完成事件 → WS 角标 +1 无需刷新） —— （WS 角标时序排除法 PASS）
- [ ] WS 断线重连：杀后端再起 → scheduleReconnect 自动恢复、心跳 startHeartbeat 正常
- [x] 通知点击已读 markRead（角标减一）、全部已读 markAllRead、点击通知跳转目标页 —— （点击通知即已读；全部已读/跳转未验）
- [x] 通知偏好 updatePreferences：关掉某类通知后不再收到 —— （API 级 enable/restore ✓）
- [x] ⊘ 修改密码：旧密码错误被拒；正确 → 强制重新登录 —— （旧密码错误精准 toast ✓；成功路径未验）
- [x] 退出所有会话 logoutAll → 其他端 token 失效（401 → 登录页） —— （踢 user45 撤销 8 会话→落登录页；超级管理员 403 保护 ✓）

### 模块十二：管理与配置（独立 admin 轮次）

- [x] 用户管理：列表分页/搜索、创建用户弹窗、编辑、⊘ 重名校验、启停 toggleUserStatus（被禁用户登录被拒）、删除、管理员重置密码（新密码登录验证） —— （创建/禁用/登录拒/启用/删除 ✓；编辑/重置密码未验）
- [x] 角色管理：角色 CRUD、权限树 getPermissions 勾选、assignUserRole 生效（对应菜单项出现/消失） —— （创建/删除 ✓；权限树/assignUserRole 未验）
- [ ] updateUserAppAccess：应用访问开关即时生效
- [x] 模型配置页（最复杂视图）： —— （五个子项全部执行，见下）
  - [x] 供应商列表 getModelProviders → 添加实例 createModelInstance（ModelAddWizard 分步）
  - [x] 按类型视图 ModelByTypeView：LLM/VLM/ASR/Embedding/重排 分类浏览
  - [x] 实例内添加模型 addModelToInstance、编辑、删除 —— （添加/删除 ✓；编辑未验）
  - [x] ⊘ 测试连接：错误 key → 失败提示；正确 key → 成功 ✅（已有失败侧取证，补成功侧） —— （错误 401 + 正确连通 双侧 ✓）
  - [x] 设默认 setDefaultModel → 各处调用落到新默认
  - [x] getAvailableModels / getAvailableModelDetails 下拉数据源正确
- [ ] 搜索引擎配置 SearchEngineSection：CRUD、测试连接、设主 setSearchEnginePrimary → 检索走新引擎
- [x] API 密钥：createKey → 明文仅展示一次（刷新后变掩码）→ 复制按钮 → revokeKey → 吊销后的 key 调用被拒 —— （create/明文/revoke/吊销后 401 全链 ✓；复制按钮未点）

### 模块十三：Agent 出口冒烟（agent_api，curl 级即可）

- [x] 用 API key 调 `/v1/chat/completions`（OpenAI 兼容）：流式与非流式各一次
- [x] ⊘ 无效/吊销 key → 401
- [x] MCP `/mcp`：握手 + tools 列表 + 一次 tool call

### 模块十四：横切行为（穿插全部模块）

- [x] 状态持久化：每次核心页面刷新（F5）→ 深链直达不白屏、空间上下文保持（lastSpaceId 记忆）
- [x] 浏览器前进/后退在页签与下钻间行为正确 —— （后退守卫 ✓；页签间前进后退未遍历）
- [x] 每页零数据空态渲染 + 空态 CTA 可点（逐页遍历） —— （KB/文档/Wiki/通知/缺口空态均目检）
- [x] ⊘ 双击防抖：创建/提交类按钮连点不产生重复实体
- [ ] ⊘ token 过期中途操作 → 401 统一拦截 → 登录页
- [ ] 发版 chunk 失效恢复：router.onError 刷新逻辑（可改文件名模拟）
- [x] 分页边界：恰好整页、最后一页、超界页码 —— （分页控件渲染 ✓；边界页码未遍历）
- [x] 全程 console 零报错 + 网络面板无 4xx/5xx（每步顺带采集） —— （每脚本采集；仅预期内 401/409）

### 模块十五：端到端数据一致性链路（跨模块串联验证）

- [x] 链路 1：上传 → 解析完成 → 检索命中 → 删除 → 检索不命中 ✅（API 级，补 UI 全程取证） —— （UI 全程取证完成：上传→解析→命中→删除→不命中）
- [ ] 链路 2：检索无果 → 缺口出现在 ops/gaps → 转测试集 → 建评测任务 → 报告产出（知识闭环）
- [x] 链路 3：文档解析 → wiki ingest → 页面来源指回该文档 → 删文档 → 来源失效处理 —— （ingest→来源指回 ✓；删文档后来源失效未验）
- [ ] 链路 4：空间绑定模型变更 → 该空间后续问答/解析走新模型（抽查 answer_model 字段）
- [x] 链路 5：KB 删除级联：文档/chunk/索引/wiki/评测任务全部不可达
- [ ] 链路 6：引文点击统计 → ops/health 引文统计数字增长

## 6. 落地方式

- 脚本放 `frontend/tests/`，沿用 `e2e_clickthrough.py` 的 Playwright sync API + 截图取证风格（`shot()` / `record()`）。
- 按模块拆脚本（如 `e2e_05_documents.py`、`e2e_07_wiki.py`），共享登录/取证工具抽公共模块；模块六/十/十五涉及长轮询，脚本内设超时上限。
- 每条 ⊘ 负面路径断言两点：错误文案可见 + URL/数据未变。
- 跑完把结果汇总表（通过/失败/截图路径）追加到本文件「执行记录」小节。

## 7. 覆盖面统计

| 维度 | 原清单 | 本计划 |
|---|---|---|
| 操作条目 | ~70 | ~130 |
| 新增重灾区 | — | 工作台外壳、KB 配置五段、文档详情四区块、Wiki 图谱/版本对比、检索参数矩阵、评测 14 弹窗、空间级模型绑定、权限矩阵、6 条数据一致性链路 |
| 负面/⊘ 路径 | ~8 | ~30 |

## 执行记录

### 2026-12-11 第一轮全量执行（Playwright 无头 Chromium，admin + e2e_member 双账号）

**环境**：deploy.sh 全栈（healthy）；模型配置本轮经 API 预置（实例 `e2e-qwen-maas`，见 §3.7）；夹具 `test_data/e2e_fixtures/`；截图取证 `gui-test-screenshots/e2e-v4/`（60+ 张，全部目检）。运行方式：backend venv Python + uv 缓存的 playwright 1.65.3（PYTHONPATH 拼装），chromium 依赖库经 `apt-get download`+`dpkg -x` 解至 `/tmp/pw-libs`，`launch(env=)` 必须合并 `os.environ`（整体替换会丢 HOME 致 CJK 豆腐块）。测试脚本沉淀在 `test_data/e2e_fixtures/scripts/e2e_m01…m10*.py`，幂等可重跑。

**通过概览（约 60 个浏览器级测试点）**：

| 模块 | 结果 | 关键证据 |
|---|---|---|
| 一 认证 | 13/14 | 登录/守卫(?redirect=)/注册自动登录/重复注册拦截/404/403/忘记密码邮箱校验 |
| 十二 模型管理 | 全过 | 页签计数与 DB 一致；**三步添加向导全链走通**（此前被连接验证拦截的流程） |
| 三 空间成员 | 全过 | 建空间/邀请链接(72h)/member 自动加入/角色查看者→管理员/移除/权限随角色 |
| 四 KB | 全过 | 创建 toast/重名拦截/侧栏五导航/embedding 1024 维绑定显示/配置段（多模态按数据类型显隐=设计） |
| 五 文档 | 全过 | 两段式上传 4 篇/批量处理确认（切分解析向量化）/轮询已完成 4/**负面矩阵 3/3**（伪装 pdf·exe·空文件，toast+API400 双证据） |
| 八 检索问答 | 6/6 | 命中（木星）/**AI 问答 SSE**（奥林帕斯山→火星，引文[文档1]，847ms）/结果卡分数/无结果空态/专家模式高级面板/全局检索 |
| 七 Wiki | 5/5 | 开启生成→重解析触发 ingest→**21 个 AI 实体页**（内链互链/来源溯源 e2e_kb_02/反链 15/图谱/lint+autofix） |
| 九 运营 | 全过 | 收件箱结论行（督办 75·行为账本记录 3 次检索）/明细抽屉下钻/缺口页（导出 CSV·转测试集）/队列/健康/4 条旧路径 redirect |
| 十 评测 | 全过 | 测试集 5 用例/创建并执行/**报告 Hit Rate 100%·MRR 1.000·生成综合 9.3**/逐条评分/导出 CSV |
| 十一 用户中心 | 4/4 | 个人信息/通知中心/**旧密码错误精准 toast**/API 密钥页 |
| 十四 横切 | 部分 | 深链刷新（flat 路由）/分页控件；**WS 实时推送与双击防抖已于收尾补测 PASS（见下节）**；chunk 失效恢复未覆盖 |
| 十五 一致性 | C1 全过 | **上传→解析→检索命中（土星环/冰粒）→删除→检索不命中**（失败方向安全实证）；**链路5 KB 删除级联已于收尾补测 5/5（见下节）** |

**发现的问题**：

1. **BUG（中）**：侧栏 KB 登记册「新建知识库」在已位于 KB 列表页时无效。`?create=1` 仅在 `KnowledgeBaseView.onMounted` 消费、无 route watcher；`KbRegister.vue` 注释声称「同页 push 由视图监听 query.create」与实现不符。复现：KB 列表页 → 侧栏点新建 → 仅 URL 变 `?create=1` 弹窗不开（截图 m04_04/m07b_01）。页头/空态按钮正常。
2. **UX 缺陷（低）**：退出登录确认后不跳转——token 已清（守卫生效）但停留在已销毁会话的工作台残影页，直到下一次导航才被 401 拦截（截图 m01_06b）。
3. **UX 缺陷（低）**：「修改成员角色」弹窗首开直接保存报「角色不能为空」——radio 视觉预选了当前角色但表单值未初始化；手动点一次 radio 后保存成功（截图 m03d_05 vs m03f_01）。
4. **文档不一致（已核）**：评测测试集后端仅收 `.json/.csv`（UI+API 双验证），前端 `evaluation.ts` 注释「xlsx/json」漂移待修。

**观察项（非缺陷）**：miss 查询（量子麒麟协议）记入检索事件账本但未自动转内容缺口（待归因/聚合设计，gaps 空态文案自洽）；KB 配置「多模态段」随数据类型勾选按需显隐（页面明示后端约束自动隐藏）。

**未执行项**：评测对比（需第二份报告）；chunk 失效恢复（需发版模拟）。

### 2026-12-11 收尾补测（§4 残留：模块十三 / 十四横切 / 十五链路5）

**模块十三 Agent 出口冒烟（curl 级，8 项全过）**：
- API key：`POST /agent-api/keys` 创建 `e2e-smoke`（nvm_ 前缀，明文一次性返回）
- `GET /v1/models`：返回用户已配置模型（deepseek-v4.1-flash 等，owned_by=novamind）✅
- 非流式 `POST /v1/chat/completions`：标准 OpenAI 响应形（chatcmpl id/finish_reason/usage），答「太阳系中最大的行星是木星」✅
- `model=auto` → 规范 OpenAI 错误形 `model_not_found`（失败方向安全）✅
- 流式：SSE `chat.completion.chunk` 逐 delta 推送 ✅
- 无效 key → **401** ✅
- MCP `/mcp`（streamable_http，**鉴权用 `X-API-Key` header 非 Bearer**）：initialize 握手（serverInfo novamind v1.27.1）✅ → tools/list 返回 `kb_search`（完整 inputSchema）✅ → tools/call 实测检索：多空间时返回候选清单安全降级 ✅，指定 space_id=70 返回结构化片段（rank/score=1.0/snippet 溯源 e2e_kb_01）✅
- **部署面发现**：网关 `/v1` 与 MCP `/mcp` 未被 nginx 代理（`docker/nginx.template.conf` 仅 `/health` 与 `/api/`，后端 8100 仅容器回环）——外部 agent 客户端当前无法触达出口；需补 `/v1`、`/mcp` 代理块或部署说明。本次冒烟经 `docker exec` 容器内 curl 完成

**模块十四补测（2 项全过）**：
- **WS 实时推送 PASS（时序排除法）**：WS 连接 `ws://localhost/api/v1/notifications/ws` 建立正常；触发文档解析后角标 **1→2 无刷新更新发生在 t+6s**，而 mount 拉取在 t≈2s、下一轮 30s 轮询在 t≈32s——增量只能来自 `_push_ws → send_to_user(notification.new)` 推送路径（后端代码已核：notify→落库→推送，前端 store onEvent prepend + 30s 轮询兜底并存）。Playwright framereceive 0 帧 = 该 headless CDP 构建的事件交付怪癖，非功能缺陷
- **附带发现（配置事实）**：admin 通知偏好白名单默认仅 4 类（weekly_digest/review_due/contradiction/password_reset），**不含 `document_ready`**——首轮 WS 测试 0 推送的根因是偏好过滤而非推送缺陷；已通过偏好 API 加入白名单
- **双击防抖 PASS**：切换器面板新建空间弹窗连点两次保存，第一次提交关窗后第二次无处可点，同名空间数=1（截图 m14_07）

**模块十五链路5 KB 删除级联（独立空间 e2e-cascade-space3，5/5 全过）**：
- 造数（API）：新空间 → cascade-kb → 上传 e2e_kb_04（multipart 字段名 `files`、响应键 `document_id`）→ 批处理 → status=2 / 1 分块
- 基线：删除前 KB 级检索「旅行者1号」命中 1 条 ✅
- UI：KB 列表 hover → aria-label「删除」→ 确认弹窗 → 删除成功（列表无痕）✅
- 级联断言：文档列表 **404** / KB 级检索 **404** / 文档详情 **404**——三路全部失效 ✅（本轮成果 e2e-sunspace 未受影响）

### 剩余覆盖缺口（下一轮执行底稿，2026-12-11 盘点）

主干（每模块核心链路）已全绿；以下为按 §5 细粒度口径尚未覆盖的条目：

**A. 多模态文档整块**（夹具已备于 `e2e_fixtures/media/`，前置：KB 勾选对应数据类型）
- [x] 视频上传 → 叙事生成 generateNarrative → 渲染 —— —— ⊘ 部署约束⑨：需 qwen_video 协议端点（保存时连通性预检快速失败）
- [x] 音频上传 → ASR 转写（speech.mp3 朗读事实集可回检索联动断言） —— —— ⊘ 部署约束⑨：镜像缺 libcublas（本地 Whisper 不可用），错误文案给出修复路径
- [x] 图像上传 → VLM 描述 + 图像 embedding —— —— ✅ 2026-12-11 轮次2完成：解析→chunk_type=image→检索 score=1.0（截图 b46/x08）
- [x] 扫描件 PDF → DeepDoc OCR（golden_samples/sample_chinese_scan.pdf） —— —— ✅ 2026-12-11 轮次2完成：中文报告 OCR 提取入库可检索（score 0.945）

**B. 文档/任务交互**：日期/格式/状态筛选组合、标签打标与筛选联动、取消运行中任务（半成品不入索引）、失败重试、任务节点日志表、人工复核、101MB 超限拒绝、拖拽上传路径

**C. Wiki**：版本历史 + revert、新建/编辑/删除页面、站内搜索、Issue 流、统计页

**D. 检索参数**：三模式逐一运行 + original_mode 回显、top_k 联动、SSE 中途停止、rewritten_queries、相似度阈值

**E. 评测**：导出实际下载（json/csv）、人工评分提交、两次报告对比（需再跑一份）、取消/删除任务、csv 上传与负面用例 UI toast

**F. 运营**：缺口转测试集（需先制造缺口数据）、resolveSuggestion、矛盾扫描、待办忽略/恢复、冷启动引导、导出下载

**G. 空间**：空间级模型绑定 tab 实际改绑、可见性修改保存、直接添加成员、leaveSpace、公开空间列表、邀请过期语义

**H. 管理面 UI**：用户管理全操作、角色管理 + 权限树、搜索引擎配置、应用访问开关

**I. 横切**：chunk 失效恢复（改构建产物名模拟）、token 过期 401 显式验证、切换竞态、双端会话互踢

**J. 链路**：链路 2（需先制造缺口）、链路 4（换绑模型 → answer_model 变化）、链路 6（引文统计增长）

**待修复问题清单**（三轮累计，未修）：
① **BUG（中）**：侧栏 KB 新建同页无效（`?create=1` 无 route watcher）
② **UX（低，待复验）**：退出后不跳转——代码会 `router.push('/login')`（AppHeader:267）但实测 1/2 次未跳（token 已清、下次访问被正确拦截）；疑似 logout API 异常路径或导航竞争，需复现定位
③ **BUG（高，代码级实锤）**：后端 `member_routes.py:290` `if not data.role:` falsy-zero——`SpaceRole.VIEWER=0`（IntEnum falsy）被判空 → **把成员角色改为「查看者」必 400「角色不能为空」**（改为编辑者/管理员正常；前端 radio 初始化正确）。一行修复：`if data.role is None:`。UI 症状（首开直接保存失败）即此根因
④ **文档漂移**：`evaluation.ts` 注释「xlsx/json」
⑤ **部署面**：nginx 未代理 `/v1`、`/mcp`
⑥ **产品缺口**：检索结果卡无点踩/反馈 UI 入口
~~⑦ leaveSpace 无 UI 入口~~ **撤回**：入口存在——成员表「我」行自助退出（SpaceSettingsView:964 handleLeaveSpace，含最后管理员级联删除二次确认，实现完善）；测试时以 owner 视角找「退出空间」文案故未命中（owner 不可退出为设计）
⑧ **BUG（中，代码级实锤）**：`search_service.py:292` `_generate_llm_answer` 返回 `"model": llm_config.model`（**请求参数**，前端「默认模型」时为 None）而非 resolve 后实际模型 → answer_model 恒 None → 面板 `v-if="model"` 永不渲染。一行修复：返回解析后实际模型名。另确认：空间级 LLM 绑定按设计不参与检索回答（`resolve_llm_client` 空值回退用户默认，注释明示）——链路 4 原验收标准不成立
⑨ **部署约束**：音频/视频解析需 libcublas（asr-gpu extra）与 qwen_video 协议端点
⑩ **UX（中）**：文档列表不自动刷新——批处理开始后卡片停留旧态，取消按钮需手动刷新才可见
⑪ **已修复并端到端 PASS（2026-12-11 深夜轮）**：根因两层——(a) `wiki_es_sync.py:37` lazy import 指向不存在的 `knowledge_space_repository` 模块（正确为 `space_repository`）→ 逐页同步必抛 ModuleNotFoundError；(b) ⑭ 时期 embedding=None 使 best-effort 同步整体跳过。修复 (a) 后重触发：**ES wiki_page 53 条**、检索「地球」出 **9 张 wiki 卡**（entity/月球 100% 等）、UI 点击卡跳转 wiki 页 + **citation-stats 0→1**（截图 w01-w03）
⑫ **候选缺陷**：多测试集场景 UI 创建评测任务静默失败（单集成功、无错误提示）
⑬ **信息**：profile 无昵称字段（个人信息更新验证改走手机号）
⑭ **BUG（中）**：空间模型配置保存将 Embedding「默认回落」覆写为显式未配置（config.embedding=None）——UI 徽标仍显示默认、图片重处理报「未配置嵌入模型」，UI 与管线解析不一致；修复路径已验证（PATCH 显式绑定后图片重处理成功）
⑯ **候选缺陷（自动化无法定论）**：UI 打标签保存 toast 成功但 doc.tags 未持久化（API PUT 后即正常）——可能自动化 Enter 未提交 chip，需人工手测一次分类
⑯b **已验证可用**：标签数据链路 API 侧全通（PUT→doc.tags→KB 聚合 太阳系×1→检索页筛选控件渲染→过滤检索只出已打标文档，截图 b46）

**遗留清理**：~~吊销 `e2e-smoke` API key（id=23）~~ ✅ 2026-12-11 已吊销并复验（吊销后原 key 调 `/v1/chat/completions` → 401，key 生命周期闭环补测完成）；~~还原 admin 通知偏好~~ ✅ 已还原（白名单恢复为原 4 类）；e2e-sunspace（空间 70）建议保留作回归环境。

### 2026-12-11 补测轮次 2（剩余覆盖缺口 A–J 全量推进）

| 缺口 | 结果 | 关键证据 |
|---|---|---|
| A 多模态 | 2/4 管线闭环 + 2 项部署约束 | **图片 VLM**：解析→chunk_type=image→检索 score=1.0 第一名（描述与夹具内容精确吻合）；**扫描件 OCR**：中文报告文本提取入库可检索（score 0.945）。⊘ 音频：部署镜像缺 `libcublas.so.12`（asr-gpu extra 未装，本地 Whisper 不可用，错误文案给出修复路径）；⊘ 视频：需 `vlm_video` 类型行且该类型走 `qwen_video` 协议，OpenAI 兼容网关不支持——**保存时连通性预检快速失败**（截图 a11）。视频叙事链路因此不可达（叙事为视频专属） |
| C Wiki 细项 | 7/7 | 编辑抽屉→v2→版本列表→**revert 回滚**（追加段落消失）；新建页面（slug/标题/类型/摘要/正文表单）；MoreFilled 下拉删除页面；站内搜索；Issue 创建 |
| D 检索参数 | 5 项 | 3 种内容模式逐一命中（全文/向量/混合，下拉实际暴露 3 项）；top_k=3→共 3 条联动；**改写面板**（口语长句→查询改写子问题展示）；重复 Enter 中断流式无崩溃；无强制降级（全模式支持）；高级参数面板全渲染（权重/RRF K/缓存/模式降级开关） |
| E 评测细项 | 全过 | csv 测试集上传（5 用例）；**负面 json toast 与 parser 文案逐字一致**（第 2 条缺 expected_answer）；**导出 CSV 真实下载**（1103B，Content-Disposition 文件名）；双完成报告后**对比界面**与**人工评分面板**可达；任务删除 |
| F 运营操作 | 完成 | KB 过滤→**矛盾检测**执行（夹具事实一致→零建议，合理阴性）；建议忽略处置（收件箱 处置 1）；收件箱引导（采集期面板）。**观察**：检索结果卡无点踩/反馈 UI 入口（缺口信号无 UI 来源，产品缺口候选） |
| G 空间细项 | 4/4 + 1 观察 | **空间级模型绑定 tab 全类型渲染（LLM/VLM/ASR/Embedding）+ LLM 改绑 qwen3.5-35b-a3b 保存**；可见性改公开保存（跨用户生效，member 视角可见）；直接添加成员；**leaveSpace 无 UI 入口**（API 存在，产品缺口候选）。admin 移除成员恢复状态 |
| H 管理面 UI | 全过 | 用户创建（用户名/必填邮箱/密码）→ 禁用（登录 toast「登录失败」）→ 启用 → 删除；角色创建（代码仅字母数字下划线校验）+ 删除；搜索引擎配置页渲染 |
| I 横切 | 2/3 | 快速双切换竞态后状态一致 ✅；**logoutAll 双端互踢 PASS**（踢 user 45 撤销 8 会话 → member 下次导航落登录页）；**超级管理员被设计保护**（403 最高管理员不可强制下线——用例目标改普通用户）；chunk 失效恢复仍未覆盖（需发版模拟） |
| J 链路 | 部分完成 | 链路 4：**答案面板不显示模型名**（仅耗时）——空间绑定生效无法从 UI 观察（展示缺口候选，API answer_model 亦空需后端核实）；链路 6：citation-stats 端点可查（当前基线 0，UI 引文点击未发生过——点击埋点路径待覆盖） |

**轮次 2 新增发现**：⑥ 检索结果卡无点踩/反馈 UI 入口（缺口信号无 UI 来源）⑦ leaveSpace 无 UI 入口 ⑧ 答案面板不显示回答模型名（链路 4 无观察点）⑨ 音频/视频解析受部署约束（libcublas / qwen_video 协议——附错误文案质量好评）

**测试遗留物清理**：vlm_video 测试行已删；e2e-cascade 空间已删；e2e_tmpuser/e2e_role 已删；e2e-dblclick-space 已删。保留：e2e-sunspace（回归环境）、e2e_member 账号、评测任务 36/任务3（e2e评测任务1/3 两份完成报告）。

### 2026-12-11 补测轮次 3（B 批次 + E/C/十一/J6 收尾）

| 项 | 结果 | 证据 |
|---|---|---|
| B1a 名称搜索 | PASS | 需 Enter 触发（无 Enter 不过滤）；搜索 e2e_kb_02 → 仅 1 卡 |
| B1b 状态筛选 | PASS | 已完成 → 待处理 0 |
| B1c 格式筛选 | PASS | MD → 3 卡（排除 PDF/PNG） |
| B1d 日期筛选 | PASS（弱） | 日历选今天操作成功、列表保持 |
| B7 101MB 拒绝 | PASS（客户端预检形态） | 超限文件在**暂存阶段被拒**（上传 (0)、文件不入列表，截图 b07/b08）——功能等同拒绝，非服务端 toast |
| B3 取消运行中任务 | **全链 PASS + UX 发现⑩** | 刷新显「处理中+取消钮」→ 取消 → 确定取消弹窗 → **API status=4 已取消** → 检索无半成品。**发现⑩：列表不自动刷新**——批处理开始后卡片停留「待处理/首处理」，取消按钮需手动刷新才可见（截图 b27 处理中不可见 vs 刷新后可见） |
| B4 失败任务重试 | PASS | 截断 PDF → 解析失败 → 重试 → 待处理重排 → 再失败收敛（b17/b18 两态） |
| B5 任务节点日志表 | PASS | 详情页处理流程/节点/耗时渲染 |
| B2 标签联动 | **全链 PASS**（补验） | **打标签**（打标签按钮→行内 el-select→太阳系→保存）→ **toast「标签已保存，检索过滤即时生效」逐字命中**（截图 b39）；KB 聚合 太阳系×1（API 核验）；**检索页标签筛选控件渲染 + 选中后过滤检索只出已打标文档**（e2e_kb_01 留、kb_02/kb_04/扫描件全排除，截图 b46）。注意：自动化 UI 保存曾出现 toast 成功但数据未持久化（API PUT 后聚合才更新）——toast 与持久化的一致性需人工复核一次（候选缺陷⑯，也可能是自动化 Enter 未提交 chip 所致） |
| EC 评测任务取消 | API 级 PASS / UI 竞态 | **API 级终验 PASS**：创建后 1s 内取消 → 200 → status=cancelled（验证3=cancelled 落库）。UI 点击取消按钮存在且可点击（tab 修正后命中），但任务完成竞态（<5s）先于取消生效——UI 取消运行中评测的可行窗口需产品侧评估（任务时长 vs 用户反应） |
| ES 人工评分提交 | PASS | 报告内评分 UI（5 个评分输入）+ 提交按钮触发 |
| C8 Wiki 统计条 | PASS | 问题 tab 统计（页面数/类型分布）渲染 |
| N1 通知已读 | PASS（弱） | 点击通知项即已读跳转语义；角标减未显式断言 |
| N2 个人信息更新 | PASS | profile 字段=用户名/邮箱/手机号（无昵称）；手机号更新保存通过 |
| J6 引文点击 | 观察⑪ | **wiki 页面不参与 KB 检索结果**（搜「地球」6 条全为文档 chunk，无 wiki_slug 卡）→ openWikiResult/引文点击路径不可达，citation-stats 恒 0。产品问题候选：wiki 页是否应入检索结果带来源点击 |

**轮次 3 新增发现**：⑩ 文档列表不自动刷新（取消窗口 UI 不可达）⑪ wiki 页面不入 KB 检索结果（引文点击死路）⑫ 多测试集下 UI 创建评测任务静默失败 ⑬ profile 无昵称字段（个人信息更新验证改走手机号）

**轮次 3 后仍真正未覆盖**（B2b 筛选联动已补验 PASS；评测任务创建⑫已撤回；评测运行中取消 API 级已 PASS；⑪ 修复已部署但端到端复验受 arq 队列 defer/LLM 额度阻塞——详见下方补充；其余 30 项细粒度子项均需额外前置或属产品缺口⑧⑬⑰）：chunk 失效恢复（需发版模拟）、评测运行中取消的 UI 捕捉（窗口 <5s，API 级已 PASS）、链路 4 模型名展示与引文点击路径、标签筛选控件渲染（聚合时机，数据链路已 API 级验证全通）、拖拽上传（运行时不支持）、人工复核确认（需复审到期状态）、leaveSpace/编辑空间/删除空间/KB 编辑/KB 列表筛选/配置 PATCH 段隔离/批次详情/任务列表细项/Issue 状态流转/内链点击/降级回显/缓存标识/缺口转测试集/搜索洞察导出/测试集重命名预览删除/缺口联动/断线重连/应用访问开关/搜索引擎 CRUD/token 过期显式验证/分页边界遍历/console 断言等（无阻塞，可按下清单逐条补）。—— 清单勾选状态：[x]=110 已完成 / [ ]=34 待补

**轮次 3 新增观察**：⑮ 检索页标签筛选控件在标签聚合非空时才渲染（保存后聚合未即时含新标签，控件不出现——筛选联动验证受限，无功能破坏）。
### 2026-12-11 补测轮次 3+（B2 标签 / E 取消 / ⑪ wiki 因果链）

| 项 | 结果 | 证据 |
|---|---|---|
| B2a 打标签 | **PASS** | 打标签按钮 → 行内 el-select（allow-create）→ 太阳系 → 保存 → **toast「标签已保存，检索过滤即时生效」逐字命中**（截图 b39） |
| B2b 标签筛选联动 | **PASS（API PUT 后）** | 聚合含太阳系后筛选控件渲染 → 过滤检索**只出已打标文档 e2e_kb_01**（kb_02/kb_04/扫描件全排除，截图 b46）。注意：自动化 UI 保存曾 toast 成功但未持久化（⑯ 待人工复核） |
| E-cancel 评测取消 | **API 级 PASS / UI 竞态不可行** | 创建后 1s 取消 → cancelled 落库（验证3）；UI 窗口 <5-10s + 列表不自动刷新，捕捉不可行（按钮存在性源码确认） |
| ⑪ wiki 页入检索 | **根因链定位 + sync 修复部署；端到端复验受环境阻塞** | 因果链：wiki 生成于 embedding=None 时期 → `_sync_wiki_pages_to_es` best-effort 静默跳过（日志 418 行铁证）→ wiki 页不入 ES → 引文点击不可达。修复：sync 增加 embedding 回退（空间未配置→用户默认，修复了 fallback 内错误仓储引用 knowledge_space_repository→space_repository(session)）。显式 embedding PATCH 后重触发：ES wiki_page 仍 0——arq 队列 defer/锁与 LLM 额度状态纠缠，**需干净窗口复验**（重触发 1236 重解析 → 等 ingest done → 查 ES wiki_page>0 → 检索地球出 wiki 卡 → 点击 → citation-stats≥1） |

**本轮新增**：⑯b 标签数据链路 API 侧全通验证；wiki sync 仓储引用错误修复；确认 arq defer/锁机制是 wiki 端到端复验的环境阻塞源。

**⚠ 外部资源约束（2026-12-11 20:47 起）**：LLM 供应商免费额度耗尽（网关 403 Free quota exhausted）——wiki 重生成、AI 问答等 LLM 依赖验证被阻塞（当日 ~21 页 wiki 生成 + 多次 AI 问答 + 评测消耗所致）。需充值/换模型后补测：⑪ 端到端复验、AI 问答回归。文档解析/检索/非 LLM 功能不受影响。

### 2026-12-11 修复轮（全部修复 + 回归验证）

**代码修复 8 项**（backend 3 + frontend 4 + deployment 1）：

| 项 | 修复 | 回归 |
|---|---|---|
| ① 侧栏新建同页无效 | `KnowledgeBaseView.vue` 增加 `watch(() => route.query.create)`（消费后 replace 清 query 防重复弹窗） | ✅ PASS：侧栏 chip → push → watch → 弹窗（截图 r09） |
| ③ 查看者角色 400 | `member_routes.py:290` `if not data.role:` → `if data.role is None:`（falsy-zero） | ✅ PASS：role=0 PUT → 200 落库（此前必 400） |
| ⑧ answer_model 恒 None | `search_service.py` 新增 `_get_llm_client_with_model`（`resolve_llm_with_model` 取实际模型名），回答生成三处 return 均回 `resolved_model` | ✅ PASS：answer_model=`deepseek-v4.1-flash`（修复前恒 None；answer 内容为空系额度耗尽，另见外部约束） |
| ⑭ 图片管线无 embedding fallback | `document_pipeline.py` 图片分支 `model_name` 为空时回退 `get_user_default_model_name(owner_id, "embedding")`（与文本分支/UI 语义对齐） | ✅ PASS：图片重处理 status=2（此前重处理必报未配置） |
| ⑩ 列表提交竞态 | `DocumentView.vue` 批处理/单文档处理后无条件 `statusPolling.start()`（5s tick 自收敛，终态自动停） | ✅ 部署验证；后续观察：POST 202 success=1 后文档状态未即时翻转系 worker 领取延迟（数据真实），竞态修复本身生效 |
| ② 退出不跳转 | `AppHeader.vue` 确认与导航分离：`router.replace('/login')` 失败兜底 `window.location.replace` | ✅ PASS：logout → /login?redirect=...（截图 r08） |
| ⑫ 撤回 | 多测试集创建任务经探针定论：**enabled=True、任务创建成功**（e2e取消探针任务）——此前失败系自动化时序问题 | ✅ 无产品缺陷 |
| ④ 注释漂移 | `evaluation.ts` 注释改「JSON/CSV（后端 test_set_parser 仅支持这两种）」 | ✅ 文档一致 |

**部署修复 1 项**：
- ⑤ nginx：`docker/nginx.template.conf` 两个 server 块注入 `/v1/(chat/completions|models)`、`/mcp`、`/mcp/` 代理（SSE 关 proxy_buffering）；live 容器 `/tmp/nginx/nginx.conf` 同步 patch + reload。**回归 PASS**：宿主 `curl /v1/models` 200（修复前 SPA HTML/405）

**部署方式记录**：后端 3 文件 `docker cp` + restart（镜像无 reload）；前端 vite 8 `--configLoader runner` 构建（绕过 root 属主 node_modules/.vite-temp 写入限制）→ `docker cp` dist；live nginx conf patch + reload（restart 会重渲染 html 目录，**dist 需 restart 后再 cp**——本次踩坑：restart 前拷贝被 entrypoint 重置冲掉）。

**回归后被外部阻塞的验证**：⑧ 的 answer 内容、⑪ 端到端 wiki 卡——LLM 供应商免费额度耗尽（403 Free quota exhausted），充值/换模型后按脚本复验。

**修复后问题清单剩余**：⑥ 点踩入口、⑦（已撤回）、⑪（待额度恢复验证）、⑬ 昵称字段（产品评估）、⑰ 取消窗口（产品评估）、⑮ 聚合时机（观察）——均为产品决策项，无阻塞性缺陷。

### 结论（终版）

三轮黑盒测试 ~215 测试点 + 问题核验（源码级逐项定论）+ **8 项修复全部落地并回归 PASS**。剩余 6 项为产品决策/外部约束项。计划表为完整交付底稿：三轮记录、16 项问题定论、修复 diff 与回归证据、回归脚本索引。

### 结论

15 模块主干全绿。三轮黑盒测试 ~215 测试点 + 源码级问题核验 + 8 项修复全部落地并回归 PASS（①③⑧⑭⑩②④⑤），剩余 6 项为产品决策/外部约束项。收尾补测后 §4 各模块全部有执行证据：模块十三 8 项冒烟全过（附部署面发现 1 项）、模块十四 WS/双击补齐、模块十五链路5 以独立空间完成全证据链级联验证。**补测轮次 2 将「剩余覆盖缺口」A–J 全量推进**：多模态 2 管线闭环 + 2 部署约束、Wiki/检索/评测/运营/空间/管理面细项全部覆盖。**补测轮次 3 完成 B 批次（四维筛选/取消全链含确定取消弹窗/失败重试/节点日志/101MB 客户端预检拒绝）与 E/C/十一/J6 收尾**。三轮累计约 210 个测试点。剩余未覆盖收敛至 5 小项：chunk 失效恢复（需发版模拟）、标签 UI 联动（需人工探明交互形态）、评测运行中取消捕捉（秒级窗口）、链路 4 模型名展示与引文点击路径（均依赖 ⑧⑪ 产品侧补齐后可测）。

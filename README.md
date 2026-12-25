<div align="center">

# 🧠 NovaMind

**别人把文档变成文本再检索；NovaMind 让视频、音频、图片、扫描件本身成为可检索、可引用、可问答的知识。**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![CI](https://github.com/SpaceshiptoMoon/NovaMind/actions/workflows/ci.yml/badge.svg)](https://github.com/SpaceshiptoMoon/NovaMind/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](./backend/pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)](./backend)
[![Vue 3](https://img.shields.io/badge/Vue%203-4FC08D?logo=vuedotjs&logoColor=white)](./frontend)
[![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?logo=typescript&logoColor=white)](./frontend)
[![Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)](./docker-compose.yml)

**PDF / 扫描件 / 图片 / 音频 / 视频进来——带引用的答案、结构化 Wiki 和研究报告出去。一个知识库，装下团队所有的文档形态。**

[English](./README.en.md) | 简体中文

</div>

<p align="center">
  <img src="./assets/documents.png" alt="NovaMind · 多模态知识库：文本 / 图片 / 音频 / 视频混排" width="800">
</p>

<div align="center">

| 视频解析 · 抽帧 + 转写 + 叙事文档 | 多模态检索 · 视频帧图直达播放片段 |
| :---: | :---: |
| <img src="./assets/video-detail.png" width="420"> | <img src="./assets/search-frames.png" width="420"> |
| **RAG 问答 · 答案带引用溯源** | **知识图谱 · Wiki 自动互链** |
| <img src="./assets/rag-chat.png" width="420"> | <img src="./assets/wiki-graph.png" width="420"> |

</div>

## 快速体验

```bash
git clone https://github.com/SpaceshiptoMoon/NovaMind.git
cd NovaMind
bash deploy.sh    # Windows PowerShell: powershell -ExecutionPolicy Bypass -File deploy.ps1
```

部署完成后打开 `http://localhost`，账号 `admin`，初始密码在根目录 `.env` 的 `ADMIN_PASSWORD`。脚本会自动完成环境检查、密钥生成、DeepDoc / 语音模型下载与健康检查。

> [!NOTE]
> 登录后按这条最小路径走到可用状态：**先在「模型管理」页配置 LLM 与 Embedding 两类必需模型**（选厂商 → 建实例填 base_url + API Key → 实例下添加模型，注册时自动连接测试，详见[模型接入建议](#模型接入建议)）→ 创建知识空间（创建表单中选择 Embedding 模型）→ 空间内创建知识库 → 上传文档并在文档列表页**手动触发解析**（上传仅存储，不自动解析）→ 在检索页开始检索与 AI 问答。Embedding 未配置时文档解析会失败，LLM 未配置时 AI 问答不可用。

> [!TIP]
> Linux 自托管需先设置 `vm.max_map_count >= 262144`（Elasticsearch 内核要求），详见[完整快速开始](#快速开始)的前置条件。手动 Docker 部署与本地开发方式见同节。

| [📚 文档导航](#文档导航) | [🧭 路线图](./ROADMAP.md) | [🐛 问题反馈](https://github.com/SpaceshiptoMoon/NovaMind/issues) |
| :---: | :---: | :---: |

<details open>
<summary><b>📕 目录</b></summary>

- [快速体验](#快速体验)
- [项目定位](#项目定位)
- [核心能力](#核心能力)
  - [多模态文档解析](#-多模态文档解析)
  - [知识库引擎](#-知识库引擎)
  - [知识增强与开放接口](#-知识增强与开放接口)
  - [平台能力](#-平台能力)
- [快速开始](#快速开始)
  - [部署后的访问入口](#部署后的访问入口)
- [适合什么场景](#适合什么场景)
- [与主流方案对比](#与主流方案对比)
- [文档处理管道](#文档处理管道)
- [知识库 Wiki](#知识库-wiki)
- [架构与模块](#架构与模块)
  - [技术栈](#技术栈)
  - [架构概览](#架构概览)
  - [仓库结构](#仓库结构)
  - [主要模块](#主要模块)
  - [安全特性](#安全特性)
- [配置说明](#配置说明)
- [模型接入建议](#模型接入建议)
- [测试与质量检查](#测试与质量检查)
- [常见问题 FAQ](#常见问题-faq)
- [项目状态](#项目状态)
- [文档导航](#文档导航)
- [开源协作](#开源协作)
- [许可证](#许可证)

</details>

---

## 项目定位

很多知识库项目只覆盖「上传文本文档并问答」这一段链路。现实中的团队知识形态远不止文本：产品演示视频、评审会议录音、架构图截图、扫描件合同……它们应该进**同一个**检索体系，而不是散落在网盘和聊天记录里。

三个反复出现的真实困境：

1. **「我记得有个视频讲过这个」——找不到。** 培训录屏、产品演示、评审录音在大多数知识库产品里要么传不上去，要么只抽了文件名。NovaMind 把视频拆到帧级（VLM 逐帧理解）、音频拆到时间戳（本地 whisper 转写），并给视频生成章节化叙事文档——「退货流程在第几分钟演示的」可以得到带时间轴的连贯回答，而不是帧描述的拼接。
2. **扫描件、公式、表格解析出来是乱码或空白。** 通用方案只抽 PDF 文字层，图片型 PDF 直接出空。NovaMind 内置 DeepDoc 解析引擎：版面分析 + 逐框文字层与 OCR 融合 + 公式识别 + 表格结构还原——解析质量决定 RAG 的下限。
3. **上线两个月后弃用：「感觉答得不好，但说不清哪里不好」。** 没有反馈闭环的知识库会静默腐烂。NovaMind 双路归因：线上失败问答四分归因（内容缺口 / 检索失败 / 内容失效 / 权限边界），评测失败用例五阶段 15 类归因（源数据 / 解析入库 / 检索 / 生成 / 问题侧，多级重放定位到「该召回的没召回败在哪一环」）；缺口一键转测试集，质量基线周跑批自动对比、关键指标回归即告警——修没修好由数据说了算。

在此基础上，NovaMind 覆盖完整工作流：空间 / 知识库 / 权限 → 多模态解析 → 切分 → 向量化 → 混合检索 → 知识增强与评测 → 运营闭环 → 自动生成结构化 Wiki 与知识图谱。

如果你希望搭建的不只是一个文档柜，而是一套可组织知识、持续验证效果、可经 MCP/OpenAI 接口被任何 agent 宿主消费的知识服务，NovaMind 就是这个定位。

## 核心能力

### 📄 多模态文档解析

**这是 NovaMind 的核心差异点：四种模态、一条管道、一个检索体系。**

| 模态 | 解析方式 | 检索产出 |
| --- | --- | --- |
| **文本** | PDF（「默认」纯文字层 / DeepDoc 融合 / 外部 OCR 等策略）、DOCX、Excel（XLS / XLSX）、PPT（PPT / PPTX）、TXT、MD、CSV、HTML、JSON、EPUB、邮件（EML / MSG）、OFD | 全文分块 + 表格 HTML 内联 |
| **图片** | VLM 视觉理解（生成结构化描述）或 DeepDoc OCR 提取图内文字 | 描述文本，支持图像语义检索 |
| **音频** | 本地 **faster-whisper**（免费、无 API Key、部署期预装）或云端 ASR | 带时间戳的转写文本 |
| **视频** | 8 种解析策略预设（抽帧 / 去重 / 描述三阶段的组合）+ 逐帧 VLM 描述 + 音轨 ASR **双轨融合** + LLM 步骤综合 | 帧描述 + 转写 + 章节化叙事文档 |

三个拿出来单独讲的特性：

- **视频「叙事文档」**：解析完成后，LLM 把碎片化的帧描述合成为章节化连贯叙事（全片梗概 + 章节时间轴）。问答命中视频内容时自动附带所在章节的摘要——「这个视频讲了什么」得到的是连贯回答，而不是帧描述的拼接
- **自适应代表帧策略**：粗采候选 + 全局最远点采样选帧，用最少的帧覆盖全片内容——1 小时的视频不必机械抽 720 帧，VLM 调用成本大幅下降
- **解析断点续跑**：解析 → 切分 → 向量化三级内容指纹，重试时指纹匹配即复用已付费的 VLM / OCR / ASR / Embedding 产物；解析配置变更自动级联失效下游

<p align="center">
  <img src="./assets/parsing-config.png" alt="知识库解析配置 · 四种模态与解析策略" width="760">
</p>

<p align="center">
  <img src="./assets/audio-detail.png" alt="音频文档详情 · 本地 whisper 转写与原文播放" width="760">
</p>

### 📚 知识库引擎

- **知识空间与知识库管理**：多空间隔离、成员协作（OWNER / ADMIN / EDITOR / VIEWER 分层权限）、知识库级解析配置和文档全生命周期管理
- **混合检索**：向量检索、BM25 全文、混合检索、Rerank 重排、查询改写与多级降级策略，9 种检索模式；支持用户自定义文档标签——文档级打标（KB 级聚合、编辑者权限），标签冗余到分块后检索 pre-filter 即时生效
- **假设问题增强**：可为分块自动生成假设问题并建立问题向量，提升问答召回
- **知识库评测与归因分析**：测试集管理、自动评测、人工打分、报告导出，两次报告可对比用例级退化；失败用例自动归因——五阶段（源数据 / 解析入库 / 检索 / 生成 / 问题侧）15 类根因判定（多级重放 + LLM 判定，重放为主控成本），报告页直出根因分布与重灾文档，源数据 / 解析类问题自动生成运营待办

### 🤖 知识增强与开放接口

- **知识服务出口**：标准 MCP server（kb_search 检索工具）+ OpenAI 兼容网关（/v1/chat/completions）+ API key 门禁——Claude Code、Cursor 等任何 agent 宿主可直接接入知识库；三个消费面配置同源、同一种 key、继承创建者权限链，Docker 部署经宿主 80 端口直接可达（nginx 反代 `/mcp`、`/v1/chat/completions`、`/v1/models`），无需进入容器内网络。契约与参数见[对外 API 使用参考](./docs/agent/api-reference.md)
- **Claude Code skill 分发包**：`novamind-kb` skill——配置一次（api_key + space_id + kb_id）后直接自然语言问知识库，MCP / 脚本双通道（与 MCP server 同源 key），见 [`docs/skill-package/novamind-kb/`](./docs/skill-package/novamind-kb/)
- **引用级溯源**：检索结果可定位原文分块，PDF 引用直达原文页并高亮命中区域（页码 + bbox 坐标级溯源）；视频分块附所在章节的连贯叙事摘要

### 🛡 平台能力

- **任务系统**：基于 ARQ 的异步任务编排——批量处理、进度节点可视化、取消 / 重试、僵尸任务清理、崩溃后孤儿恢复
- **实时通知**：WebSocket 推送 + 轮询兜底，解析完成 / 失败 / 取消即时触达
- **知识运营平台**：运营区收件箱一页，页顶五模块条（看板 / 质检 / 处置 / 验证 / 账本）即平台骨架——四维健康报告（检索 / 保鲜 / 反馈 / 秩序，透明规则可解释）、统一待办中心（缺口 / 复审 / 低分反馈 / 评测归因四源混排按影响度排序，忽略需选原因、持久留痕可撤销）、事件账本 + 动作登记（口径唯一、处置可溯）、冷启动引导（检索能力 / 内容沉淀 / 行为数据三检查三态推进）与质量基线回归告警
- **多模型接入**：LLM / Embedding / Rerank / VLM 图片 / VLM 视频 / ASR 六类模型，主流协议（OpenAI 兼容 / Anthropic / Ollama / Cohere / Qwen video）即插即用，连接测试与密钥加密存储

## 快速开始

> [!IMPORTANT]
> **所有部署方式通用前置条件**：
>
> - **Linux 自托管必须设置 `vm.max_map_count`**：Elasticsearch 要求内核 `vm.max_map_count >= 262144`，多数 Linux 发行版默认 65530，会导致 ES 容器启动即退出（日志报 `max virtual memory areas vm.max_map_count [...] is too low`）。三种方式（一键/手动/本地开发）只要用 Docker 起 Elasticsearch 都受影响。
>   ```bash
>   sudo sysctl -w vm.max_map_count=262144              # 临时生效（重启失效）
>   echo 'vm.max_map_count=262144' | sudo tee -a /etc/sysctl.conf  # 永久生效
>   ```
>   Docker Desktop（macOS / Windows）在其 Linux VM 内已自动处理，无需此步；WSL2 内核默认值已高于该下限（实测 1048576），同样无需设置。
> - **克隆仓库建议用 HTTPS 地址**（无需配置 SSH key）：`git clone https://github.com/SpaceshiptoMoon/NovaMind.git`；已配置 SSH key 的用户可用 `git clone git@github.com:SpaceshiptoMoon/NovaMind.git`。
> - **MinIO 镜像说明**：官方镜像已下架——MinIO 社区版自 2025-10 起只发布源码，`minio/minio` 已于 2026-09 前后从 Docker Hub 删除（据第三方报道），`quay.io/minio/minio` 对匿名访问返回 401（2026-11 实测，对照组公开仓库正常）；登录、代理和 `registry-mirrors` 加速器都无效。`docker-compose.yml` 因此默认使用 Bitnami 基于 MinIO 2025-07-23 源码构建的镜像，无需额外操作；该 MinIO 版本不带网页控制台。**从官方镜像的旧部署升级时**，数据卷里的旧文件属主是 root，而 Bitnami 镜像以非 root 用户运行、无权写入，请先执行一次下面的命令再启动（`redis` 镜像部署时已拉取，这里只借其中的 `chown`）：
>   ```bash
>   docker run --rm -v novamind_minio-data:/data redis:7.4.9-alpine chown -R 1001:1000 /data
>   ```
>   要换回官方镜像或自托管副本，用 `docker-compose.override.yml`（已被 `.gitignore` 忽略）覆盖 `minio` 服务的 `image`，并恢复 `command: server /data --address ":9005"` 与数据卷 `minio-data:/data`。
> - **Elasticsearch 镜像在 `docker.elastic.co`**：Docker Hub 的 `registry-mirrors` 加速器覆盖不到这个源。拉取失败时可为 Docker daemon 配置代理，或手动拉取后 `docker tag` 成 compose 中同名镜像。

### 方式一：一键部署

推荐第一次体验时使用。

```bash
# Linux / macOS / Git Bash
bash deploy.sh

# Windows PowerShell（默认执行策略 Restricted 会拒绝运行脚本，用这条命令）
powershell -ExecutionPolicy Bypass -File deploy.ps1
```

部署脚本会自动完成：

- 检查 Docker 和 Docker Compose 环境
- 从 `.env.example` 生成 `.env`
- 生成随机密码、密钥和管理员初始密码
- 创建 `backend/src/setting/yaml_config/yaml/default.yaml`（唯一后端配置文件）
- 构建并启动完整服务栈
- **部署期下载 DeepDoc 模型**（OCR / 版面 / 表格 / 段落合并 XGBoost / 公式识别 pix2text-mfr，共数百 MB）到 `backend/.cache/deepdoc`，经 compose 卷挂载进容器（`/app/.cache/deepdoc`），容器重建不丢；下载源默认国内镜像 `hf-mirror.com`（`HF_ENDPOINT` 可覆盖）。**此步失败不会中断部署**，仅解析能力降级（公式识别跳过、DeepDoc full 模式不可用），可事后按脚本提示重试
- **部署期下载本地语音模型**（档位按容器内是否可用 GPU 自动选择：有 GPU 下载 large-v3，约 3GB；没有 GPU 只下载 small，约 460MB，并在 CPU 上跑）到 `backend/.cache/faster-whisper`（挂载为 `/app/.cache/faster-whisper`）——音频文档默认走本地转写，模型缺失时音频解析会失败，可按脚本提示重试
- **本地 ASR 多档位预装（可选）**：在 `backend/src/setting/yaml_config/yaml/default.yaml` 的 `knowledge_base.parsing.local_whisper_extra_models` 中列出需要额外预装的档位（可选值 `tiny / base / small / medium / large-v2 / large-v3`，如 `["tiny", "base", "medium"]`），`deploy.sh` / `deploy.ps1` 会在默认档之外逐档下载（幂等：重复部署自动跳过已有档位；清单读取失败仅告警不中断）；已下载档位由后端启动期自动注册为全体用户的公用 ASR 模型行（无需在模型向导手动添加），知识库解析配置的下拉中直接可选——注意解析配置的「本地」组恒显示全部档位，不随下载状态增减，选中未下载档会在解析时报错
- 轮询 `http://localhost/health` 做健康检查

部署完成后，管理员初始密码可在根目录 `.env` 的 `ADMIN_PASSWORD` 中查看，**默认用户名为 `admin`**。

> **本地 ASR 多档位**：`default.yaml` → `knowledge_base.parsing.local_whisper_extra_models` 支持列出额外预装档位（如 `["tiny", "base", "medium"]`），重新执行 `deploy.sh` 即幂等补装。本地 Whisper 档位是系统供给——后端启动期自动注册为公用模型（模型向导已不再提供本地协议入口），知识库解析配置的音频 ASR 下拉按档位直接选择。

环境要求：

- Docker 20.10+（Windows 需 Docker Desktop 已启动）
- Docker Compose V2+
- 一键部署（`deploy.sh`）首次生成 `.env` 时需要宿主机有可用的 `python` 或 `python3` 命令（用于生成随机密码；脚本按 `python` → `python3` 顺序探测，`.env` 已存在时不再需要，都不可用时给出替代方案）。`deploy.ps1` 无此依赖
- 最低 2 核 CPU / 4 GB 内存 / 30 GB 磁盘（实测：镜像约 7 GB，模型有 GPU 时约 3.2 GB、没有 GPU 时约 0.7 GB，构建还会产生可回收的缓存，可用 `docker builder prune` 清理；Elasticsearch 默认占 512MB JVM 堆，可在 `.env` 的 `ES_JAVA_OPTS` 调整；构建期 `--build` 峰值内存更高，低内存机器建议先关闭其他大内存应用）
- 如需使用视频解析、本地语音转写或 DeepDoc full 模式，建议 4 核 / 8 GB 以上
- 本地模型（语音转写、DeepDoc 文档解析）默认在容器内用 CPU 推理；机器有 NVIDIA 显卡时可启用 GPU（部署脚本自动检测，见[可选：启用 NVIDIA GPU 加速本地模型](#可选启用-nvidia-gpu-加速本地模型)）

常用命令：

```bash
bash deploy.sh status
bash deploy.sh logs
bash deploy.sh update
bash deploy.sh stop    # 实为 docker compose down：删除容器与网络，数据卷保留
bash deploy.sh clean   # ⚠️ 会删除全部数据卷（知识库、文档、用户数据全部丢失），脚本内有交互确认
```

```powershell
.\deploy.ps1 status
.\deploy.ps1 logs
.\deploy.ps1 update
.\deploy.ps1 stop
.\deploy.ps1 clean   # ⚠️ 同上，删除全部数据卷
```

### 方式二：手动 Docker 部署

如果你希望手动控制配置文件和密码：

```bash
git clone https://github.com/SpaceshiptoMoon/NovaMind.git
cd NovaMind

cp .env.example .env
cp backend/src/setting/yaml_config/yaml/default.example backend/src/setting/yaml_config/yaml/default.yaml

docker compose up -d --build
```

> [!WARNING]
> **`cp .env.example .env` 后必须编辑 `.env`，替换全部 `your-*` 占位符再启动**，否则：
>
> - `ADMIN_PASSWORD` 占位值不含大写字母/数字/特殊字符，首次启动能成功（初始密码弱），但**第二次重启会因后端密码强度校验失败陷入容器崩溃循环**——管理员密码要求：8-30 位，必须同时包含大写字母、小写字母、数字、特殊字符
> - `SECRET_KEY` / `ENCRYPTION_KEY` 占位值是公开仓库里的已知值，不改则 JWT 可被伪造、已加密的模型 API Key 可被解密
>
> 需要替换的变量：`MYSQL_ROOT_PASSWORD`、`MINIO_ROOT_USER`、`MINIO_ROOT_PASSWORD`、`SECRET_KEY`、`ENCRYPTION_KEY`、`ADMIN_PASSWORD`。

说明：

- `.env` 管理基础设施密码和后端密钥（唯一密钥源）
- `default.yaml` 是唯一后端配置文件，以只读方式挂载进容器；`*.yaml` 不打进镜像，防止本地真实密钥泄漏进镜像层。部署差异（`DB_HOST=mysql` 等）由 compose 的 `app.environment` 块显式注入——`.env` 只存账户密码
- 方式二跳过了部署脚本的模型下载步骤，首次启动后两类模型缺失：
  - **DeepDoc 模型缺失**：解析能力降级（公式识别跳过、full 模式不可用，`/health/detailed` 显示 degraded）。手动补齐：
    ```bash
    docker compose run --rm --no-deps --user 0 \
      -e PYTHONPATH=/app/src \
      app python -m novamind.engines.document.integrations.deepdoc prepare --include-text-concat --include-formula
    ```
  - **本地语音模型缺失**：音频解析（未显式选云端 ASR 时）会失败。手动补齐（档位与部署脚本、运行时同一规则，按容器内是否可用 GPU 自动选择）：
    ```bash
    docker compose run --rm --no-deps --user 0 \
      -e PYTHONPATH=/app/src \
      app python scripts/download_faster_whisper_model.py
    ```
  - **下载源说明**：模型下载源读 `.env` 的 `HF_ENDPOINT`（默认模板为国内镜像 hf-mirror.com，海外改官方源）。以上命令不加 `-e HF_ENDPOINT` 时与 `.env` 同源。
  - **Linux 宿主机权限注意**：模型缓存目录（`backend/.cache/deepdoc`、`backend/.cache/faster-whisper`）由 `--user 0`（root）写入、宿主机 `mkdir` 创建的目录默认属主是当前用户。容器内 `appuser`（uid 1001）运行期只需**读取**即正常；但若期望运行期兜底下载可用（OCR 模型缺失时自动补下），需提前把目录属主改为容器用户：
    ```bash
    sudo chown -R 1001:1001 backend/.cache
    ```

### 可选：启用 NVIDIA GPU 加速本地模型

2026-11 起本地模型遵循全系统唯一的设备标准：**安装时检测——有 GPU 且总显存达标（默认 ≥6GB，`VISION_GPU_MIN_TOTAL_MB` 可调）才安装 GPU 版依赖；运行时所有本地模型（语音转写、DeepDoc OCR/版面/表格/公式）调用同一个设备探针拿同一个判定，判定不满足即统一落 CPU**，因此装错方向（如 GPU 镜像拿到无卡机器）不影响正确性，只是镜像变大。

**DeepDoc 文档解析的 GPU 已随部署脚本自动化**：`bash deploy.sh` / `bash deploy.sh update` 在构建前于宿主侧检测 `nvidia-smi`（Docker 构建容器内看不到显卡，检测必须在宿主机做），达标即注入 `VISION_GPU=true` 重新构建——镜像追加安装 torch + onnxruntime-gpu（约 +2~3GB），OCR/版面/表格/公式四个 ONNX 组件自动改走 GPU（CUDA 初始化失败时 ORT 自动回落 CPU，不会报错）。启动日志可对账：`设备探针：CUDA 可用 → GPU`、`设备对账：安装 flavor ↔ 运行时判定一致`；解析日志 `load_model … uses GPU (device 0 …)` 即为生效（`docker exec novamind-app sh -c 'grep -h "uses GPU\|设备探针" /var/log/supervisor/*.log'`）。手动构建时自行 `export VISION_GPU=true`（或 false 强制 CPU 构建），并确保 override 的 GPU 设备预留（见下）。

本地语音转写（faster-whisper）默认在容器内用 CPU 推理，档位按推理设备自动选择：容器内探测不到 GPU 时用 `small` 档（CPU int8 跑得动）。有 NVIDIA 显卡的机器启用 GPU 后自动改用 `large-v3`（引擎按显卡自动选择计算类型，RTX 4060 上实测为 int8_float16，即权重 INT8、计算 float16），`default.yaml` 不用改：`local_whisper_model` / `local_whisper_device` / `local_whisper_compute_type` 留空（auto）时引擎自动探测 CUDA 并选对应的默认档。

2026-12 起语音与视觉共用同一次安装时检测：`bash deploy.sh` / `bash deploy.sh update` 探测达标后同时注入 `VISION_GPU=true` 与 `ASR_GPU=true`——镜像在追加 torch + onnxruntime-gpu（约 +2~3GB）之外再装 cuBLAS（约 +1GB），转写引擎的 CUDA 实现即可在容器内运行；手动构建时自行 `export VISION_GPU=true`、`export ASR_GPU=true`（或 false 强制 CPU 构建）。两条链路唯一的剩余前置是让容器**拿得到显卡**（默认部署不具备），需要手动做一次：

1. **让 Docker 能把显卡交给容器**。Docker Desktop 自带此能力；Linux 宿主机，以及 Windows 上在 WSL2 发行版里直接安装 Docker Engine 的情况（驱动只装 Windows 侧，WSL 内**不要**再装 Linux 版 NVIDIA 驱动），要在**运行 Docker 的那套 Linux** 里安装 NVIDIA Container Toolkit：

   ```bash
   curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
     | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
   curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
     | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
     | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list
   sudo apt-get update && sudo apt-get install -y nvidia-container-toolkit
   sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker
   ```

   验证：`docker run --rm --gpus all ubuntu nvidia-smi` 能列出显卡。

2. **在仓库根目录建 `docker-compose.override.yml`，把显卡预留交给 app 容器**（已被 `.gitignore` 忽略；`docker compose` 自动与 `docker-compose.yml` 叠加，`deploy.sh` 同样生效）。`ASR_GPU` / `VISION_GPU` 不要写在这里——由部署脚本探测注入：

   ```yaml
   services:
     app:
       build:
         args:
           OFFICE_CONVERT: "true"   # 可选：PPT×VLM 转写线需要 LibreOffice（+~600MB）
       deploy:
         resources:
           reservations:
             devices:        # 把宿主机的 NVIDIA 显卡交给 app 容器
               - driver: nvidia
                 count: all
                 capabilities: [gpu]
   ```

   然后照常部署（`bash deploy.sh`），两个构建参数按探测结果自动注入，部署脚本同时按容器内是否可用 GPU 预装对应档位（有 GPU → large-v3，约 3GB）。

> [!NOTE]
> - 显卡驱动需支持 CUDA 12（NVIDIA 驱动版本：Windows 侧 527.41 及以上，Linux 侧 525.60.13 及以上；566.26 实测可用）。
> - large-v3 转写期间额外占用约 2 GB 显存（8 秒音频实测）；显存不足会报 CUDA out of memory，可在 YAML 把 `local_whisper_model` 降档为 `small`。
> - 没有 NVIDIA 显卡的机器不要建这个文件：容器会因申请不到设备而启动失败。
> - 如何确认确实跑在 GPU 上：转写日志会打印引擎实际解析到的设备与精度——`子进程 faster-whisper 模型已加载 … 实际 device=cuda, compute_type=int8_float16`（查看方式：`docker exec novamind-app sh -c 'grep -h "模型已加载" /var/log/supervisor/*.log'`）。

Linux / WSL 本地开发（不经 Docker）想用 GPU：`uv sync --extra asr-gpu` 安装 cuBLAS，再把它的目录加入动态链接器搜索路径后启动后端：

```bash
export LD_LIBRARY_PATH="$(cd backend && uv run python -c 'import nvidia.cublas.lib, nvidia.cuda_nvrtc.lib; print(":".join(list(nvidia.cublas.lib.__path__) + list(nvidia.cuda_nvrtc.lib.__path__)))')"
```

### 方式三：本地开发

适合前后端联调或二次开发。

1. 准备配置文件（`.env` 和 `default.yaml` 两个）

```bash
# 在仓库根目录执行
cp .env.example .env                      # 必需：compose 和后端都要读它，缺了基础设施起不来

cd backend/src/setting/yaml_config/yaml
cp default.example default.yaml           # 唯一后端配置文件（连接参数自带本地基线默认值）
cd -                                      # 回到仓库根目录
```

> [!WARNING]
> 与[方式二](#方式二手动-docker-部署)相同：复制后须编辑 `.env`，至少把 `ADMIN_PASSWORD` 换成实际值（其余 `your-*` 占位符建议一并替换）。占位值不含大写字母/数字/特殊字符，**首次启动能成功（初始密码弱），但第二次重启 `main.py` 会因管理员密码强度校验失败而崩溃**——密码要求：8-30 位，同时包含大写字母、小写字母、数字、特殊字符。

2. 启动基础设施

   本地开发需要以下服务在 `localhost` 上运行：

   | 服务 | 用途 | 默认端口 |
   | --- | --- | --- |
   | **MySQL 8.4** | 业务数据持久化 | 3306 |
   | **Redis 7** | 缓存和异步任务队列 | 6379 |
   | **MinIO** | 文档原件和解析结果的对象存储 | 9005 |
   | **Elasticsearch 9.3** | 向量检索 + BM25 全文检索 | 9200 |

   推荐用 Docker Compose 启动基础设施（不构建应用容器）：

   ```bash
   docker compose up -d mysql redis minio elasticsearch
   ```

   如果你本地已安装这些服务，确保它们的连接信息与 YAML 配置一致即可。

   MinIO 的桶**无需手动创建**——后端首次写对象时自动建桶（本地基线桶名 `novamind-dev`，Docker 形态为 `novamind`）。

3. 启动后端

```bash
cd backend
uv sync --extra test --extra dev  # 安装依赖（需先安装 uv：pip install uv 或 curl -LsSf https://astral.sh/uv/install.sh | sh；core 即全部运行时依赖，test/dev 为开发测试 extras）
uv run python main.py --reload
```

> **配置说明**：后端所有配置从 YAML 文件读取（`backend/src/setting/yaml_config/yaml/`），YAML 中 `${VAR_NAME}` 占位符由运行时环境变量解析。
> 后端启动时自动加载仓库根 `.env`（进程环境变量优先），因此占位符直接从 `.env` 取值，无需手动 export。参考下文[配置说明](#配置说明)。

默认后端地址：`http://localhost:8100`

> [!NOTE]
> **本地开发使用音频 / 视频解析**：本地语音模型默认从 `backend/.cache/faster-whisper/{档位}` 加载（档位留空时按推理设备自动选择：有 CUDA 用 `large-v3`，否则用 `small`；与 DeepDoc 模型同一仓库根缓存目录。要固定档位，在 YAML 的 `knowledge_base.parsing.local_whisper_model` 显式配置），首次使用前手动下载（下载脚本按同一规则选档）：
> ```bash
> cd backend
> uv run python scripts/download_faster_whisper_model.py
> ```
> DeepDoc 视觉模型（PDF full 模式 / 公式识别）同理：
> ```bash
> uv run python scripts/download_deepdoc_models.py
> ```

> [!TIP]
> **检索质量回归门禁**：改动切分/检索/解析逻辑后，跑一次评测对比基线（overall
> 降超 0.5 或 hit_rate 降超 0.1 即非零退出，需服务已启动且有已建测试集）：
> ```bash
> cd backend
> uv run python scripts/eval_regression_baseline.py            # 回归对比
> uv run python scripts/eval_regression_baseline.py --baseline # 首次/刷新基线
> ```
> 切分策略的行为与检索质量实测数据见
> [docs/splitting-strategy-matrix.md](docs/splitting-strategy-matrix.md)。

4. 启动前端

需要 **Node.js 20.19+ 或 22.12+**（`frontend/package.json` 的 `engines` 声明，21.x 不在支持范围；版本不满足时 npm/Vite 只发 EBADENGINE 类警告、不阻断安装与启动，但属未测试组合）：

```bash
cd frontend
npm install
npm run dev
```

默认前端地址：`http://localhost:5173`

### 部署后的访问入口

Docker 部署模式：

| 服务 | 地址 | 凭据 |
| --- | --- | --- |
| 前端首页 | `http://localhost` | 管理员账号 `admin`，初始密码见 `.env` 的 `ADMIN_PASSWORD` |
| 后端 API 文档 | Docker 形态不暴露 `/docs`（8100 仅容器内监听、未映射宿主机）；本地开发模式直连 `http://localhost:8100/docs` | 同上；公网 80 端口刻意不暴露 `/docs`（nginx 不反代） |
| 健康检查 | `http://localhost/health` | 无（进程存活检查，不校验依赖；依赖健康看 `/health/detailed`） |
| MCP / OpenAI 网关 | `http://localhost/mcp`、`http://localhost/v1` | API key（站内「API 密钥」页创建，`nvm_` 开头）；nginx 反代 `/mcp`、`/v1/chat/completions`、`/v1/models`（SSE 关缓冲），外部 agent 宿主直接接入 |
| MinIO S3 API | `http://localhost:9005` | `.env` 的 `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD`。当前使用的 MinIO（2025-07-23 版本）不带网页控制台，9001 端口无服务；管理桶请用 `mc` 或任意 S3 客户端 |
| Elasticsearch | `http://localhost:9200` | 无（Docker 部署关闭了 ES 安全特性） |

> [!NOTE]
> 全新部署后、首次上传文档之前，`/health/detailed` 会显示 `degraded`，其中 MinIO 组件为 `degraded`、错误说明为「业务桶未创建（首次上传文档时自动创建）」。业务桶由后端首次写对象时懒创建，这不是部署故障。其余组件的检查异常在接口上统一显示为「连接失败」，真实原因见应用容器内 `/var/log/supervisor/backend-access.log`。

本地开发模式：

| 服务 | 地址 |
| --- | --- |
| 前端开发服务器 | `http://localhost:5173` |
| 后端 API 文档 | `http://localhost:8100/docs` |
| 后端健康检查 | `http://localhost:8100/health` |

## 适合什么场景

- 团队或组织内部知识库，文档形态多样：**扫描件 PDF、架构图、会议录音、产品演示视频**需要进同一个检索体系
- 需要完整的文档处理链路：上传 → 解析 → 切分 → 向量化 → 检索 → 问答，且每一步可观测、可恢复
- 需要多空间隔离和成员权限管理
- 需要把知识治理、检索质量与外部 agent 宿主消费串成一条工作流，而不是零散的工具拼凑
- 需要评测体系（测试集、自动评测、人工打分）来验证知识库效果
- 愿意投入一些基础设施成本（MySQL、Redis、Elasticsearch、MinIO）来换取能力的完整性和自由度

## 与主流方案对比

下表为 2026-11 基于各项目公开发布能力的对比，这一赛道演进很快，选择时请以各自官方文档为准。

| 对比对象 | 它们的强项 | NovaMind 的差异点 |
| --- | --- | --- |
| **RAGFlow** | 文档解析同样强（DeepDoc 同源）、分块模板细、社区大 | 视频 / 音频模态（8 种解析策略预设 + 叙事文档）、评测回归门禁、双路归因运营闭环（线上四分 + 评测 15 类） |
| **Dify** | 插件生态、Workflow 编排、LLMOps、易上手 | 解析深度、Wiki 子系统、评测与运营闭环、视频模态——生态位不同：它是应用编排平台，知识库是配件 |
| **WeKnora** | Wiki 设计（NovaMind 对齐了它）、大厂生态集成 | 视频深度、五阶段归因 + 缺口转测试集飞轮 + 回归告警、评测回归基线 |
| **MaxKB / AnythingLLM** | 单容器易部署、开箱即用 | 解析深度、多模态、评测、运营——能力代差，代价是部署更重 |
| **自建（LangChain / LlamaIndex）** | 灵活、完全贴业务 | 框架不是产品：任务编排、断点续跑、节点级进度、权限、评测都要自己造，NovaMind 开箱即得 |

**可防守的是完整度，不是功能清单。** 抽帧谁都会做，但「8 种解析策略预设 + 自适应代表帧标定 + 音轨转写双轨对齐 + 叙事合成 + 问答自动附章节摘要 + 三级指纹断点续跑」是一条完整工程链；归因判据（评测侧五阶段 15 类决策树、线上四分归因的降阈值重放区分内容缺口与检索失败）是拿真实失败案例标定出来的——设计可以抄，判据难抄。

**同样诚实地列出边界：**

- **部署重量是真实门槛**：MySQL + Redis + Elasticsearch + MinIO 四件基础设施，对比单容器方案起步慢——代价换来的是视频 / 音频 / 扫描件不吃闭门羹
- **社区与生态**小于 Dify / RAGFlow：插件、模板、社区沉淀都比不了，差异化打深度不打广度
- **解析格式广度**不如专职解析服务（数百种格式）：NovaMind 走「常用格式做深」路线

## 文档处理管道

<details>
<summary><b>展开：四个模态分支与可靠性设计</b></summary>

所有文档经统一管道处理，四个模态分支共享后置尾（切分 → 向量化 → 假设问题 → ES 索引）：

```text
上传（MinIO 原件 + 哈希去重）
  └▶ arq 异步任务
       ├─ 文本分支   DeepDoc 解析 / 通用 Reader ─┐
       ├─ 图片分支   VLM 描述 / OCR ──────────────┤
       ├─ 视频分支   抽帧 → VLM 逐帧描述 ──────────┼─▶ 统一切分 → Embedding
       │            └▶ 视频叙事合成（可选，章节化连贯文档）
       └─ 音频分支   本地 faster-whisper / 云端 ASR ┘   → 假设问题（可选）
                                                       → ES 向量+全文索引
                                                       → Wiki 生成（KB 开启时）
```

<p align="center">
  <img src="./assets/tasks.png" alt="任务列表 · 多模态流水线节点级进度（解析/转写/抽帧/画面描述/切分/向量化/索引）" width="760">
</p>

管道可靠性设计：

- **三级内容指纹**（parse / split / embed）：重试时指纹匹配即复用快照，跳过昂贵的 VLM / OCR / ASR / Embedding 调用；解析或切分配置变更自动级联失效下游
- **节点级进度**：每个步骤（parsed / split / embedded / indexed…）实时落库，任务列表可视化执行轨迹，失败定位到具体节点
- **事务安全**：DB 写走 SAVEPOINT，队列任务与任务行原子绑定，进程崩溃后启动期自动恢复孤儿任务
- **全文留存**：解析全文即时落 MinIO，切块 / 向量化失败也不丢解析结果

</details>

## 知识库 Wiki

<details>
<summary><b>展开：自动生成结构化 Wiki、知识图谱与质量巡检</b></summary>

传统知识库回答“这段内容在哪”，Wiki 回答“这个主题的全貌是什么”。NovaMind 的 Wiki 子系统基于知识库内容自动生成结构化 Wiki（对齐 WeKnora 设计）：

```text
知识库文档 ──解析完成──▶ Wiki 生成任务（LLM 规划 + 生成）
                            ├─ index 页：全局导航
                            ├─ topic 页：主题聚合（多来源合并）
                            └─ summary 页：单文档摘要
                                 │
                                 ├─▶ [[链接]] 自动解析 + 知识图谱构建
                                 ├─▶ ES 同步（wp-* chunk，检索加权 1.3x）
                                 └─▶ 质量巡检（六类 lint + 健康分 0-100）
```

<p align="center">
  <img src="./assets/wiki-browse.png" alt="Wiki 浏览器 · 页面渲染与反链" width="760">
</p>

- **前端可视化**：Wiki 浏览器（页面渲染 + 反向链接）、力导向图谱（主题联动、节点高亮）、问题面板（孤儿页 / 死链 / 失效引用 / 空内容等六类问题，逐条修复 / 忽略，健康分 0-100）
- **生成结果同步写入 ES 检索索引**并参与加权排序，问答可直接命中 Wiki 条目
- **Agent 联动**：问答 Agent 可将 Wiki 页面作为工具读取，实现“先查全貌再钻细节”
- **生命周期管理**：文档更新 / 删除时自动对账（reparse 合并更新、来源删除 retract 回收），不留悬空引用

<p align="center">
  <img src="./assets/wiki-graph.png" alt="Wiki 知识图谱 · 力导向布局" width="760">
</p>

</details>

## 架构与模块

### 技术栈

| 类别 | 技术 |
| --- | --- |
| 后端 | FastAPI, Python 3.12, SQLAlchemy, Pydantic |
| 前端 | Vue 3, TypeScript, Vite, Pinia, Vue Router, Element Plus, ECharts |
| 数据存储 | MySQL 8.4 |
| 缓存 / 队列 | Redis 7, ARQ（异步任务） |
| 检索引擎 | Elasticsearch 9.3（向量 + BM25 混合检索） |
| 对象存储 | MinIO |
| 文档解析 | DeepDoc（OCR / 版面分析 / 表格还原 / 公式识别）、pypdf、python-docx 等 |
| 多模态模型 | VLM（图片 / 视频帧理解）、faster-whisper（本地 ASR）、云端 ASR |
| 扩展协议 | MCP（Model Context Protocol） |
| 部署 | Docker Compose, Nginx, Supervisord |

### 架构概览

<p align="center">
  <img src="./assets/architecture.svg" alt="NovaMind 系统架构" width="880">
</p>

默认 Docker 形态为“单应用容器 + 多基础设施容器”：

- `app` 容器内运行 `Nginx + 前端静态资源 + FastAPI + 嵌入式 ARQ Worker`
- `mysql`、`redis`、`minio`、`elasticsearch` 以独立服务编排，基础设施端口绑定到 `127.0.0.1`，不对公网暴露
- `Nginx` 对外暴露 `80` 端口，按路径分发到静态资源或 FastAPI；FastAPI 在容器内部监听 `8100`，仅 Nginx 可达

后端采用按领域拆分的目录结构，`features/` 为业务模块、`engines/` 为可复用引擎、`shared/` 为跨模块基础设施：

```text
src/features/{module}/           业务模块（领域层）
|- api/                          路由层（薄，经 feature manifest 声明挂载）
|- services/                     业务编排
|- repository/                   数据访问（写操作走 SAVEPOINT）
|- models/                       ORM 模型
`- schemas/                      Pydantic 请求/响应模型

src/engines/{engine}/            可复用引擎（document/rag/eval/question_generation/wiki/video_narrative/search/…）——零 features/setting 依赖，客户端与存储由业务层注入
src/shared/                      模型客户端工厂 / 存储 / MQ / Prompt 注册表
src/core/                        应用工厂 / 中间件 / 认证 / 生命周期
```

### 仓库结构

```text
NovaMind/
|- backend/                         # FastAPI 后端
|  |- main.py
|  |- pyproject.toml
|  |- scripts/                      # 运维脚本（模型下载 / 检索质量回归基线）
|  |- src/
|  |  |- core/                     # 应用工厂、中间件、生命周期、安全
|  |  |- engines/                  # 引擎层：document / rag / question_generation / wiki / video_narrative / eval / search
|  |  |- features/                 # 领域模块（user / knowledge_space / agent_api / knowledge_ops / evaluation / notification / …）
|  |  |- setting/                  # YAML 配置加载
|  |  `- shared/                   # 共享基础设施（storage/ai_models/mq/document/…）
|  `- tests/                       # 按被测对象分层（architecture/core/shared/engines/features/integration）
|- frontend/                       # Vue 3 + TypeScript 前端
|  |- src/
|  |  |- api/                      # 按领域分组的类型化 API 客户端
|  |  |- components/               # 领域组件（knowledge/common/…）
|  |  |- router/
|  |  |- stores/                   # Pinia
|  |  `- views/                    # 路由级页面（space/user/…）
|- docker/                         # Dockerfile、Nginx、Supervisord 配置
|- docs/                           # 设计文档与导航文档
|- docker-compose.yml
|- deploy.ps1
|- deploy.sh
`- README.md
```

### 主要模块

| 模块 | 路由前缀 | 说明 |
| --- | --- | --- |
| 用户与模型配置 | `/api/v1/user` | 认证、用户管理、六类模型配置与连接测试 |
| 知识空间 | `/api/v1/spaces` | 空间管理、成员管理、权限隔离 |
| 知识库管理 | `/api/v1/spaces/{space_id}/knowledge-bases` | 知识库创建、配置、文档管理 |
| 全局检索 | `/api/v1/search` | 跨空间检索（可访问空间按库 fan-out + RRF 融合，支持 LLM 回答） |
| 知识检索 | `/api/v1/spaces/{space_id}/knowledge-bases/{kb_id}/search` | 搜索模式、检索、Rerank |
| 知识库 Wiki | `/api/v1/spaces/{space_id}/knowledge-bases/{kb_id}/wiki` | Wiki 生成 / 浏览 / 图谱 / 质量巡检 |
| 空间洞察 | `/api/v1/spaces/{space_id}/stats` | 问答量/点踩率/零命中/低分聚合，知识缺口看板与治理视图 |
| 知识运营 | `/api/v1/kb-ops` | 健康报告、统一待办（四源混排）、事件账本与动作登记、冷启动引导、矛盾 / 重复 / 贡献治理视图 |
| 知识库评测 | `/api/v1/spaces/{space_id}/knowledge-bases/{kb_id}/evaluation` | 测试集、评测任务、失败用例五阶段归因、报告对比与导出 |
| Agent API 密钥 | `/api/v1/agent-api` | Agent API 密钥管理与 OpenAI 兼容网关 |
| 通知中心 | `/api/v1/notifications` | 站内通知和偏好设置 |

### 安全特性

- **密钥不落盘**：所有模型 API Key 经 `ENCRYPTION_KEY` 加密存储，配置文件只含 `${VAR}` 占位符；`*.yaml` 与 `.env` 均不进 Git
- **认证与鉴权**：JWT + Redis 黑名单双重管理，登出 / 禁用 / 删除用户即时吊销全部令牌；空间级四层角色权限 + 知识库级细粒度操作校验
- **上传防护**：文件内容与扩展名比对——按文件头魔数判定真实 MIME 类型（内置签名表，含 RIFF / EBML / ftyp 容器的二次判定与 OOXML / EPUB 压缩包的深检），文本类文件没有魔数、按扩展名放行，二进制类文件核验不了即拒绝；防路径遍历的文件名校验；上传大小按模态分治。（校验器在装有可选依赖 python-magic 时会先用 libmagic 探测，但该依赖未声明、镜像里也没装，实际部署用的都是内置签名表。）
- **注入防护**：全量 SQLAlchemy ORM 参数化查询；Pydantic 全量请求校验；模板化 Prompt 注册表管理
- **密码策略**：异步哈希（不阻塞事件循环），管理员密码强度校验（8-30 位四类字符）

## 配置说明

配置系统分两层：**YAML 文件**（结构与环境差异）和 **`.env` 文件**（唯一密钥源）。后端启动时只读取一个配置文件：`backend/src/setting/yaml_config/yaml/default.yaml`（Docker 部署时挂载进容器）；`.env` 是唯一密钥源，`docker compose` 与后端 `ConfigLoader` 都消费它。

<details>
<summary><b>展开完整配置参考（变量表 / Docker 差异 / 本地开发配法）</b></summary>

- **分工**：账户密码/凭据类（`${SECRET_KEY}`、`${MYSQL_ROOT_PASSWORD}` 等纯占位符）只存在 `.env`，缺失解析为 `None` 显性报错；连接参数（host/端点/桶名，`${DB_HOST:127.0.0.1}` 形式）在占位符内带本地基线默认值，本地开发零配置
- 整串占位符的 `true` / `false` / `null` 会归一为原生 bool / None（如 `redis.enabled: "${REDIS_ENABLED:true}"`），布尔开关也能经环境变量表达
- YAML 里不写任何真实密钥；历史上的 `<环境>.yaml` / `local.yaml` 覆盖层已于 2026-10 移除
- 无环境名概念（单一模式）：不存在 development/production 等环境分支，部署差异全部经环境变量占位符表达；内部错误详情永远不写入 HTTP 响应（全量在日志），公网不暴露 Swagger 由 nginx 层保证

根目录 `.env` 的消费方：

1. `docker compose`：插值容器环境变量（`${MYSQL_ROOT_PASSWORD}` 等）并通过 `env_file: .env` 注入 `app` 容器
2. 后端 `ConfigLoader`：启动自动加载（进程环境变量优先，`.env` 不覆盖已 export 的变量），解析 YAML 占位符

| 变量 | 说明 | 消费方 |
| --- | --- | --- |
| `MYSQL_ROOT_PASSWORD` | MySQL root 密码 | `mysql` 容器 + YAML `database.password` |
| `MYSQL_DATABASE` | 数据库名（默认 `novamind_db`） | `mysql` 容器 + YAML `database.database` |
| `MINIO_ROOT_USER` | MinIO 访问账号 | `minio` 容器 + YAML `minio.access_key` |
| `MINIO_ROOT_PASSWORD` | MinIO 访问密码 | `minio` 容器 + YAML `minio.secret_key` |
| `ES_JAVA_OPTS` | Elasticsearch JVM 参数 | `elasticsearch` 容器 |
| `SECRET_KEY` | JWT 签名密钥 | YAML `security.secret_key` |
| `ENCRYPTION_KEY` | 加密密钥 | YAML `security.encryption_key` |
| `ADMIN_PASSWORD` | 管理员初始密码 | YAML `admin.password` |
| `REDIS_ENABLED` | 是否启用 Redis（`true`/`false`，yaml 基线 `true`；`.env.example` 模板未含此键——Docker 形态由 compose 固定注入 `true`，本地开发默认启用、无需设置） | YAML `redis.enabled` |
| `DB_HOST` / `REDIS_HOST` / `MINIO_ENDPOINT` / `MINIO_BUCKET` / `ES_HOST` / `ES_USERNAME` | 后端连接参数：本地用 yaml 占位符内基线值（127.0.0.1 系），**Docker 值由 compose `environment` 块注入**（容器名/生产桶名/ES 空串免认证），不进 `.env` | YAML 对应字段 |
| `HF_ENDPOINT` | 模型下载主源（默认 hf-mirror.com，海外可切官方源） | DeepDoc / faster-whisper 模型下载 |
| `DEEPDOC_MIRRORS` | DeepDoc 模型降级源清单（可选，JSON 数组，主源失败后按序换源，格式见 `.env.example`） | 模型下载降级 |
| `DEEPDOC_DISABLE_MIRRORS` | 置 `1` 禁用降级换源 | 模型下载降级 |
| `CORS_ORIGINS` / `MINIO_SECURE` | 可选调优：跨源 API 消费方存在时收紧 CORS 白名单（默认 `*` 且 credentials 自动禁用）；`MINIO_SECURE=true` 仅 MinIO 经 TLS / 公网可达时需要，compose 内网保持默认 `false` | YAML `cors_origins`、`minio.secure` |
| `DB_SSL` | 可选：`true` 时后端→MySQL 连接走 TLS（跨主机/公网部署开启；compose 内网容器互通保持默认 `false`，`.env.example` 注释化提供） | YAML `database.ssl` |

Docker 部署的差异写在 `docker-compose.yml` 的 `app.environment` 块里：`DB_HOST=mysql`、`REDIS_HOST=redis`、`MINIO_ENDPOINT=minio:9005`、`MINIO_BUCKET=novamind`、`ES_HOST=http://elasticsearch:9200`、`ES_USERNAME=""`/`ES_PASSWORD=""`（空串 = ES 客户端 falsy 短路免认证）。compose `environment` 优先级高于 `env_file`，因此 `.env` 只存账户密码也不影响 Docker 取到正确的连接值；`.env` 里若显式写了同名变量则会被 compose 值覆盖。

本地开发时（无 Docker），配置流程：

1. 从模板复制两个文件（首次仅需一次）：
   ```bash
   cp .env.example .env                      # 仓库根，填入实际密钥
   cd backend/src/setting/yaml_config/yaml
   cp default.example default.yaml
   ```

2. 编辑 `.env`，将数据库、MinIO、Elasticsearch 等密码填入实际值（至少替换全部 `your-*` 占位符）。
   连接参数不需要配——yaml 占位符自带本地基线（127.0.0.1 系，Redis 开）。要改就
   改 `default.yaml` 对应行或启动前 `export VAR_NAME=value`（优先级：进程环境
   变量 > `.env` 文件 > yaml 基线默认值）。

3. 如果使用 Docker Compose 启动基础设施（`docker compose up -d mysql redis minio elasticsearch`），
   容器内服务与 `.env` 密码自动保持一致——`.env` 是唯一密钥源，改密码只改这一处。

</details>

## 模型接入建议

NovaMind 对模型供应方没有强绑定，只要实现 OpenAI 兼容接口，就可以接入大部分能力链路。「模型管理」页按厂商组织注册：左侧厂商目录（OpenAI / DeepSeek / 智谱 / Ollama / 自定义兼容等）→ 新建实例（填一次 API Key / base_url）→ 实例下挂多个模型，注册时自动连接验证（Embedding 自动探测维度），另可设置各类别的显式默认模型。

| 模型类型 | 用途 | 必需性 |
| --- | --- | --- |
| **LLM** | 问答、Agent 对话、Wiki 生成、研究总结 | 必需 |
| **Embedding** | 文档向量化和召回（dimension 自动回填空间配置） | 必需 |
| **Rerank** | 检索结果重排，提高召回质量 | 推荐 |
| **VLM 图片** | 图片描述（OpenAI 兼容等协议） | 按需（图片模态必需） |
| **VLM 视频** | 视频逐帧理解（qwen_video 协议，仅 Qwen 兼容端点） | 按需（视频模态必需） |
| **ASR** | 音频转写 | 可不配（默认走本地 faster-whisper） |

<details>
<summary><b>关于本地语音转写（ASR）与模型选择</b></summary>

音频文档的 ASR 模型有两条路径，可在知识库解析配置的音频分节中选择：

- **本地 Whisper（默认，免费）**：基于 faster-whisper 的本地推理（专用单进程隔离，不阻塞其它任务），模型档位按推理设备自动选择并在部署期预装：没有 GPU 用 `small` 档走 CPU（INT8），有 NVIDIA 显卡并[启用 GPU](#可选启用-nvidia-gpu-加速本地模型) 后用 `large-v3` 档；无需任何 API Key。适合对隐私敏感或不希望产生调用费用的场景；追求更高中文准确率可经 `knowledge_base.parsing.local_whisper_extra_models` 预装其他档位后在下拉直接选择（或下载后把路径填入 `knowledge_base.parsing.local_whisper_model_dir`）
- **云端 ASR（可选）**：使用「模型管理」中配置的 OpenAI Whisper 或 DashScope Paraformer，效果通常更好但按量计费；选择云端模型前请先通过连接测试确认凭证可用

如果你的场景偏中文、多工具调用或长上下文任务，优先选择在这些维度表现稳定的模型。

</details>

## 测试与质量检查

后端测试按被测对象分层（`architecture / core / shared / engines / features / integration`），其中 `architecture` 层含结构门禁：**模块 import 图无环检查（Tarjan SCC）** 与**跨模块私有成员引用检查**，从机器层面防止架构退化。

后端（在 `backend/` 目录下，依赖已通过 `uv sync` 安装时）：

```bash
uv run pytest
uv run pytest -m unit
uv run pytest -m "not slow"
uv run pytest tests/architecture        # 只跑结构门禁
uv run pytest tests/features/knowledge_space   # 只跑某个领域
```

前端：

```bash
cd frontend
npm run type-check
npm run test:unit -- --run   # 加 --run 跑完退出；不加会进入 vitest watch 模式
npm run lint
npm run format
```

## 常见问题 FAQ

<details>
<summary><b>Elasticsearch 启动即退出，日志报 vm.max_map_count 太低？</b></summary>

见[快速开始](#快速开始)顶部的通用前置条件——设置 `vm.max_map_count >= 262144` 后重启 ES 容器。
</details>

<details>
<summary><b>宿主机 80 端口被占用，容器启动失败？</b></summary>

Docker Compose 将应用容器映射为 `"80:8080"`（宿主机 80 → 容器 8080）。宿主机 80 已被 nginx / apache 等占用时，`docker compose up` 会报端口绑定失败。把 `docker-compose.yml` 中 `app` 服务端口映射的宿主机侧改成空闲端口（如 `"8000:8080"`）后重启，此后经 `http://localhost:8000` 访问。注意 `deploy.sh` 的健康检查固定探测 `http://localhost/health`，改端口后会误报 unhealthy，可忽略或手动探测新端口的 `/health`。
</details>

<details>
<summary><b>管理员密码是多少？</b></summary>

Docker 一键部署后，用户名 `admin`，初始密码在根目录 `.env` 的 `ADMIN_PASSWORD` 中。首次登录后建议立即修改。
</details>

<details>
<summary><b>PDF 解析出 0 字符 / 提示改用 DeepDoc 策略？</b></summary>

「默认（Python 文字层）」策略只抽取 PDF 自带文字层，扫描件和图片型 PDF 文字层为空。在知识库解析配置中把 PDF 解析策略切到 **DeepDoc（文字层 + OCR 融合）**。DeepDoc 依赖视觉模型，确认部署期模型下载成功（`/health/detailed` 可查）。
</details>

<details>
<summary><b>音频文档解析失败，提示本地模型未找到？</b></summary>

本地语音模型（档位按设备自动选择：有 GPU 是 faster-whisper-large-v3，没有 GPU 是 faster-whisper-small）在部署期下载，若该步失败或采用手动部署方式跳过了下载，按[方式二](#方式二手动-docker-部署)中的命令补齐；本地开发则运行 `uv run python scripts/download_faster_whisper_model.py`。也可以在知识库配置中改用已配置的云端 ASR 模型。

日志若出现「本地 ASR 默认档 small 未预装（设备 cpu），暂用已下载的 large-v3 档转写」，说明这台机器当前用不了 GPU、但本地只有 large-v3：此时仍能转写（较慢），重新运行 `bash deploy.sh` 或按日志提示执行下载命令即可切到 small。
</details>

<details>
<summary><b>模型该配在哪？和知识库配置什么关系？</b></summary>

两层：「模型管理」页配置模型本身（厂商 → 实例持 API Key / base_url → 实例下注册模型，Embedding 自动探测 dimension），是用户级资源；知识库 / 空间配置只**引用**模型名（如空间的 embedding 模型、知识库解析配置里的 VLM / ASR 模型）——运行时按模型名解析凭据，改名不会跟随已存的引用。模型管理里没有的模型不会出现在功能下拉中——唯一例外是本地 Whisper 档位：系统供给（启动期自动注册为公用模型行），不经向导配置即出现在 ASR 下拉中。
</details>

<details>
<summary><b>文档处理卡在某个步骤怎么办？</b></summary>

任务列表可展开查看节点级进度（parsed → split → embedded → indexed），失败会标记具体节点和错误信息。支持取消（正在执行的步骤完成后终止）和重试（已完成步骤经指纹匹配直接复用，不重复付费调用）。服务重启后卡住的任务会在启动期自动恢复或标记失败。
</details>

<details>
<summary><b>长视频解析后只覆盖了前几分钟？</b></summary>

视频抽帧受「最大帧数」（`max_frames`，默认 60）封顶，抽满即停而非均匀采样全片。1 小时视频按 5 秒间隔需要约 720 帧，请在知识库解析配置中把最大帧数调大（长视频建议 300+），或选择「自适应代表帧」策略（粗采候选 + 全局最远点采样，用最少帧覆盖全片）。注意 VLM 描述耗时随帧数线性增长；解析完成后也可对重要视频按需生成「叙事文档」（章节化连贯叙事），把碎片描述浓缩为可直接问答的全片知识文档。
</details>

<details>
<summary><b>换 Embedding 模型后旧文档还能搜到吗？</b></summary>

空间存在文档（解析失败文档除外）时，修改 embedding 配置会被门禁拦截（不同模型向量不兼容，混用会导致检索失效）。需要换模型时请新建空间。dimension 变更同样受此门禁保护。
</details>

## 项目状态

项目处于积极开发期：多模态解析、混合检索与 RAG 问答等核心链路已稳定；评测归因与知识运营闭环的骨架已建成（四源统一待办 / 事件账本 / 冷启动引导 / 15 类归因 / 回归告警），进入真实使用验证期。近期重点：

- 运营飞轮真实数据验证：冷启动引导接入真实空间、打开质量基线跑批、跑通「缺口 → 补文档 → 转测试集 → 评测归因 → 待办处置 → 回归验证」完整一圈
- 对外消费面真实接入验证：MCP / OpenAI 网关 / Claude Code skill 在真实 agent 宿主工作流中的使用打磨
- 多模态解析深度与常用格式覆盖的持续增强
- 前端真实业务测试补齐，而不是只停留在最小基线

更具体的阶段目标见 [`ROADMAP.md`](./ROADMAP.md)。

## 文档导航

- 总体文档入口：[`docs/README.md`](./docs/README.md)
- 公开路线图：[`ROADMAP.md`](./ROADMAP.md)
- 仓库结构导航：[`docs/project-structure-navigation.md`](./docs/project-structure-navigation.md)
- 知识处理链路详解：[`docs/knowledge-space/current/document-processing-flow.md`](./docs/knowledge-space/current/document-processing-flow.md)
- Wiki 架构：[`docs/knowledge-space/current/wiki-architecture.md`](./docs/knowledge-space/current/wiki-architecture.md)
- 知识库配置结构：[`docs/knowledge-space/current/knowledge-config-structure-design.md`](./docs/knowledge-space/current/knowledge-config-structure-design.md)
- 对外 API 使用参考：[`docs/agent/api-reference.md`](./docs/agent/api-reference.md)（MCP / OpenAI 网关 / API key 管理三消费面；Claude Code 接入指南与 skill 分发包在同目录）
- 后端说明：[`backend/README.md`](./backend/README.md)（API 参考在 [`backend/docs/api/`](./backend/docs/api/)）
- 前端说明：[`frontend/README.md`](./frontend/README.md)
- 贡献指南：[`CONTRIBUTING.md`](./CONTRIBUTING.md)
- 安全策略：[`SECURITY.md`](./SECURITY.md)
- 支持方式：[`SUPPORT.md`](./SUPPORT.md)

## 开源协作

作为公开仓库，建议从以下入口开始：

- 使用根 README 完成首次启动和环境准备
- 使用 `ROADMAP.md` 了解当前阶段重点建设方向
- 使用 `docs/README.md` 找到架构、知识库和前端相关设计文档
- 提交 PR 前运行与改动相关的测试、类型检查和 lint
- 涉及配置、文档、截图或运维流程的改动，请一并更新对应文档
- 反馈与讨论：在 [GitHub Issues](https://github.com/SpaceshiptoMoon/NovaMind/issues) 提交问题，仓库已内置 bug / feature / 文档三类 Issue 模板

## 许可证

This repository is released under the [MIT License](./LICENSE).

<div align="center">

**如果 NovaMind 对你有帮助，欢迎点一个 Star ⭐**

</div>

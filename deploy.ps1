$ErrorActionPreference = "Stop"

# 运行方式（Windows 默认执行策略 Restricted 会拒绝运行脚本）：
#   powershell -ExecutionPolicy Bypass -File deploy.ps1 [command]

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RootDir

function Write-Info($Message) { Write-Host "[INFO] $Message" -ForegroundColor Green }
function Write-Warn($Message) { Write-Host "[WARN] $Message" -ForegroundColor Yellow }
function Write-Err($Message) { Write-Host "[ERROR] $Message" -ForegroundColor Red }
function Write-Step($Message) { Write-Host "[STEP] $Message" -ForegroundColor Cyan }

function Show-Banner {
    Write-Host ""
    Write-Host "NovaMind Docker Deploy" -ForegroundColor White
    Write-Host ""
}

function Test-Command($Name) {
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "Missing required command: $Name"
    }
}

function Test-DockerEnvironment {
    Write-Step "Checking Docker environment"
    Test-Command "docker"
    # EAP=Stop 下 `docker info *> $null` 会把 stderr 记录升级为 terminating error，
    # daemon 未启动时用户看到的是裸 NativeCommandError——改为先取输出再判退出码，
    # daemon 停止/Compose 缺失时给出对齐 deploy.sh 的友好提示。
    $dockerInfo = docker info 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "Docker daemon is not running. Start Docker Desktop first, then retry."
    }
    # 同 docker info 的捕获模式：EAP=Stop 下 `*> $null` 会把 stderr 记录升级为
    # terminating error，Compose 缺失时用户看到裸 NativeCommandError 而非下方提示
    $composeVersion = docker compose version 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "Docker Compose V2 is required (docker compose version failed)."
    }
}

# 全系统标准（2026-11）：本地模型安装时检测 GPU——有卡且总显存达标装 GPU 版依赖，
# 否则 CPU 版。一次探测、两个结论，同时决定视觉与语音两条链路的构建 flavor：
#   VISION_GPU=true -> Dockerfile 原子置换 onnxruntime -> onnxruntime-gpu（+torch）
#   ASR_GPU=true    -> Dockerfile 追加 asr-gpu extra（CTranslate2 的 cuBLAS）
# 检测必须在宿主侧（build 容器内见不到 nvidia-smi）。阈值
# VISION_GPU_MIN_TOTAL_MB 可用环境变量覆盖（默认 6144）。运行时唯一探针会复核并
# 按实际环境兜底 CPU——装错方向不影响正确性，只是镜像变大。
function Set-LocalGpuEnv {
    $minMb = if ($env:VISION_GPU_MIN_TOTAL_MB) { [int]$env:VISION_GPU_MIN_TOTAL_MB } else { 6144 }
    $nvidiaSmi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
    if ($nvidiaSmi) {
        $totalMb = $null
        try {
            # 对齐 docker info 的捕获模式：先取全部输出（含 stderr）再判退出码。
            # 旧写法 `2>$null` 在 EAP=Stop 下会把 stderr 记录升级为 terminating error
            # 被 catch 吞掉 -> $totalMb=$null -> 有达标 GPU 也静默按 CPU 构建。
            $smiOutput = @(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>&1)
            if ($LASTEXITCODE -eq 0 -and $smiOutput.Count -gt 0) {
                $raw = $smiOutput[0]
                if ($raw) { $totalMb = [int]($raw.ToString().Trim()) }
            }
        } catch { $totalMb = $null }
        if ($totalMb -and $totalMb -ge $minMb) {
            $env:VISION_GPU = "true"
            $env:ASR_GPU = "true"
            Write-Info "GPU detected: ${totalMb}MiB total >= ${minMb}MiB -> VISION_GPU=true ASR_GPU=true (GPU build: torch + onnxruntime-gpu + cuBLAS)"
            return
        }
        $totalMbText = if ($totalMb) { "$totalMb" } else { "unknown" }
        Write-Info "GPU detected but VRAM ${totalMbText}MiB < ${minMb}MiB threshold -> VISION_GPU=false ASR_GPU=false (CPU build)"
        $env:VISION_GPU = "false"
        $env:ASR_GPU = "false"
        return
    }
    $env:VISION_GPU = "false"
    $env:ASR_GPU = "false"
    Write-Info "No usable NVIDIA GPU detected -> VISION_GPU=false ASR_GPU=false (CPU build)"
}

function Invoke-ComposeStep {
    param([string]$Description, [string[]]$ArgumentList)
    # 关键 compose 步骤统一走这里：检查 $LASTEXITCODE，失败即终止，
    # 避免 build 失败后仍继续跑模型下载和健康轮询（对齐 deploy.sh 的 set -e 语义）。
    Write-Step $Description
    & docker @ArgumentList
    if ($LASTEXITCODE -ne 0) {
        throw "$Description failed (docker compose exit code $LASTEXITCODE)."
    }
}

function New-RandomPassword([int]$Length = 16) {
    # 含大小写+数字，保证生成的管理员密码满足后端强度校验（四类字符缺一不可）
    $chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789".ToCharArray()
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $bytes = New-Object byte[] $Length
    $rng.GetBytes($bytes)
    -join ($bytes | ForEach-Object { $chars[$_ % $chars.Length] })
}

function New-RandomHex([int]$Bytes = 16) {
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $buffer = New-Object byte[] $Bytes
    $rng.GetBytes($buffer)
    -join ($buffer | ForEach-Object { $_.ToString("x2") })
}

function Ensure-EnvFile {
    if (Test-Path ".env") {
        Write-Info ".env already exists"
        # 占位值守卫（M-05）：已存在的 .env 若仍含模板公开占位值，密钥等同公开。
        # 不做静默替换（避免覆盖用户已改过的其余值），报错退出让人工替换。
        # 占位串是纯 ASCII，任何编码下按序读取都逐字节可匹配。
        $placeholders = @(
            "your-mysql-password",
            "your-minio-access-key",
            "your-minio-secret-key",
            "your-jwt-secret-key",
            "your-aes256-encryption-key",
            "your-admin-password"
        )
        $leaked = @()
        foreach ($p in $placeholders) {
            if (Select-String -Path (Join-Path $RootDir ".env") -Pattern $p -SimpleMatch -Quiet) {
                $leaked += $p
            }
        }
        if ($leaked.Count -gt 0) {
            throw (".env still contains template placeholder values: " + ($leaked -join ", ") +
                ". These are public repository values (credentials effectively leaked). " +
                "Replace them with strong random values in .env, then re-run.")
        }
        return
    }

    if (-not (Test-Path ".env.example")) {
        throw "Missing .env.example"
    }

    Write-Step "Creating .env from .env.example"
    Copy-Item ".env.example" ".env"

    # 显式 UTF-8（无 BOM）读写，禁用 Get-Content/Set-Content：Windows PowerShell 5.1
    # 对无 BOM 文件按 ANSI（中文系统 = GBK）解码再重编码，模板里的中文注释会产出
    # 非法 UTF-8 的 .env——docker compose 能读，但后端 python-dotenv 以 UTF-8 打开
    # 直接 UnicodeDecodeError，启动崩溃循环。.NET API 在 PS 5.1/7 下行为一致。
    $envPath = Join-Path $RootDir ".env"
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $content = [System.IO.File]::ReadAllText($envPath, [System.Text.Encoding]::UTF8)
    $content = $content.Replace("your-mysql-password", (New-RandomHex 16))
    $content = $content.Replace("your-minio-access-key", (New-RandomPassword 8))
    $content = $content.Replace("your-minio-secret-key", (New-RandomPassword 16))
    $content = $content.Replace("your-jwt-secret-key", (New-RandomHex 32))
    $content = $content.Replace("your-aes256-encryption-key", (New-RandomHex 16))
    # Admin@ 前缀带大写+特殊字符；追加固定段保证小写与数字必现（随机 hex 可能全同字符类，
    # 例如全小写无大写、全字母无数字），彻底满足四类字符校验。
    $content = $content.Replace("your-admin-password", "Admin@1$(New-RandomPassword 8)")
    [System.IO.File]::WriteAllText($envPath, $content, $utf8NoBom)

    Write-Info ".env created"
}

function Ensure-ConfigFiles {
    if (-not (Test-Path "backend/src/setting/yaml_config/yaml/default.yaml")) {
        Write-Step "Creating backend default.yaml"
        Copy-Item "backend/src/setting/yaml_config/yaml/default.example" "backend/src/setting/yaml_config/yaml/default.yaml"
    } else {
        Write-Info "backend default.yaml already exists"
    }
}

function Wait-AppHealth([int]$TimeoutSeconds = 180) {
    Write-Step "Waiting for application health"
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)

    while ((Get-Date) -lt $deadline) {
        try {
            Invoke-WebRequest -Uri "http://localhost/health" -UseBasicParsing -TimeoutSec 5 *> $null
            Write-Info "Application health check passed"
            return $true
        } catch {
            Start-Sleep -Seconds 5
        }
    }

    Write-Warn "Health check did not pass within $TimeoutSeconds seconds"
    Write-Warn "The app may still be starting (model downloads, DB migrations). Inspect with: .\deploy.ps1 logs"
    return $false
}

function Show-Summary {
    param([bool]$Healthy = $true)
    Write-Host ""
    docker compose ps
    Write-Host ""
    if (-not $Healthy) {
        Write-Warn "Deployment finished but the health check did NOT pass — do not treat this as a success."
        Write-Warn "Check logs: .\deploy.ps1 logs   Detailed component status: Invoke-WebRequest http://localhost/health/detailed"
    } else {
        Write-Host "Frontend: http://localhost"
        Write-Host "API docs: not exposed in Docker deploy (backend 8100 is container-internal only;"
        Write-Host "          nginx does not proxy /docs). Local dev mode: http://localhost:8100/docs"
        Write-Host "MinIO S3 API: http://localhost:9005 (no web console in this MinIO release; credentials in .env: MINIO_ROOT_USER / MINIO_ROOT_PASSWORD)"
    }
    Write-Host ""
}

function Read-EnvHfEndpoint {
    # 从 .env 读 HF_ENDPOINT（部署期下载与运行期同源）。
    # 优先级：进程环境变量 > .env 文件值 > 默认值。
    # 不用进程默认值直接兜底的原因：docker compose run -e 的优先级高于服务的
    # env_file，兜底会把用户在 .env 里配置的官方源覆盖回默认镜像。
    $value = ""
    if (Test-Path ".env") {
        $line = Get-Content ".env" | Where-Object { $_ -match '^HF_ENDPOINT=' } | Select-Object -Last 1
        if ($line) { $value = ($line -replace '^HF_ENDPOINT=', '') -replace '"', '' }
    }
    if ($env:HF_ENDPOINT) { return $env:HF_ENDPOINT }
    if ($value) { return $value }
    return "https://huggingface.co"
}

function Invoke-PrepareDeepdocModels {
    # 模型必须在部署期就绪（运行期下载仅是兜底）：deepdoc prepare 下载 OCR/版面/表格
    # 视觉模型 + 段落合并 XGBoost + 公式识别 pix2text-mfr（含 INT8 量化），落宿主机
    # ./backend/.cache/deepdoc（compose 已挂载为 /app/.cache/deepdoc，容器重建不丢）。
    Write-Step "Preparing DeepDoc models (deploy-time download)"
    New-Item -ItemType Directory -Force -Path "backend/.cache/deepdoc" | Out-Null

    # 下载源从 .env 的 HF_ENDPOINT 读取（默认官方源，国内环境在 .env 里配 hf-mirror.com）。
    # 主源失败后的降级换源清单由 .env 的 DEEPDOC_MIRRORS 配置（见 .env.example）。
    # --user 0：宿主机目录属主 uid 与容器 appuser 不同也能写入；文件默认 644，
    # 运行容器 appuser 只读即可。--no-deps：模型下载不依赖 mysql/redis 等基础设施。
    $hfEndpoint = Read-EnvHfEndpoint
    docker compose run --rm --no-deps --user 0 `
        -e PYTHONPATH=/app/src `
        -e "HF_ENDPOINT=$hfEndpoint" `
        app python -m novamind.engines.document.integrations.deepdoc `
        prepare --include-text-concat --include-formula
    if ($LASTEXITCODE -ne 0) {
        Write-Warn "DeepDoc model download failed — parsing will degrade (formula recognition skipped,"
        Write-Warn "deepdoc full mode unavailable). Retry manually after fixing the network:"
        Write-Warn "  docker compose run --rm --no-deps --user 0 -e PYTHONPATH=/app/src -e HF_ENDPOINT=`"$hfEndpoint`" app python -m novamind.engines.document.integrations.deepdoc prepare --include-text-concat --include-formula"
        Write-Warn "After the app is up, verify via: curl -s http://localhost/health/detailed (see deepdoc_models)"
    } else {
        Write-Info "DeepDoc models ready under ./backend/.cache/deepdoc"
    }
}

function Invoke-PrepareLocalWhisperModel {
    # 本地 ASR 默认模型部署期预装：音频文档未显式配置 asr_model 时默认走本地
    # faster-whisper 转写，模型缺失会让音频解析直接失败。
    # 档位按 YAML knowledge_base.parsing.local_whisper_model 解析（下载脚本内
    # 同一优先级：--model 参数 > YAML > 按推理设备选默认档——容器内有 CUDA 用
    # large-v3，没有则只下 small，与运行时一致）；落宿主机
    # ./backend/.cache/faster-whisper/{档位}（compose 挂载为
    # /app/.cache/faster-whisper，容器重建不丢；运行时按同一档位名解析目录）。
    Write-Step "Preparing local faster-whisper model (deploy-time download)"
    New-Item -ItemType Directory -Force -Path "backend/.cache/faster-whisper" | Out-Null

    $hfEndpoint = Read-EnvHfEndpoint
    docker compose run --rm --no-deps --user 0 `
        -e PYTHONPATH=/app/src `
        -e "HF_ENDPOINT=$hfEndpoint" `
        app python scripts/download_faster_whisper_model.py
    if ($LASTEXITCODE -ne 0) {
        Write-Warn "faster-whisper model download failed — audio parsing without an explicit"
        Write-Warn "asr_model will fail until the model is in place. Retry manually:"
        Write-Warn "  docker compose run --rm --no-deps --user 0 -e PYTHONPATH=/app/src -e HF_ENDPOINT=`"$hfEndpoint`" app python scripts/download_faster_whisper_model.py [--model <tiny|base|small|medium|large-v2|large-v3>]"
        Write-Warn "Or set knowledge_base.parsing.local_whisper_model_dir to an existing model path."
    } else {
        Write-Info "faster-whisper model ready under ./backend/.cache/faster-whisper/"
    }

    # 配置清单中的额外档位（knowledge_base.parsing.local_whisper_extra_models，
    # 属性路径与 yaml_config/config.py 的 ParsingConfig 字段耦合）：幂等逐档下载
    # （脚本对已存在档位校验后跳过）；清单为空则零动作。读取失败（YAML 配置错误/
    # 容器不可用）必须告警而非静默——吞成「清单为空」会让额外档位无声丢失。
    # 单行 python -c：内嵌换行在 PS 5.1 原生命令传参下不可靠。
    $extraTiersRaw = docker compose run --rm --no-deps --user 0 -e PYTHONPATH=/app/src `
        app python -c "from novamind.setting.yaml_config import get_config; tiers = getattr(get_config().knowledge_base.parsing, 'local_whisper_extra_models', None) or []; print(' '.join(t for t in tiers if isinstance(t, str) and t))"
    if ($LASTEXITCODE -ne 0) {
        Write-Warn "读取 local_whisper_extra_models 失败（YAML 配置错误或容器不可用）——跳过额外档位下载"
    } else {
        foreach ($tier in ($extraTiersRaw -split '\s+' | Where-Object { $_ })) {
            Write-Step "下载配置清单档位: $tier"
            docker compose run --rm --no-deps --user 0 `
                -e PYTHONPATH=/app/src `
                -e "HF_ENDPOINT=$hfEndpoint" `
                app python scripts/download_faster_whisper_model.py --model $tier
            if ($LASTEXITCODE -ne 0) {
                Write-Warn "extra tier $tier download failed — skipped (does not affect startup)"
            } else {
                Write-Info "extra whisper tier ready: $tier"
            }
        }
    }
}

function Invoke-Deploy {
    Show-Banner
    Test-DockerEnvironment
    Set-LocalGpuEnv
    Ensure-EnvFile
    Ensure-ConfigFiles
    Invoke-ComposeStep -Description "Building and starting services" -ArgumentList @("compose", "up", "-d", "--build")
    Invoke-PrepareDeepdocModels
    Invoke-PrepareLocalWhisperModel
    $healthy = Wait-AppHealth 180
    Show-Summary -Healthy $healthy
}

function Invoke-Update {
    Show-Banner
    Test-DockerEnvironment
    Set-LocalGpuEnv
    # update 不做首次初始化：.env 缺失时重新生成随机密钥会与既有数据卷的密码失配，
    # 因此缺失即终止；default.yaml 缺失则从模板幂等补齐（无密钥、无副作用）
    if (-not (Test-Path ".env")) {
        throw ".env not found — run .\deploy.ps1 first. update intentionally does not regenerate secrets (would desync with existing data volumes)."
    }
    Ensure-ConfigFiles
    Invoke-ComposeStep -Description "Rebuilding app service" -ArgumentList @("compose", "up", "-d", "--build", "app")
    Invoke-PrepareDeepdocModels
    Invoke-PrepareLocalWhisperModel
    $healthy = Wait-AppHealth 120
    Show-Summary -Healthy $healthy
}

function Invoke-Status {
    Test-DockerEnvironment
    docker compose ps
    # 失败即以非零退出（对齐 deploy.sh 的 set -e 语义），调用方/CI 才能感知
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

function Invoke-Logs {
    Test-DockerEnvironment
    docker compose logs -f app
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

function Invoke-Stop {
    Test-DockerEnvironment
    docker compose down
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

function Invoke-Clean {
    Test-DockerEnvironment
    Write-Warn "This will remove all containers and volumes."
    $reply = Read-Host "Type YES to continue"
    if ($reply -ne "YES") {
        Write-Info "Cancelled"
        return
    }
    docker compose down -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

function Show-Help {
    @"
Usage:
  .\deploy.ps1 [command]

Commands:
  deploy   Build and start the full stack
  update   Rebuild and restart the app service
  status   Show compose service status
  logs     Follow app logs
  stop     Stop services
  clean    Stop services and remove volumes
  help     Show this help
"@ | Write-Host
}

$Command = if ($args.Count -gt 0) { $args[0].ToLower() } else { "deploy" }

switch ($Command) {
    "deploy" { Invoke-Deploy }
    "update" { Invoke-Update }
    "status" { Invoke-Status }
    "logs" { Invoke-Logs }
    "stop" { Invoke-Stop }
    "clean" { Invoke-Clean }
    "help" { Show-Help }
    "--help" { Show-Help }
    "-h" { Show-Help }
    default {
        Write-Err "Unknown command: $Command"
        Show-Help
        exit 1
    }
}

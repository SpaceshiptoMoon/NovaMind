#!/bin/bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m'

info() { echo -e "${GREEN}[INFO]${NC} $1"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1"; }
step() { echo -e "${CYAN}[STEP]${NC} $1"; }

banner() {
  echo ""
  echo -e "${BOLD}NovaMind Docker Deploy${NC}"
  echo ""
}

require_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    error "Missing required command: $1"
    exit 1
  fi
}

check_docker() {
  step "Checking Docker environment"
  require_cmd docker
  docker info >/dev/null 2>&1 || { error "Docker daemon is not running"; exit 1; }
  docker compose version >/dev/null 2>&1 || { error "Docker Compose V2 is required"; exit 1; }
}

# 全系统标准（2026-11）：本地模型安装时检测 GPU——有卡且总显存达标装 GPU 版依赖，
# 否则 CPU 版。一次探测、两个结论，同时决定视觉与语音两条链路的构建 flavor：
#   VISION_GPU=true -> Dockerfile 原子置换 onnxruntime -> onnxruntime-gpu（+torch）
#   ASR_GPU=true    -> Dockerfile 追加 asr-gpu extra（CTranslate2 的 cuBLAS）
# 结果经环境变量传给 compose build args 插值。检测必须在宿主侧：docker build
# 容器内见不到 nvidia-smi。
# 阈值 VISION_GPU_MIN_TOTAL_MB 可用环境变量覆盖（默认 6144：ASR large-v3 ~1.5GB +
# DeepDoc 视觉各会话 ~2GB + 余量）。运行时唯一探针会用同一判据复核并按实际环境
# 兜底 CPU——装错方向（无卡机器误装 GPU 版）不影响正确性，只是镜像变大。
detect_local_gpu() {
  local min_mb="${VISION_GPU_MIN_TOTAL_MB:-6144}"
  if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi >/dev/null 2>&1; then
    local total_mb
    total_mb="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d '[:space:]')"
    if [[ "${total_mb:-0}" =~ ^[0-9]+$ ]] && [[ "$total_mb" -ge "$min_mb" ]]; then
      export VISION_GPU=true ASR_GPU=true
      info "GPU detected: ${total_mb}MiB total >= ${min_mb}MiB -> VISION_GPU=true ASR_GPU=true (GPU build: torch + onnxruntime-gpu + cuBLAS)"
    else
      export VISION_GPU=false ASR_GPU=false
      info "GPU detected but VRAM ${total_mb:-unknown}MiB < ${min_mb}MiB threshold -> VISION_GPU=false ASR_GPU=false (CPU build)"
    fi
  else
    export VISION_GPU=false ASR_GPU=false
    info "No usable NVIDIA GPU detected -> VISION_GPU=false ASR_GPU=false (CPU build)"
  fi
}

# 密码/密钥生成直接内联在 ensure_env 的 python heredoc 中（无独立函数）

ensure_env() {
  if [[ -f .env ]]; then
    info ".env already exists"
    # 占位值守卫（M-05）：已存在的 .env 若仍含模板公开占位值，密钥等同公开。
    # 不做静默替换（避免覆盖用户已改过的其余值），报错退出让人工替换。
    local leaked=""
    for placeholder in your-mysql-password your-minio-access-key your-minio-secret-key \
                       your-jwt-secret-key your-aes256-encryption-key your-admin-password; do
      if grep -q "$placeholder" .env; then
        leaked="$leaked $placeholder"
      fi
    done
    if [[ -n "$leaked" ]]; then
      error ".env still contains template placeholder values:$leaked"
      error "These are public repository values (credentials effectively leaked). Replace them with strong random values in .env, then re-run."
      exit 1
    fi
    return
  fi

  # python 只在首次生成 .env 时需要（密码/密钥随机段）。
  # 探测放在 .env 不存在分支内：无 python 的 Linux 宿主机二次部署/update
  # 不再被无谓阻断。Windows Git Bash 的 `python` 可能是 WindowsApps 存根
  # （退出码 49、不执行代码），实跑检查可筛掉；Linux 新装机常常只有 python3，按 python → python3 顺序探测。
  PYTHON_BIN=""
  for candidate in python python3; do
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c "import secrets" >/dev/null 2>&1; then
      PYTHON_BIN="$candidate"
      break
    fi
  done
  if [[ -z "$PYTHON_BIN" ]]; then
    error "python is required by deploy.sh to generate secrets but was not found or is not runnable."
    error "On Windows, use deploy.ps1 instead (pure PowerShell, no python dependency):"
    error "  powershell -ExecutionPolicy Bypass -File deploy.ps1"
    error "On Linux/Debian/Ubuntu, install it with: sudo apt-get install python3"
    exit 1
  fi

  if [[ ! -f .env.example ]]; then
    error "Missing .env.example"
    exit 1
  fi

  step "Creating .env from .env.example"
  cp .env.example .env

  "$PYTHON_BIN" - <<'PY'
from pathlib import Path
import secrets
import string

env_path = Path(".env")
text = env_path.read_text(encoding="utf-8")

def password(length: int) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))

replacements = {
    "your-mysql-password": secrets.token_hex(16),
    "your-minio-access-key": password(8),
    "your-minio-secret-key": password(16),
    "your-jwt-secret-key": secrets.token_hex(32),
    "your-aes256-encryption-key": secrets.token_hex(16),
    # 管理员密码必须满足后端强度校验（大写+小写+数字+特殊字符，8-30 位）；
    # admin 账户已存在时 reset_password_if_exists 会在每次重启走 UserUpdate 校验，
    # 校验失败 = 启动期 ValidationError 崩溃循环。Admin@1 前缀固定带大写/特殊字符/
    # 数字，随机段保证小写必现（token_hex 可能全同字符类）。
    "your-admin-password": f"Admin@1{secrets.token_hex(8)}",
}

for old, new in replacements.items():
    text = text.replace(old, new)

env_path.write_text(text, encoding="utf-8")
PY

  info ".env created"
}

ensure_configs() {
  if [[ ! -f backend/src/setting/yaml_config/yaml/default.yaml ]]; then
    step "Creating backend default.yaml"
    cp backend/src/setting/yaml_config/yaml/default.example backend/src/setting/yaml_config/yaml/default.yaml
  else
    info "backend default.yaml already exists"
  fi
}

wait_for_health() {
  local timeout="${1:-180}"
  local elapsed=0

  step "Waiting for services to become healthy"

  # curl 是唯一探测手段：缺失时无法给出健康结论即如实告警（失败方向安全，
  # 不误报成功）；单次探测 --max-time 5，端口未监听时不再无限挂起拖慢轮询
  if ! command -v curl >/dev/null 2>&1; then
    warn "curl not found — cannot poll http://localhost/health; skipping health check"
    return 1
  fi

  while [[ "$elapsed" -lt "$timeout" ]]; do
    if curl -sf --max-time 5 http://localhost/health >/dev/null 2>&1; then
      info "Application health check passed"
      return 0
    fi
    sleep 5
    elapsed=$((elapsed + 5))
  done

  warn "Health check did not pass within ${timeout}s"
  warn "The app may still be starting (model downloads, DB migrations). Inspect with: bash deploy.sh logs"
  return 1
}

print_summary() {
  local healthy="${1:-}"
  echo ""
  docker compose ps
  echo ""
  if [[ "$healthy" == "unhealthy" ]]; then
    warn "Deployment finished but the health check did NOT pass — do not treat this as a success."
    warn "Check logs: bash deploy.sh logs   Detailed component status: curl -s http://localhost/health/detailed"
  else
    echo "Frontend: http://localhost"
    echo "API docs: not exposed in Docker deploy (backend 8100 is container-internal only;"
    echo "          nginx does not proxy /docs). Local dev mode: http://localhost:8100/docs"
    echo "MinIO S3 API: http://localhost:9005 (no web console in this MinIO release; credentials in .env: MINIO_ROOT_USER / MINIO_ROOT_PASSWORD)"
  fi
}

# 从 .env 读 HF_ENDPOINT（部署期下载与运行期同源）。
# 优先级：进程环境变量 > .env 文件值 > 默认值。
# 不用 shell 默认值兜底（${HF_ENDPOINT:-...}）的原因：docker compose run -e 的优先级高于服务的 env_file，
# 兜底会把用户在 .env 里配置的官方源覆盖回默认镜像。
read_env_hf_endpoint() {
  local value=""
  if [[ -f .env ]]; then
    value="$(grep -E '^HF_ENDPOINT=' .env | tail -n 1 | cut -d '=' -f 2- | tr -d '
' | sed 's/^"//; s/"$//')"
  fi
  if [[ -n "${HF_ENDPOINT:-}" ]]; then
    echo "$HF_ENDPOINT"
  elif [[ -n "$value" ]]; then
    echo "$value"
  else
    echo "https://huggingface.co"
  fi
}

prepare_deepdoc_models() {
  # 模型必须在部署期就绪（运行期下载仅是兜底）：deepdoc prepare 下载 OCR/版面/表格
  # 视觉模型 + 段落合并 XGBoost + 公式识别 pix2text-mfr（含 INT8 量化），落宿主机
  # ./backend/.cache/deepdoc（compose 已挂载为 /app/.cache/deepdoc，容器重建不丢）。
  step "Preparing DeepDoc models (deploy-time download)"
  mkdir -p backend/.cache/deepdoc

  # 下载源从 .env 的 HF_ENDPOINT 读取（默认官方源，国内环境在 .env 里配 hf-mirror.com）。
  # 主源失败后的降级换源清单由 .env 的 DEEPDOC_MIRRORS 配置（见 .env.example）。
  # --user 0：宿主机目录属主 uid 与容器 appuser 不同也能写入；文件默认 644，
  # 运行容器 appuser 只读即可。--no-deps：模型下载不依赖 mysql/redis 等基础设施。
  if docker compose run --rm --no-deps --user 0 \
      -e PYTHONPATH=/app/src \
      -e HF_ENDPOINT="$(read_env_hf_endpoint)" \
      app python -m novamind.engines.document.integrations.deepdoc \
      prepare --include-text-concat --include-formula; then
    info "DeepDoc models ready under ./backend/.cache/deepdoc"
  else
    warn "DeepDoc model download failed — parsing will degrade (formula recognition skipped,"
    warn "deepdoc full mode unavailable). Retry manually after fixing the network:"
    warn "  docker compose run --rm --no-deps --user 0 \\"
    warn "    -e PYTHONPATH=/app/src -e HF_ENDPOINT=\"$(read_env_hf_endpoint)\" \\"
    warn "    app python -m novamind.engines.document.integrations.deepdoc prepare --include-text-concat --include-formula"
    warn "After the app is up, verify via: curl -s http://localhost/health/detailed | grep -A3 deepdoc_models"
  fi
}

prepare_local_whisper_model() {
  # 本地 ASR 默认模型部署期预装：音频文档未显式配置 asr_model 时默认走本地
  # faster-whisper 转写，模型缺失会让音频解析直接失败。
  # 档位按 YAML knowledge_base.parsing.local_whisper_model 解析（下载脚本内
  # 同一优先级：--model 参数 > YAML > 按推理设备选默认档——容器内有 CUDA 用
  # large-v3，没有则只下 small，与运行时一致）；落宿主机
  # ./backend/.cache/faster-whisper/{档位}（compose 挂载为
  # /app/.cache/faster-whisper，容器重建不丢；运行时按同一档位名解析目录）。
  step "Preparing local faster-whisper model (deploy-time download)"
  mkdir -p backend/.cache/faster-whisper

  if docker compose run --rm --no-deps --user 0 \
      -e PYTHONPATH=/app/src \
      -e HF_ENDPOINT="$(read_env_hf_endpoint)" \
      app python scripts/download_faster_whisper_model.py; then
    info "faster-whisper model ready under ./backend/.cache/faster-whisper/"
  else
    warn "faster-whisper model download failed — audio parsing without an explicit"
    warn "asr_model will fail until the model is in place. Retry manually:"
    warn "  docker compose run --rm --no-deps --user 0 \\"
    warn "    -e PYTHONPATH=/app/src -e HF_ENDPOINT=\"$(read_env_hf_endpoint)\" \\"
    warn "    app python scripts/download_faster_whisper_model.py [--model <tiny|base|small|medium|large-v2|large-v3>]"
    warn "Or set knowledge_base.parsing.local_whisper_model_dir to an existing model path."
  fi

  # 配置清单中的额外档位（knowledge_base.parsing.local_whisper_extra_models，
  # 属性路径与 yaml_config/config.py 的 ParsingConfig 字段耦合）：幂等逐档下载
  # （脚本对已存在档位校验后跳过）；清单为空则零动作。读取失败（YAML 配置错误/
  # 容器不可用）必须告警而非静默——旧写法 `2>/dev/null || true` 会把配置错误
  # 吞成「清单为空」，额外档位无声丢失。
  if EXTRA_TIERS="$(docker compose run --rm --no-deps --user 0 -e PYTHONPATH=/app/src \
    app python -c "
from novamind.setting.yaml_config import get_config
tiers = getattr(get_config().knowledge_base.parsing, 'local_whisper_extra_models', None) or []
print(' '.join(t for t in tiers if isinstance(t, str) and t))
" 2>/dev/null)"; then
    :  # 读取成功（清单可能为空）
  else
    warn "读取 local_whisper_extra_models 失败（YAML 配置错误或容器不可用）——跳过额外档位下载"
    EXTRA_TIERS=""
  fi
  for tier in $EXTRA_TIERS; do
    step "下载配置清单档位: $tier"
    if docker compose run --rm --no-deps --user 0 -e PYTHONPATH=/app/src \
        -e HF_ENDPOINT="$(read_env_hf_endpoint)" \
        app python scripts/download_faster_whisper_model.py --model "$tier"; then
      info "extra whisper tier ready: $tier"
    else
      warn "extra tier $tier download failed — skipped (does not affect startup)"
    fi
  done
}

cmd_deploy() {
  banner
  check_docker
  detect_local_gpu
  ensure_env
  ensure_configs
  step "Building and starting services"
  docker compose up -d --build
  prepare_deepdoc_models
  prepare_local_whisper_model
  if wait_for_health 180; then
    print_summary
  else
    print_summary unhealthy
  fi
}

cmd_update() {
  banner
  check_docker
  detect_local_gpu
  # update 不做首次初始化：.env 缺失时重新生成随机密钥会与既有数据卷的密码失配，
  # 因此缺失即报错退出；default.yaml 缺失则从模板幂等补齐（无密钥、无副作用）
  if [[ ! -f .env ]]; then
    error ".env not found — run 'bash deploy.sh' first."
    error "update intentionally does not regenerate secrets (would desync with existing data volumes)."
    exit 1
  fi
  ensure_configs
  step "Rebuilding app service"
  docker compose up -d --build app
  prepare_deepdoc_models
  prepare_local_whisper_model
  if wait_for_health 120; then
    print_summary
  else
    print_summary unhealthy
  fi
}

cmd_status() {
  check_docker
  docker compose ps
}

cmd_logs() {
  check_docker
  docker compose logs -f app
}

cmd_stop() {
  check_docker
  docker compose down
}

cmd_clean() {
  check_docker
  warn "This will remove all containers and volumes."
  read -r -p "Type YES to continue: " reply
  if [[ "$reply" != "YES" ]]; then
    info "Cancelled"
    exit 0
  fi
  docker compose down -v
}

cmd_help() {
  cat <<'EOF'
Usage:
  bash deploy.sh [command]

Commands:
  deploy   Build and start the full stack
  update   Rebuild and restart the app service
  status   Show compose service status
  logs     Follow app logs
  stop     Stop services
  clean    Stop services and remove volumes
  help     Show this help
EOF
}

COMMAND="${1:-deploy}"

case "$COMMAND" in
  deploy) cmd_deploy ;;
  update) cmd_update ;;
  status) cmd_status ;;
  logs) cmd_logs ;;
  stop) cmd_stop ;;
  clean) cmd_clean ;;
  help|--help|-h) cmd_help ;;
  *)
    error "Unknown command: $COMMAND"
    cmd_help
    exit 1
    ;;
esac

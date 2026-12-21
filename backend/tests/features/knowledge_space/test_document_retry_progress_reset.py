"""重跑节点进度清零回归（2026-12-18 UI 矛盾时间线事故）。

任务重新入队（孤儿恢复重入队 / 手动重试）时若不清空上一轮 step_progress，
新旧两轮的节点记录混在同一张时间线里：上一轮「切分完成 03:29」+ 本轮
「解析处理中 22:14」被渲染成「未解析就切分」的矛盾状态（文档 1286 实测）。
两个重入队入口都必须清空 step_progress，让每轮运行从干净节点日志开始。
"""
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
TASKS = BACKEND_ROOT / "src" / "features" / "knowledge_space" / "tasks" / "document_tasks.py"
SERVICE = BACKEND_ROOT / "src" / "features" / "knowledge_space" / "services" / "document_task_service.py"


def test_every_reenqueue_site_resets_step_progress():
    """门禁：document_tasks 里每个 PENDING 重入队点都必须伴随 step_progress 清零。

    新增重入队路径时若漏掉清零，本测试失败——防止「新旧两轮节点混线」回归。
    """
    src = TASKS.read_text(encoding="utf-8")
    pending_sites = src.count("task.status = TaskStatus.PENDING")
    resets = src.count("task.step_progress = None")
    assert resets >= pending_sites, (
        f"PENDING 重入队点 {pending_sites} 处，step_progress 清零仅 {resets} 处——"
        "新增重入队路径必须同步清空节点进度（防两轮混线）"
    )


def test_manual_retry_payload_resets_step_progress():
    """手动重试 payload 必须显式携带 step_progress=None（新条目干净起步）。"""
    src = SERVICE.read_text(encoding="utf-8")
    assert '"step_progress": None,' in src, (
        "手动重试 payload 未清空 step_progress：复用旧节点记录会混线"
    )

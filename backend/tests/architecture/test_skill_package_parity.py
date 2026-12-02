"""skill 双副本同步门禁（.claude/NOVAMIND-MCP.md 分发规则的机器化执行）。

规则：skill 内容以打包源 ``docs/skill-package/novamind-kb/`` 为源，
随仓库分发的安装副本 ``.claude/skills/novamind-kb/`` 必须与源逐字节一致
（config.json 含明文 key，不在比较面内）。改动 skill 后只改一处即触发本门禁，
防止两副本再度静默漂移（2026-12 整理时发现脚本退出码语义已漂移一轮）。
"""
from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SOURCE_DIR = REPO_ROOT / "docs" / "skill-package" / "novamind-kb"
INSTALLED_DIR = REPO_ROOT / ".claude" / "skills" / "novamind-kb"

# 两副本应逐字节一致的共享产物（INSTALL.md 是打包源独有的人类安装说明，不入列）
SHARED_FILES = ["SKILL.md", "config.example.json", "scripts/kb_search.py"]


def test_skill_package_copies_in_sync():
    assert SOURCE_DIR.is_dir(), "打包源目录缺失"
    for rel in SHARED_FILES:
        src = SOURCE_DIR / rel
        dst = INSTALLED_DIR / rel
        assert dst.is_file(), f"安装副本缺文件: .claude/skills/novamind-kb/{rel}"
        assert src.read_bytes() == dst.read_bytes(), (
            f"skill 双副本漂移: {rel}\n"
            "以 docs/skill-package/novamind-kb/ 为源修改后，"
            "同步复制到 .claude/skills/novamind-kb/"
        )

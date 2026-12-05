"""环境自检（doctor）与按角色一键安装 Agent 技能包（install-skills）."""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from pathlib import Path

from vehicle_mgmt.config import get_settings

ROLE_SKILLS: dict[str, list[str]] = {
    "user": ["vehicle-repair-submit"],
    "admin": ["vehicle-repair-audit", "vehicle-repair-management"],
    "all": ["vehicle-repair-submit", "vehicle-repair-audit", "vehicle-repair-management"],
}

AGENT_SKILL_DIRS: dict[str, Path] = {
    "antigravity": Path.home() / ".gemini" / "antigravity" / "skills",
    "claude": Path.home() / ".claude" / "skills",
    "codex": Path.home() / ".codex" / "skills",
    "workbuddy": Path.home() / ".workbuddy" / "skills",
}


def run_doctor() -> dict[str, object]:
    """检查 Python 版本、数据库完整性、模拟 OA 库、多模态探针图及技能包就绪状态."""
    s = get_settings()
    root = s.repo_root
    probe = root / "assets" / "vision_probe.png"
    mock_db = root / "data" / "mock_oa" / "mock_oa.db"

    repair_ok = False
    repair_counts: dict[str, int] = {}
    if s.repair_db.is_file():
        conn = sqlite3.connect(s.repair_db)
        repair_ok = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        repair_counts = {
            "vehicles": conn.execute("SELECT COUNT(*) FROM vehicles").fetchone()[0],
            "repair_records": conn.execute("SELECT COUNT(*) FROM repair_records").fetchone()[0],
            "plate_alias": conn.execute("SELECT COUNT(*) FROM plate_alias").fetchone()[0],
        }
        conn.close()

    mock_ok = False
    mock_pending = 0
    if mock_db.is_file():
        conn = sqlite3.connect(mock_db)
        mock_ok = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        mock_pending = conn.execute("SELECT COUNT(*) FROM oa_docs WHERE status='pending'").fetchone()[0]
        conn.close()

    skills_present = [
        name for name in ROLE_SKILLS["all"]
        if (root / "skills" / name / "SKILL.md").is_file()
    ]

    return {
        "ok": repair_ok and mock_ok and probe.is_file() and len(skills_present) == 3,
        "python": sys.version.split()[0],
        "repo_root": str(root),
        "oa_mode": s.oa_mode,
        "mock_oa_url": s.mock_oa_url,
        "repair_db": {"exists": s.repair_db.is_file(), "integrity_ok": repair_ok, **repair_counts},
        "mock_oa_db": {"exists": mock_db.is_file(), "integrity_ok": mock_ok, "pending_todos": mock_pending},
        "vision_probe": {
            "exists": probe.is_file(),
            "path": str(probe),
            "note": "执行报价单/扫描件审核前，Agent 须读取此探针图验证当前模型是否具备原生多模态读图能力",
        },
        "skills": {
            "available": skills_present,
            "roles": ROLE_SKILLS,
        },
    }


def install_skills(
    *,
    role: str = "all",
    target: str = "antigravity",
    dest_dir: Path | None = None,
) -> dict[str, object]:
    """按角色（user / admin / all）安装技能包到目标 Agent 技能目录."""
    if role not in ROLE_SKILLS:
        raise ValueError(f"不支持的角色: {role}（可选：user / admin / all）")
    s = get_settings()
    src_root = s.repo_root / "skills"
    target_dir = dest_dir if dest_dir else AGENT_SKILL_DIRS.get(target)
    if target_dir is None:
        raise ValueError(f"未知目标 Agent: {target}，请使用 --dest 指定自定义目录")

    target_dir.mkdir(parents=True, exist_ok=True)
    installed: list[dict[str, str]] = []
    for name in ROLE_SKILLS[role]:
        src = src_root / name
        if not src.is_dir():
            raise FileNotFoundError(f"技能源目录不存在: {src}")
        dst = target_dir / name
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
        installed.append({"skill": name, "path": str(dst)})
    return {"ok": True, "role": role, "target_dir": str(target_dir), "installed": installed}


def main_doctor(argv: list[str] | None = None) -> int:
    _ = argv
    report = run_doctor()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


def main_install(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="按角色（user / admin / all）一键安装 Agent 技能包")
    ap.add_argument("--role", choices=("user", "admin", "all"), default="all", help="安装角色权限集（默认 all）")
    ap.add_argument(
        "--target",
        choices=("antigravity", "claude", "codex", "workbuddy"),
        default="antigravity",
        help="目标 Agent 平台默认技能目录",
    )
    ap.add_argument("--dest", default="", help="自定义目标技能目录（优先于 --target）")
    args = ap.parse_args(argv)
    dest = Path(args.dest).expanduser() if args.dest else None
    res = install_skills(role=args.role, target=args.target, dest_dir=dest)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0

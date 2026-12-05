"""统一路径与运行时配置管理.

优先级：CLI 参数 > 环境变量 > 仓库根目录下 `.env` > 内置默认值。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def find_repo_root() -> Path:
    """定位仓库根目录（含 pyproject.toml 或 data/ 目录）."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").exists() or (parent / "data").is_dir():
            return parent
    return Path.cwd()


def load_dotenv(dotenv_path: Path | None = None) -> None:
    """轻量加载 .env 文件（不覆盖已设置的环境变量）."""
    path = dotenv_path or (find_repo_root() / ".env")
    if not path.is_file():
        return
    with path.open("r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


def _resolve_path(env_key: str, default: Path) -> Path:
    raw = os.environ.get(env_key, "").strip()
    if not raw:
        return default
    p = Path(os.path.expanduser(raw))
    if not p.is_absolute():
        p = find_repo_root() / p
    return p.resolve()


@dataclass(frozen=True)
class Settings:
    repo_root: Path
    repair_db: Path
    pending_dir: Path
    backup_dir: Path
    output_dir: Path
    oa_mode: str
    mock_oa_url: str
    oa_api_url: str
    oa_api_token: str
    repair_port: int


def get_settings() -> Settings:
    load_dotenv()
    root = find_repo_root()

    oa_mode = os.environ.get("VM_OA_MODE", "mock").strip().lower()
    mock_oa_url = os.environ.get("VM_MOCK_OA_URL", "http://127.0.0.1:8592").rstrip("/")
    oa_api_url = os.environ.get("VM_OA_API_URL", "http://oa.example.com/api").rstrip("/")
    oa_api_token = os.environ.get("VM_OA_API_TOKEN", "").strip()

    return Settings(
        repo_root=root,
        repair_db=_resolve_path("VM_REPAIR_DB", root / "data" / "repair" / "vehicles.db"),
        pending_dir=_resolve_path("VM_PENDING_DIR", root / "runtime" / "pending-audit"),
        backup_dir=_resolve_path("VM_BACKUP_DIR", root / "runtime" / "backups"),
        output_dir=_resolve_path("VM_OUTPUT_DIR", root / "output"),
        oa_mode=oa_mode,
        mock_oa_url=mock_oa_url,
        oa_api_url=oa_api_url,
        oa_api_token=oa_api_token,
        repair_port=int(os.environ.get("VM_REPAIR_PORT", "8591")),
    )

"""车辆维修维保本地只读查询服务（基于标准库 http.server，按 DB mtime 自动刷新缓存）.

启动：
  python -m vehicle_mgmt web repair [--port 8591] [--db path/to/vehicles.db]
接口：
  GET /           查询界面
  GET /api/data   全量数据 JSON（vehicles / records / alias）
  GET /api/health 健康检查
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from vehicle_mgmt.common.url import normalize_oa_doc_url
from vehicle_mgmt.config import get_settings

STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


class DataCache:
    """线程安全的按文件 mtime/size 自动失效缓存."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self._stamp: tuple[int, int] | None = None
        self._payload: bytes | None = None
        self._counts: dict[str, int] = {}

    def _load(self) -> tuple[bytes, dict[str, int]]:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            vehicles = [dict(r) for r in conn.execute("SELECT * FROM vehicles ORDER BY plate")]
            records = []
            for r in conn.execute("SELECT * FROM repair_records ORDER BY draft_time"):
                item = dict(r)
                item["doc_url"] = normalize_oa_doc_url(item.get("doc_url"))
                records.append(item)
            alias = [dict(r) for r in conn.execute("SELECT * FROM plate_alias")]
        finally:
            conn.close()
        data = {"vehicles": vehicles, "records": records, "alias": alias}
        counts = {"vehicles": len(vehicles), "records": len(records), "alias": len(alias)}
        return json.dumps(data, ensure_ascii=False).encode("utf-8"), counts

    def get_bytes(self) -> bytes:
        stat = self.db_path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        with self._lock:
            if self._payload is None or self._stamp != stamp:
                self._payload, self._counts = self._load()
                self._stamp = stamp
            return self._payload

    def get_health(self) -> dict[str, object]:
        self.get_bytes()
        return {"ok": True, "db_name": self.db_path.name, **self._counts}


def create_server(db_path: Path, host: str = "127.0.0.1", port: int = 8591) -> ThreadingHTTPServer:
    if not db_path.is_file():
        raise FileNotFoundError(f"维修数据库不存在: {db_path}")
    cache = DataCache(db_path)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, body: bytes | dict, ctype: str = "application/json; charset=utf-8") -> None:
            if isinstance(body, dict):
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            else:
                raw = body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path == "/api/data":
                self._send(200, cache.get_bytes())
            elif path == "/api/health":
                self._send(200, cache.get_health())
            elif path in ("/", "/index.html"):
                self._send(200, STATIC_INDEX.read_bytes(), "text/html; charset=utf-8")
            else:
                self._send(404, {"error": "not found"})

    return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    ap = argparse.ArgumentParser(description="车辆维修维保本地只读查询服务")
    ap.add_argument("--db", default=str(settings.repair_db), help="维修库 vehicles.db 路径")
    ap.add_argument("--host", default="127.0.0.1", help="监听地址")
    ap.add_argument("--port", type=int, default=settings.repair_port, help="监听端口")
    args = ap.parse_args(argv)

    db_path = Path(args.db)
    server = create_server(db_path, host=args.host, port=args.port)
    print(f"车辆维修维保数据查询服务已启动: http://{args.host}:{args.port}")
    print(f"数据库: {db_path}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止。")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

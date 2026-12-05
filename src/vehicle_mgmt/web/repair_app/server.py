"""车辆维修维保本地管理与智能风控工作台服务（零依赖标准库 HTTP，按 DB mtime 自动热刷新）.

启动：
  python -m vehicle_mgmt web repair [--port 8591] [--db path/to/vehicles.db]
接口：
  GET  /                      统一 HTML 工作台界面
  GET  /api/data              全量台账、维修记录、别名与 8 维确定性风控扫描结果 JSON
  GET  /api/health            健康检查
  GET  /api/profile?plate=XX  即时生成并返回独立单车维修档案 HTML
  POST /api/check-risk        在线试算单笔维修单的 8 维确定性风控评分与追问话术
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from vehicle_mgmt.common.url import normalize_oa_doc_url
from vehicle_mgmt.config import get_settings
from vehicle_mgmt.repair.contract import add_contract, get_contract_bundle, verify_quote_against_contract
from vehicle_mgmt.repair.profile import build_profile
from vehicle_mgmt.repair.risk_engine import evaluate_pending_candidate, scan_database_risks

STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


def build_workbench_payload(db_path: Path, *, oa_url: str = "http://127.0.0.1:8592") -> tuple[dict[str, object], dict[str, int]]:
    """构造工作台全量 JSON 数据（供 HTTP API 与离线单文件 HTML 导出共用）."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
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

    risk = scan_database_risks(db_path, min_level="low")
    contracts_bundle = get_contract_bundle(db_path)
    data: dict[str, object] = {
        "vehicles": vehicles,
        "records": records,
        "alias": alias,
        "risk": risk,
        "contracts_bundle": contracts_bundle,
        "oa_url": oa_url,
    }
    counts = {
        "vehicles": len(vehicles),
        "records": len(records),
        "alias": len(alias),
        "high_risk_records": int(risk["summary"]["high_risk_records"]),  # type: ignore[index]
        "medium_risk_records": int(risk["summary"]["medium_risk_records"]),  # type: ignore[index]
    }
    return data, counts


def export_offline_workbench(db_path: Path, out_html: Path, *, oa_url: str = "http://127.0.0.1:8592") -> Path:
    """导出零后端、双击即开（或 GitHub Pages 直接访问）的离线单文件 HTML 工作台."""
    payload, _ = build_workbench_payload(db_path, oa_url=oa_url)
    html_tpl = STATIC_INDEX.read_text(encoding="utf-8")
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</script>", "<\\/script>")
    inject = f"<script>window.__EMBEDDED_DATA__ = {safe_json};</script>\n</head>"
    if "</head>" not in html_tpl:
        raise RuntimeError("index.html 模板缺少 </head>")
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(html_tpl.replace("</head>", inject, 1), encoding="utf-8")
    return out_html


class DataCache:
    """线程安全的按文件 mtime/size 自动失效缓存."""

    def __init__(self, db_path: Path, oa_url: str = "http://127.0.0.1:8592") -> None:
        self.db_path = db_path
        self.oa_url = oa_url
        self._lock = threading.Lock()
        self._stamp: tuple[int, int] | None = None
        self._payload: bytes | None = None
        self._counts: dict[str, int] = {}

    def _load(self) -> tuple[bytes, dict[str, int]]:
        data, counts = build_workbench_payload(self.db_path, oa_url=self.oa_url)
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


def create_server(
    db_path: Path,
    host: str = "127.0.0.1",
    port: int = 8591,
    oa_url: str = "http://127.0.0.1:8592",
) -> ThreadingHTTPServer:
    if not db_path.is_file():
        raise FileNotFoundError(f"维修数据库不存在: {db_path}")
    cache = DataCache(db_path, oa_url=oa_url)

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
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            if path == "/api/data":
                self._send(200, cache.get_bytes())
            elif path == "/api/health":
                self._send(200, cache.get_health())
            elif path == "/api/profile":
                plate = (qs.get("plate") or [""])[0].strip()
                if not plate:
                    self._send(400, {"error": "missing plate parameter"})
                    return
                try:
                    with tempfile.TemporaryDirectory() as td:
                        out = build_profile(db_path, plate, Path(td) / "profile.html")
                        self._send(200, out.read_bytes(), "text/html; charset=utf-8")
                except (LookupError, ValueError) as exc:
                    self._send(404, {"error": str(exc)})
            elif path in ("/", "/index.html"):
                self._send(200, STATIC_INDEX.read_bytes(), "text/html; charset=utf-8")
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length", "0"))
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            except Exception as exc:
                self._send(400, {"error": f"invalid json: {exc}"})
                return

            if parsed.path == "/api/check-risk":
                try:
                    res = evaluate_pending_candidate(
                        db_path,
                        plate=str(body.get("plate", "")),
                        repair_type=str(body.get("repair_type", "故障维修")),
                        cost=float(body.get("cost", 0) or 0),
                        items_text=str(body.get("items", "")),
                        vendor=str(body.get("vendor", "")),
                        draft_time=str(body.get("draft_time", "")),
                        approval_no=str(body.get("approval_no", "SIM-TEST")),
                    )
                    self._send(200, res)
                except Exception as exc:
                    self._send(400, {"error": str(exc)})
                return

            if parsed.path == "/api/check-contract-quote":
                try:
                    res = verify_quote_against_contract(
                        db_path,
                        vendor_name=str(body.get("vendor_name", "")),
                        vehicle_type=str(body.get("vehicle_type", "汽车")),
                        labor_item=str(body.get("labor_item", "")),
                        labor_hours=float(body["labor_hours"]) if body.get("labor_hours") not in (None, "") else None,
                        labor_unit_price=float(body["labor_unit_price"]) if body.get("labor_unit_price") not in (None, "") else None,
                        part_name=str(body.get("part_name", "")),
                        part_price=float(body["part_price"]) if body.get("part_price") not in (None, "") else None,
                        part_qty=int(body.get("part_qty") or 1),
                        mgmt_rate=float(body["mgmt_rate"]) if body.get("mgmt_rate") not in (None, "") else None,
                        outsource_fee=float(body.get("outsource_fee") or 0.0),
                        total_quote=float(body["total_quote"]) if body.get("total_quote") not in (None, "") else None,
                    )
                    self._send(200, res)
                except Exception as exc:
                    self._send(400, {"error": str(exc)})
                return

            if parsed.path == "/api/contracts":
                try:
                    res = add_contract(
                        db_path,
                        contract_no=str(body["contract_no"]),
                        vendor_name=str(body["vendor_name"]),
                        vehicle_types=str(body["vehicle_types"]),
                        pricing_mode=str(body["pricing_mode"]),
                        start_date=str(body["start_date"]),
                        end_date=str(body["end_date"]),
                        labor_unit_price=float(body["labor_unit_price"]),
                        labor_discount_rate=float(body.get("labor_discount_rate", 1.0)),
                        material_mgmt_rate=float(body.get("material_mgmt_rate", 0.06)),
                        material_discount_rate=float(body.get("material_discount_rate", 0.95)),
                        service_zone=str(body.get("service_zone", "全区")),
                        notes=str(body.get("notes", "")),
                        backup_dir=get_settings().backup_dir,
                    )
                    self._send(201, res)
                except Exception as exc:
                    self._send(400, {"error": str(exc)})
                return

            self._send(404, {"error": "not found"})

    return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    ap = argparse.ArgumentParser(description="车辆维修维保本地管理与智能风控工作台服务")
    ap.add_argument("--db", default=str(settings.repair_db), help="维修库 vehicles.db 路径")
    ap.add_argument("--host", default="127.0.0.1", help="监听地址")
    ap.add_argument("--port", type=int, default=settings.repair_port, help="监听端口")
    ap.add_argument("--oa-url", default=settings.mock_oa_url, help="模拟 OA 链接")
    args = ap.parse_args(argv)

    db_path = Path(args.db)
    server = create_server(db_path, host=args.host, port=args.port, oa_url=args.oa_url)
    print(f"车辆维修维保管理与风控工作台已启动: http://{args.host}:{args.port}")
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

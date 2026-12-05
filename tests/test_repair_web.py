"""车辆维修查询原生 HTTP 服务测试（含 Referer 防护、查看态链接规范化与 mtime 自动刷新）."""

import json
import shutil
import threading
import time
import urllib.request

from vehicle_mgmt.common.db import connect
from vehicle_mgmt.config import find_repo_root
from vehicle_mgmt.web.repair_app.server import create_server

REPO = find_repo_root()
DEMO_REPAIR_DB = REPO / "data" / "repair" / "vehicles.db"


def test_repair_http_server_and_auto_reload(tmp_path):
    db_copy = tmp_path / "repair_web.db"
    shutil.copy2(DEMO_REPAIR_DB, db_copy)

    server = create_server(db_copy, host="127.0.0.1", port=0)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        html = urllib.request.urlopen(f"{base}/").read().decode("utf-8")
        assert 'content="no-referrer"' in html

        health = json.loads(urllib.request.urlopen(f"{base}/api/health").read().decode("utf-8"))
        assert health["ok"] is True
        assert health["vehicles"] == 80
        orig_records = health["records"]

        data = json.loads(urllib.request.urlopen(f"{base}/api/data").read().decode("utf-8"))
        assert "db_path" not in data

        time.sleep(0.05)
        conn = connect(db_copy)
        conn.execute(
            "INSERT INTO repair_records(approval_no, plate_raw, match_method, cost, draft_time) VALUES(?,?,?,?,?)",
            ("CLWXWB2026999999", "粤X8820A", "exact", 100.0, "2026-12-05 10:00:00"),
        )
        conn.commit()
        conn.close()

        health2 = json.loads(urllib.request.urlopen(f"{base}/api/health").read().decode("utf-8"))
        assert health2["records"] == orig_records + 1
    finally:
        server.shutdown()
        server.server_close()

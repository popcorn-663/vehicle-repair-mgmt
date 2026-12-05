"""8 维确定性异常/套现风控引擎与升级版工作台接口测试."""

import json
import shutil
import threading
import urllib.request

from vehicle_mgmt.config import find_repo_root
from vehicle_mgmt.repair.risk_engine import evaluate_pending_candidate, scan_database_risks
from vehicle_mgmt.web.repair_app.server import create_server, export_offline_workbench

REPO = find_repo_root()
DEMO_REPAIR_DB = REPO / "data" / "repair" / "vehicles.db"


def test_full_risk_scan_catches_seeded_fraud_and_exemption():
    res = scan_database_risks(DEMO_REPAIR_DB, min_level="low")
    summary = res["summary"]
    assert summary["high_risk_records"] >= 4
    assert summary["medium_risk_records"] >= 1
    assert len(res["rules_catalog"]) == 9  # R01~R08 + E01

    by_no = {r["approval_no"]: r for r in res["records"]}
    # R01: 电动车跨车型报汽车机油和四轮定位
    r_mismatch = by_no["CLWXWB2026000603"]
    assert r_mismatch["risk_level"] == "high"
    assert "R01" in r_mismatch["hit_rule_ids"]
    assert len(r_mismatch["audit_questions"]) >= 1

    # R04 + R05: 临界拆单（卡在¥2000线下）+ 笼统黑箱项目（配件一批/底盘杂项维修一批）
    r_split = by_no["CLWXWB2026000602"]
    assert r_split["risk_level"] == "high"
    assert "R04" in r_split["hit_rule_ids"]
    assert "R05" in r_split["hit_rule_ids"]

    # R02 + R03: 粤X8820A 保养科目夹带缸盖大修 + 40天重复换电瓶
    r_repeat = by_no["CLWXWB2026000720"]
    assert r_repeat["risk_level"] == "high"
    assert "R02" in r_repeat["hit_rule_ids"]
    assert "R03" in r_repeat["hit_rule_ids"]

    # R06: 粤X8820A 4.29x 预实背离
    r_dev = by_no["CLWXWB2026000112"]
    assert "R06" in r_dev["hit_rule_ids"]

    # E01: 抢修重载车 粤X0098Q 高额大修自动触发工况豁免降权
    r_heavy = by_no["CLWXWB2026000210"]
    assert "E01" in r_heavy["hit_rule_ids"]


def test_realtime_candidate_risk_evaluator():
    # 正常保养应为低风险
    ok = evaluate_pending_candidate(
        DEMO_REPAIR_DB,
        plate="粤X6612B",
        repair_type="日常保养",
        cost=820.0,
        items_text="维修项目：全合成机油及三滤保养 预估金额（元）：820 备注：",
        vendor="星城恒通汽车服务有限公司",
        draft_time="2026-12-05",
    )
    assert ok["risk_level"] == "low"

    # 电动车报发动机机油应立即红灯拦截
    bad = evaluate_pending_candidate(
        DEMO_REPAIR_DB,
        plate="EV3968",
        repair_type="日常保养",
        cost=1280.0,
        items_text="更换发动机全合成机油及四轮定位",
        vendor="星城瑞丰汽修中心",
        draft_time="2026-12-05",
    )
    assert bad["risk_level"] == "high"
    assert "R01" in bad["hit_rule_ids"]


def test_workbench_risk_api_profile_endpoint_and_offline_export(tmp_path):
    db_copy = tmp_path / "repair.db"
    shutil.copy2(DEMO_REPAIR_DB, db_copy)

    # 离线单文件 HTML 导出
    offline = export_offline_workbench(db_copy, tmp_path / "workbench_demo.html")
    html_text = offline.read_text(encoding="utf-8")
    assert "window.__EMBEDDED_DATA__" in html_text
    assert "异常与套现风控中心" in html_text
    assert "单车档案快速查询" in html_text

    # 联机 API: /api/data (含 risk) + /api/profile + POST /api/check-risk
    srv = create_server(db_copy, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        data = json.loads(urllib.request.urlopen(f"{base}/api/data").read().decode("utf-8"))
        assert "risk" in data and data["risk"]["summary"]["high_risk_records"] >= 4

        prof = urllib.request.urlopen(f"{base}/api/profile?plate=%E7%B2%A4X8820A").read().decode("utf-8")
        assert "粤X8820A" in prof and "4.29×" in prof

        req = urllib.request.Request(
            f"{base}/api/check-risk",
            data=json.dumps({
                "plate": "EV3968",
                "repair_type": "日常保养",
                "cost": 1280,
                "items": "更换全合成机油及四轮定位",
                "vendor": "星城瑞丰汽修中心",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        sim = json.loads(urllib.request.urlopen(req).read().decode("utf-8"))
        assert sim["risk_level"] == "high" and "R01" in sim["hit_rule_ids"]
    finally:
        srv.shutdown()
        srv.server_close()

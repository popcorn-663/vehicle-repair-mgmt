"""10 维确定性异常/套现/合同违约风控引擎、合同核价与升级版工作台接口测试."""

import json
import shutil
import threading
import urllib.request

from vehicle_mgmt.config import find_repo_root
from vehicle_mgmt.repair.contract import add_contract, list_contracts, verify_quote_against_contract
from vehicle_mgmt.repair.risk_engine import evaluate_pending_candidate, scan_database_risks
from vehicle_mgmt.web.repair_app.server import create_server, export_offline_workbench

REPO = find_repo_root()
DEMO_REPAIR_DB = REPO / "data" / "repair" / "vehicles.db"


def test_full_risk_scan_catches_10_rules_and_exemption():
    res = scan_database_risks(DEMO_REPAIR_DB, min_level="low")
    summary = res["summary"]
    assert summary["high_risk_records"] >= 5
    assert summary["medium_risk_records"] >= 1
    assert len(res["rules_catalog"]) == 11  # R01~R10 + E01

    by_no = {r["approval_no"]: r for r in res["records"]}
    # R01: 电动车跨车型报汽车机油和四轮定位
    assert by_no["CLWXWB2026000603"]["risk_level"] == "high"
    assert "R01" in by_no["CLWXWB2026000603"]["hit_rule_ids"]

    # R04 + R05: 临界拆单 + 笼统黑箱项目
    assert "R04" in by_no["CLWXWB2026000602"]["hit_rule_ids"]
    assert "R05" in by_no["CLWXWB2026000602"]["hit_rule_ids"]

    # R02 + R03: 保养夹带缸盖大修 + 40天重复换电瓶
    assert "R02" in by_no["CLWXWB2026000720"]["hit_rule_ids"]
    assert "R03" in by_no["CLWXWB2026000720"]["hit_rule_ids"]

    # R06: 4.29x 预实背离
    assert "R06" in by_no["CLWXWB2026000112"]["hit_rule_ids"]

    # R09 + R10: 非定点厂 + 违规另收外协加工费 + 刹车片超网购市场基准上限
    r_contract_bad = by_no["CLWXWB2026000605"]
    assert r_contract_bad["risk_level"] == "high"
    assert "R09" in r_contract_bad["hit_rule_ids"]
    assert "R10" in r_contract_bad["hit_rule_ids"]

    # E01: 抢修重载车工况豁免
    assert "E01" in by_no["CLWXWB2026000210"]["hit_rule_ids"]


def test_contract_quote_verification_both_pricing_modes(tmp_path):
    # 1. 汽车（网购市场基准×折扣+管理费模式）：违约多收工时+外协费+配件虚高
    car_bad = verify_quote_against_contract(
        DEMO_REPAIR_DB,
        vendor_name="星城恒通汽车服务有限公司",
        vehicle_type="汽车",
        labor_item="更换前轮刹车片",
        labor_hours=3.5,
        labor_unit_price=35.0,
        part_name="前轮刹车片",
        part_price=880.0,
        mgmt_rate=0.12,
        outsource_fee=180.0,
    )
    assert car_bad["verdict"] == "fail"
    assert car_bad["suggested_deduction"] > 700.0
    fail_ids = {f["rule_id"] for f in car_bad["findings"] if f["status"] == "fail"}
    assert {"R09", "R10"}.issubset(fail_ids)

    # 2. 摩托车（固定配件价目表模式）：超合同锁定配件价拦截
    moto_bad = verify_quote_against_contract(
        DEMO_REPAIR_DB,
        vendor_name="星城安捷摩配维修中心",
        vehicle_type="摩托车",
        labor_item="摩托车离合器总成更换",
        labor_hours=1.5,
        labor_unit_price=18.0,
        part_name="原厂离合器总成",
        part_price=680.0,
        mgmt_rate=0.0,
    )
    assert moto_bad["verdict"] == "fail"
    assert moto_bad["suggested_deduction"] == 220.0

    # 3. 汽车完全合规报价应通过
    car_ok = verify_quote_against_contract(
        DEMO_REPAIR_DB,
        vendor_name="星城恒通汽车服务有限公司",
        vehicle_type="汽车",
        labor_item="更换前轮刹车片",
        labor_hours=1.2,
        labor_unit_price=20.5,
        part_name="前轮刹车片",
        part_price=430.0,
        mgmt_rate=0.06,
        outsource_fee=0.0,
    )
    assert car_ok["verdict"] == "pass"
    assert car_ok["suggested_deduction"] == 0.0

    # 4. 录入新合同写库与自动备份
    db_copy = tmp_path / "repair_c.db"
    shutil.copy2(DEMO_REPAIR_DB, db_copy)
    added = add_contract(
        db_copy,
        contract_no="HT-2026-TEST-99",
        vendor_name="星城测试定点汽修厂",
        vehicle_types="汽车",
        pricing_mode="market_benchmark",
        start_date="2026-03-01",
        end_date="2027-02-28",
        labor_unit_price=23.0,
        labor_discount_rate=0.95,
        material_mgmt_rate=0.07,
        material_discount_rate=0.95,
        backup_dir=tmp_path / "backups",
    )
    assert added["ok"] is True
    assert any(c["contract_no"] == "HT-2026-TEST-99" for c in list_contracts(db_copy))


def test_realtime_candidate_risk_evaluator():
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


def test_workbench_risk_contract_apis_and_offline_export(tmp_path):
    db_copy = tmp_path / "repair.db"
    shutil.copy2(DEMO_REPAIR_DB, db_copy)

    offline = export_offline_workbench(db_copy, tmp_path / "workbench_demo.html")
    html_text = offline.read_text(encoding="utf-8")
    assert "window.__EMBEDDED_DATA__" in html_text
    assert "定点企业与合同核价" in html_text
    assert "单车档案快速查询" in html_text

    srv = create_server(db_copy, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        data = json.loads(urllib.request.urlopen(f"{base}/api/data").read().decode("utf-8"))
        assert "risk" in data and data["risk"]["summary"]["high_risk_records"] >= 5
        assert "contracts_bundle" in data and len(data["contracts_bundle"]["contracts"]) == 5

        prof = urllib.request.urlopen(f"{base}/api/profile?plate=%E7%B2%A4X8820A").read().decode("utf-8")
        assert "粤X8820A" in prof and "4.29×" in prof

        req = urllib.request.Request(
            f"{base}/api/check-contract-quote",
            data=json.dumps({
                "vendor_name": "星城恒通汽车服务有限公司",
                "vehicle_type": "汽车",
                "labor_item": "更换前轮刹车片",
                "labor_hours": 3.5,
                "labor_unit_price": 35,
                "part_name": "前轮刹车片",
                "part_price": 880,
                "mgmt_rate": 0.12,
                "outsource_fee": 180,
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        chk = json.loads(urllib.request.urlopen(req).read().decode("utf-8"))
        assert chk["verdict"] == "fail" and chk["suggested_deduction"] > 700.0
    finally:
        srv.shutdown()
        srv.server_close()

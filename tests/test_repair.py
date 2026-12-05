"""车辆维修域测试：Schema、仿真数据导入、单车档案三车型/多项目预估、健康审计与规范化."""

import shutil
from datetime import date
from pathlib import Path

from vehicle_mgmt.common.db import connect
from vehicle_mgmt.config import find_repo_root
from vehicle_mgmt.repair.audit_db import audit_repair_db, fix_hygiene
from vehicle_mgmt.repair.import_excel import analyze_excel, commit_excel
from vehicle_mgmt.repair.profile import build_profile, calc_vehicle_age, estimate_total
from vehicle_mgmt.repair.schema import ensure_repair_schema

REPO = find_repo_root()
DEMO_REPAIR_DB = REPO / "data" / "repair" / "vehicles.db"
SAMPLE_INBOX_XLSX = next((REPO / "data" / "repair" / "inbox").glob("*.xlsx"))


def test_fresh_schema_includes_usage_note(tmp_path):
    db = tmp_path / "fresh.db"
    conn = connect(db)
    ensure_repair_schema(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(vehicles)")}
    assert "usage_note" in cols
    conn.close()


def test_estimate_total_sums_multi_items_and_age_calculation():
    multi = (
        "维修项目：其他：气缸垫 预估金额（元）：285 备注：; "
        "维修项目：其他：水箱 预估金额（元）：1359.6 备注：; "
        "维修项目：其他：机油 预估金额（元）：535.6 备注："
    )
    assert estimate_total(multi) == 2180.2
    assert estimate_total("") is None
    assert calc_vehicle_age("2020-06-15", ref_date=date(2026, 6, 15)) == 6.0
    assert calc_vehicle_age("2017-11", ref_date=date(2026, 12, 5)) == 9.1


def test_profile_generation_for_car_moto_and_ev(tmp_path):
    # 汽车（含预埋 4.29x 背离与 8 天连修）
    car_html = build_profile(DEMO_REPAIR_DB, "粤X8820A", tmp_path / "car.html")
    car_txt = car_html.read_text(encoding="utf-8")
    assert 'content="no-referrer"' in car_txt
    assert "全库在用汽车" in car_txt
    assert "4.29×" in car_txt

    # 摩托车（按摩托车基准对比）
    moto_html = build_profile(DEMO_REPAIR_DB, "粤XM3021", tmp_path / "moto.html")
    moto_txt = moto_html.read_text(encoding="utf-8")
    assert "全库在用摩托车" in moto_txt
    assert "占全库摩托车车均" in moto_txt

    # 电动车（绝不补前缀，按电动车基准对比）
    ev_html = build_profile(DEMO_REPAIR_DB, "EV3968", tmp_path / "ev.html")
    ev_txt = ev_html.read_text(encoding="utf-8")
    assert "全库在用电动车" in ev_txt


def test_analyze_and_idempotent_commit_on_copy(tmp_path):
    db_copy = tmp_path / "repair_copy.db"
    shutil.copy2(DEMO_REPAIR_DB, db_copy)

    info = analyze_excel(SAMPLE_INBOX_XLSX, db_copy)
    assert info["rows"] == 3
    assert info["missing_key_fields"] == []

    # 第一次落库：2 条已存在判重跳过 + 1 条新增入库
    r1 = commit_excel(
        SAMPLE_INBOX_XLSX,
        info["mapping"],
        db_copy,
        batch_note="pytest_batch1",
        backup_dir=tmp_path / "backups",
    )
    assert r1["imported"] == 1 and r1["dup"] == 2
    assert r1["backup"] and Path(r1["backup"]).is_file()

    # 第二次幂等重跑：全部判重跳过
    r2 = commit_excel(
        SAMPLE_INBOX_XLSX,
        info["mapping"],
        db_copy,
        batch_note="pytest_batch2",
        backup_dir=tmp_path / "backups",
    )
    assert r2["imported"] == 0 and r2["dup"] == 3


def test_audit_and_hygiene_fix_on_copy(tmp_path):
    db_copy = tmp_path / "repair_hygiene.db"
    shutil.copy2(DEMO_REPAIR_DB, db_copy)

    # 注入一条脏格式记录测试无损规范化
    conn = connect(db_copy)
    conn.execute(
        """INSERT INTO repair_records(approval_no, plate_raw, match_method, sender, doc_url, imported_at, draft_time, cost)
           VALUES('CLWXWB2026999888','粤X8820A','exact','测试员/org',
                  'http://oa.example.com/doc/CLWXWB2026999888?mode=edit',
                  '2026-12-05T10:00:00.123','2026-12-05 09:00:00',100.0)"""
    )
    conn.commit()
    conn.close()

    before = audit_repair_db(db_copy)
    assert before["integrity_check"] == ["ok"]
    assert before["quality_findings"]["edit_mode_doc_urls"] == 1
    assert before["quality_findings"]["sender_with_domain_suffix"] == 1
    assert before["quality_findings"]["iso_t_imported_at"] == 1

    applied = fix_hygiene(db_copy, apply=True, backup_dir=tmp_path / "backups")
    assert applied["applied"] is True and applied["affected_rows"] == 1

    after = audit_repair_db(db_copy)
    assert after["quality_findings"]["edit_mode_doc_urls"] == 0
    assert after["quality_findings"]["sender_with_domain_suffix"] == 0
    assert after["quality_findings"]["iso_t_imported_at"] == 0

"""端到端双角色仿真测试：doctor + 按角色装技能 + user 拍照发起 -> 模拟 OA -> admin 审核入库 -> 工作台热刷新."""

import json
import shutil
import threading
import time
import urllib.request
from dataclasses import replace

from vehicle_mgmt.config import find_repo_root, get_settings
from vehicle_mgmt.oa_audit.client import (
    check_plate,
    decide_mock_todo,
    fetch_todo,
    import_pending_record,
    scan_todos,
)
from vehicle_mgmt.oa_audit.submit import preview_submission, submit_to_mock_oa
from vehicle_mgmt.ops import install_skills, run_doctor
from vehicle_mgmt.web.mock_oa.server import create_mock_oa_server
from vehicle_mgmt.web.repair_app.server import create_server

REPO = find_repo_root()


def test_doctor_and_role_based_skill_install(tmp_path):
    doc = run_doctor()
    assert doc["ok"] is True
    assert doc["repair_db"]["vehicles"] == 80
    assert doc["mock_oa_db"]["pending_todos"] >= 5

    # user 角色仅安装发起审批技能（最小权限）
    u_dir = tmp_path / "skills_user"
    ru = install_skills(role="user", dest_dir=u_dir)
    assert [x["skill"] for x in ru["installed"]] == ["vehicle-repair-submit"]
    assert (u_dir / "vehicle-repair-submit" / "SKILL.md").is_file()
    assert not (u_dir / "vehicle-repair-audit").exists()

    # admin 角色仅安装审核与管理技能
    a_dir = tmp_path / "skills_admin"
    ra = install_skills(role="admin", dest_dir=a_dir)
    assert [x["skill"] for x in ra["installed"]] == ["vehicle-repair-audit", "vehicle-repair-management"]


def test_full_dual_role_end_to_end_loop(tmp_path):
    # 准备隔离的仿真维修库、模拟 OA 库与附件目录
    repair_db = tmp_path / "repair.db"
    mock_db = tmp_path / "mock_oa.db"
    att_dir = tmp_path / "attachments"
    scratch = tmp_path / "pending"
    shutil.copy2(REPO / "data" / "repair" / "vehicles.db", repair_db)
    shutil.copy2(REPO / "data" / "mock_oa" / "mock_oa.db", mock_db)
    shutil.copytree(REPO / "data" / "mock_oa" / "attachments", att_dir)

    oa_srv = create_mock_oa_server(mock_db, att_dir, host="127.0.0.1", port=0)
    wb_srv = create_server(repair_db, host="127.0.0.1", port=0)
    oa_port = oa_srv.server_address[1]
    wb_port = wb_srv.server_address[1]
    oa_base = f"http://127.0.0.1:{oa_port}"
    wb_base = f"http://127.0.0.1:{wb_port}"

    t1 = threading.Thread(target=oa_srv.serve_forever, daemon=True)
    t2 = threading.Thread(target=wb_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()

    try:
        wb_before = json.loads(urllib.request.urlopen(f"{wb_base}/api/health").read().decode("utf-8"))

        # ---------- 阶段 1：user 角色识别报价单并复核发起审批 ----------
        items = [
            {"proj": "后轮轮胎更换（225/55R17）", "amt": 920},
            {"proj": "动平衡及胎压传感器校准", "amt": 140},
            {"proj": "空调滤芯更换与管路检查", "amt": 200},
        ]
        prev = preview_submission(
            plate="粤X6612B",
            cost=1260.0,
            items=items,
            db_path=repair_db,
            vendor="星城恒通汽车服务有限公司",
            repair_type="故障维修",
        )
        assert prev["ready_for_user_confirm"] is True
        assert prev["checks"]["cost_match"] is True
        assert prev["checks"]["in_ledger"] is True

        # user 确认后 Hook 发起模拟 OA 审批并自动上传报价单图片
        user_quote = att_dir / "USER_DEMO_粤X6612B_baojia.png"
        created = submit_to_mock_oa(
            oa_base=oa_base,
            plate=prev["draft"]["plate"],
            cost=prev["draft"]["cost"],
            items=prev["draft"]["items"],
            sender=prev["draft"]["sender"],
            dept=prev["draft"]["create_dept"],
            repair_type="故障维修",
            vendor="星城恒通汽车服务有限公司",
            attachment=user_quote,
        )
        assert created["ok"] is True
        new_no = created["approval_no"]
        assert len(created["attachments"]) == 1

        # ---------- 阶段 2：admin 角色扫描 -> 拉取 -> 核对 -> 办结 -> 幂等入库 ----------
        test_settings = replace(get_settings(), oa_mode="mock", mock_oa_url=oa_base)
        todos = scan_todos(test_settings)
        assert any(t["approval_no"] == new_no for t in todos)

        fields, out_json = fetch_todo(new_no, test_settings, scratch_dir=scratch)
        assert out_json.is_file()
        assert fields["车牌"] == "粤X6612B"
        assert len(fields["attachments"]) == 1

        chk = check_plate(str(fields["车牌"]), repair_db)
        assert chk["in_ledger"] is True

        # admin 批准办结并入库
        dec = decide_mock_todo(new_no, "approve", "已审核。车牌在册，报价单明细一致，呈领导审批。", test_settings)
        assert dec["ok"] is True and dec["status"] == "approved"

        time.sleep(0.05)
        imp = import_pending_record(new_no, repair_db, scratch)
        assert imp["ok"] is True and imp["skipped"] is False and imp["cost"] == 1260.0

        # 验证模拟 OA 单据页可访问，且 HTML 工作台按 mtime 自动热刷新出新记录
        doc_html = urllib.request.urlopen(f"{oa_base}/doc/{new_no}").read().decode("utf-8")
        assert new_no in doc_html and "已办结" in doc_html

        wb_after = json.loads(urllib.request.urlopen(f"{wb_base}/api/health").read().decode("utf-8"))
        assert wb_after["records"] == wb_before["records"] + 1
    finally:
        oa_srv.shutdown()
        wb_srv.shutdown()
        oa_srv.server_close()
        wb_srv.server_close()

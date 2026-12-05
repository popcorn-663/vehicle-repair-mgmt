"""OA 审核域测试：页面明细解析、三轨制台账核对、幂等入库与鉴权失效提示."""

import json
import shutil

import pytest

from vehicle_mgmt.common.db import connect
from vehicle_mgmt.config import find_repo_root
from vehicle_mgmt.oa_audit.client import (
    TokenExpiredError,
    _parse_oa_json,
    check_plate,
    import_pending_record,
)
from vehicle_mgmt.oa_audit.enrich import merge_into_pending, parse_page

REPO = find_repo_root()
DEMO_REPAIR_DB = REPO / "data" / "repair" / "vehicles.db"


def test_parse_oa_json_detects_expired_token():
    with pytest.raises(TokenExpiredError):
        _parse_oa_json("<!DOCTYPE HTML><html><body>请先登录系统</body></html>", 200)
    with pytest.raises(TokenExpiredError):
        _parse_oa_json('{"error": "unauthorized"}', 401)
    assert _parse_oa_json('{"items": []}', 200) == {"items": []}


def test_check_plate_respects_ev_three_track():
    res_ev = check_plate("EV8794", DEMO_REPAIR_DB)
    assert res_ev["in_ledger"] is True
    assert res_ev["vehicle"]["plate"] == "EV8794"
    assert res_ev["vehicle"]["vehicle_type"] == "电动车"

    res_alias = check_plate("星城EV3968", DEMO_REPAIR_DB)
    assert res_alias["in_ledger"] is True
    assert res_alias["vehicle"]["plate"] == "EV3968"


def test_enrich_parse_and_import_pending_record(tmp_path):
    assert parse_page(None)["items"] == []

    sample_text = (
        "编号：CLWXWB2026999001\n日期：2026年12月01日\n"
        "维保项目\n"
        "1\t更换轮胎\t320\t前轮\n"
        "2\t四轮定位\t180\t\n"
        "费用合计：\t\n500\n"
        "费用是否由公司承担：是\n"
        "流转信息 1. 张三 起草 2026-12-01 09:30:00\n"
    )
    rec = parse_page(sample_text)
    assert rec["no"] == "CLWXWB2026999001"
    assert rec["draft_time"] == "2026-12-01 09:30:00"
    assert len(rec["items"]) == 2
    assert rec["items_sum"] == 500.0
    assert rec["total_match"] is True

    scratch = tmp_path / "pending"
    scratch.mkdir()
    pending_json = scratch / "CLWXWB2026999001.json"
    pending_json.write_text(
        json.dumps(
            {
                "approval_no": "CLWXWB2026999001",
                "车牌": "星城EV3968",
                "送修人": "王测试/org",
                "维保类型": "故障维修",
                "费用合计": "500",
                "费用是否由公司承担": "是",
                "create_dept": "能力执行组/客户服务部",
                "doc_url": "http://oa.example.com/doc/CLWXWB2026999001?mode=edit",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    done, missing = merge_into_pending([rec], scratch)
    assert len(done) == 1 and missing == []

    db_copy = tmp_path / "repair.db"
    shutil.copy2(DEMO_REPAIR_DB, db_copy)

    r1 = import_pending_record("CLWXWB2026999001", db_copy, scratch)
    assert r1["ok"] is True and r1["skipped"] is False
    assert r1["vehicle_id"] is not None

    r2 = import_pending_record("CLWXWB2026999001", db_copy, scratch)
    assert r2["ok"] is True and r2["skipped"] is True

    conn = connect(db_copy, row_factory=True)
    row = conn.execute(
        "SELECT sender, doc_url, imported_at, draft_time, items FROM repair_records WHERE approval_no='CLWXWB2026999001'"
    ).fetchone()
    assert row["sender"] == "王测试"
    assert row["doc_url"] == "http://oa.example.com/doc/CLWXWB2026999001?mode=view"
    assert "T" not in row["imported_at"]
    assert row["draft_time"] == "2026-12-01 09:30:00"
    assert "更换轮胎" in row["items"]
    conn.close()

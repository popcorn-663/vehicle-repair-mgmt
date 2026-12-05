"""车牌三轨制匹配引擎与 URL 规范化测试."""

from vehicle_mgmt.common.db import connect
from vehicle_mgmt.common.plate import (
    build_plate_index,
    match_vehicle,
    norm_plate_ev,
    norm_plate_motor,
)
from vehicle_mgmt.common.url import normalize_oa_doc_url, strip_oa_domain_suffix
from vehicle_mgmt.repair.schema import ensure_repair_schema


def _make_db(tmp_path):
    db = tmp_path / "repair.db"
    conn = connect(db)
    ensure_repair_schema(conn)
    conn.executemany(
        "INSERT INTO vehicles(plate, plate_raw, vehicle_type, status) VALUES(?,?,?,?)",
        [
            ("粤X8820A", "粤X8820A", "汽车", "在用"),
            ("粤XM3021", "粤XM3021", "摩托车", "在用"),
            ("EV8794", "EV8794", "电动车", "在用"),
            ("EV3968", "EV3968", "电动车", "在用"),
        ],
    )
    vid_ev = conn.execute("SELECT id FROM vehicles WHERE plate='EV3968'").fetchone()[0]
    conn.execute(
        "INSERT INTO plate_alias(alias, vehicle_id, decided_by, decided_at) VALUES(?,?,?,?)",
        ("EV-3968", vid_ev, "test", "2026-12-05"),
    )
    conn.commit()
    return conn


def test_normalization_rules():
    assert norm_plate_motor("粵X 8820A") == "粤X8820A"
    assert norm_plate_motor("甹X8820A") == "粤X8820A"
    assert norm_plate_motor("粤8820A") == "粤X8820A"
    assert norm_plate_motor("X8820A") == "粤X8820A"
    assert norm_plate_ev(" ev8794 ") == "EV8794"
    # 电动车绝不补机动车前缀
    assert not norm_plate_ev("EV8794").startswith("粤X")


def test_three_track_matching_and_no_silent_fuzzy(tmp_path):
    conn = _make_db(tmp_path)
    v_idx, a_idx = build_plate_index(conn)

    # 精确匹配（含电动车原样编号）
    m_ev = match_vehicle("EV8794", v_idx, a_idx)
    assert m_ev.vehicle_id is not None and m_ev.method == "exact"

    # 电动车带地域前缀可归正，绝不误挂汽车
    m_ev_prefix = match_vehicle("星城EV3968", v_idx, a_idx)
    assert m_ev_prefix.vehicle_id is not None and m_ev_prefix.method == "normalized"

    # 别名优先
    m_alias = match_vehicle("EV-3968", v_idx, a_idx)
    assert m_alias.vehicle_id == m_ev_prefix.vehicle_id and m_alias.method == "alias"

    # 汽车异体字与缺城市字母归正
    m_car = match_vehicle("粵8820A", v_idx, a_idx)
    assert m_car.vehicle_id is not None and m_car.method == "normalized"

    # 1 位之差（粤XM3022 vs 粤XM3021）：绝不静默模糊挂接，必须 pending + suggestion
    m_collision = match_vehicle("粤XM3022", v_idx, a_idx)
    assert m_collision.vehicle_id is None
    assert m_collision.method == "pending"
    assert "粤XM3021" in m_collision.suggestion
    conn.close()


def test_url_and_sender_normalization():
    edit = "http://oa.example.com/doc/CLWXWB2026000901?mode=edit&tab=detail"
    view = "http://oa.example.com/doc/CLWXWB2026000901?mode=view&tab=detail"
    assert normalize_oa_doc_url(edit) == view
    assert normalize_oa_doc_url(view) == view
    assert strip_oa_domain_suffix("张三/org") == "张三"
    assert strip_oa_domain_suffix("李四") == "李四"

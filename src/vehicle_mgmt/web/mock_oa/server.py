"""高仿真模拟 OA 车辆维修维保审批系统（零依赖标准库 HTTP + SQLite）.

启动：
  python -m vehicle_mgmt web mock-oa [--port 8592]

页面：
  GET /                         OA 待办工作台（待审核 / 已办结 / 已驳回 + 模拟发起 + 重置演示）
  GET /doc/<approval_no>        OA 车辆维修审批单详情页（表单/明细/报价单附件预览/审批轨迹/办结与驳回）

API（供 user 发起 Hook 与 admin 审核脚本调用）：
  GET  /api/health
  GET  /api/todos?status=pending
  GET  /api/doc/<approval_no>
  GET  /attachments/<filename>
  POST /api/submit              user 角色自动发起新维修审批单（支持 base64 附件上传）
  POST /api/doc/<no>/approve    admin 角色办结（呈领导审批）
  POST /api/doc/<no>/reject     admin 角色驳回（退回起草人）
  POST /api/reset               重置仿真演示待办数据
"""

from __future__ import annotations

import argparse
import base64
import html as htmllib
import json
import mimetypes
import re
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from vehicle_mgmt.common.db import connect, now_str
from vehicle_mgmt.config import get_settings
from vehicle_mgmt.demo.seed import MOCK_OA_SCHEMA


def _esc(s: object) -> str:
    return htmllib.escape(str(s) if s is not None else "", quote=True)


def _row_to_doc(row: sqlite3.Row) -> dict[str, object]:
    d = dict(row)
    d["items"] = json.loads(d.pop("items_json") or "[]")
    d["attachments"] = json.loads(d.pop("attachments_json") or "[]")
    d["flow_log"] = json.loads(d.pop("flow_log_json") or "[]")
    return d


def _next_approval_no(conn: sqlite3.Connection) -> str:
    year = now_str()[:4]
    prefix = f"CLWXWB{year}"
    rows = conn.execute(
        "SELECT approval_no FROM oa_docs WHERE approval_no LIKE ?", (prefix + "%",)
    ).fetchall()
    max_seq = 905
    for (ano,) in rows:
        m = re.search(r"(\d{6})$", ano)
        if m:
            max_seq = max(max_seq, int(m.group(1)))
    return f"{prefix}{max_seq + 1:06d}"


def _render_list_page(workbench_url: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>协同办公 OA · 车辆维修维保审批（仿真系统）</title>
<style>
  :root{{--bg:#f2f5f9;--card:#fff;--line:#e2e8f0;--txt:#1e293b;--sub:#64748b;--pri:#1d4ed8;--ok:#15803d;--warn:#b45309;--bad:#b91c1c;}}
  *{{box-sizing:border-box;margin:0;padding:0}}
  body{{background:var(--bg);color:var(--txt);font:14px/1.6 "Microsoft YaHei","PingFang SC",system-ui,sans-serif}}
  header{{background:linear-gradient(135deg,#0f2d6b,#1d4ed8);color:#fff;padding:16px 28px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px}}
  header h1{{font-size:18px;font-weight:700;letter-spacing:.4px}}
  header .sub{{font-size:12px;opacity:.85;margin-top:2px}}
  .actions{{display:flex;gap:10px;align-items:center}}
  .btn{{padding:7px 14px;border-radius:6px;border:1px solid rgba(255,255,255,.35);background:rgba(255,255,255,.15);color:#fff;cursor:pointer;font-size:13px;text-decoration:none}}
  .btn:hover{{background:rgba(255,255,255,.28)}}
  .btn-pri{{background:#1d4ed8;border-color:#1d4ed8;color:#fff}}
  .btn-pri:hover{{background:#1e40af}}
  main{{max-width:1200px;margin:20px auto;padding:0 20px 50px}}
  .tabs{{display:flex;gap:8px;margin-bottom:14px;flex-wrap:wrap}}
  .tabs button{{padding:8px 16px;border:1px solid var(--line);background:#fff;border-radius:8px;cursor:pointer;font-size:13px;color:var(--sub)}}
  .tabs button.active{{background:#1d4ed8;color:#fff;border-color:#1d4ed8;font-weight:600}}
  .card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 18px;box-shadow:0 1px 3px rgba(15,23,42,.04)}}
  table{{width:100%;border-collapse:collapse;font-size:13px}}
  th,td{{padding:10px 10px;border-bottom:1px solid #eef2f7;text-align:left}}
  th{{background:#f8fafc;color:var(--sub);font-weight:600;white-space:nowrap}}
  tbody tr:hover{{background:#f8fafd}}
  .mono{{font-family:Consolas,monospace;font-size:12.5px}}
  .num{{text-align:right;font-variant-numeric:tabular-nums;font-weight:600}}
  .badge{{display:inline-block;padding:2px 9px;border-radius:10px;font-size:11.5px;font-weight:600}}
  .st-pending{{background:#fef3c7;color:#92400e}}
  .st-approved{{background:#dcfce7;color:#166534}}
  .st-rejected{{background:#fee2e2;color:#991b1b}}
  a.link{{color:var(--pri);text-decoration:none;font-weight:600}}
  a.link:hover{{text-decoration:underline}}
  .hint{{font-size:12px;color:var(--sub);margin-bottom:12px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px}}
</style>
</head>
<body>
<header>
  <div>
    <h1>协同办公 OA · 车辆维修维保审批系统（仿真演示环境）</h1>
    <div class="sub">星城综合运营 · 替代内网 OA，支持 user 角色自动发起与 admin 角色待办审核全流程闭环</div>
  </div>
  <div class="actions">
    <a class="btn" href="{_esc(workbench_url)}" target="_blank">打开维修管理工作台 ↗</a>
    <button class="btn" onclick="resetDemo()">↺ 重置演示待办</button>
    <button class="btn" onclick="loadList(curStatus)">↻ 刷新</button>
  </div>
</header>
<main>
  <div class="tabs" id="tabs">
    <button class="active" data-st="pending" onclick="loadList('pending', this)">待审核待办</button>
    <button data-st="approved" onclick="loadList('approved', this)">已办结</button>
    <button data-st="rejected" onclick="loadList('rejected', this)">已驳回</button>
    <button data-st="all" onclick="loadList('all', this)">全部单据</button>
  </div>
  <div class="card">
    <div class="hint">
      <span id="summary">加载中…</span>
      <span>API 端点：<code>GET /api/todos</code> · <code>POST /api/submit</code> · <code>POST /api/doc/&lt;编号&gt;/approve|reject</code></span>
    </div>
    <table>
      <thead>
        <tr>
          <th>审批编号</th><th>状态</th><th>车牌号</th><th>维保类型</th><th class="num">费用合计(¥)</th>
          <th>送修人</th><th>创建部门</th><th>附件</th><th>起草时间</th><th>操作</th>
        </tr>
      </thead>
      <tbody id="tbody"></tbody>
    </table>
  </div>
</main>
<script>
let curStatus = "pending";
const esc = s => String(s==null?"":s).replace(/[&<>"']/g, c=>({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c]));
const ST_LABEL = {{pending:"待审核", approved:"已办结", rejected:"已驳回"}};

async function loadList(st, btn){{
  curStatus = st;
  if(btn){{
    document.querySelectorAll("#tabs button").forEach(b=>b.classList.remove("active"));
    btn.classList.add("active");
  }}
  const r = await fetch("/api/todos?status=" + encodeURIComponent(st));
  const data = await r.json();
  document.getElementById("summary").textContent = `当前视图：${{ST_LABEL[st]||"全部"}} · 共 ${{data.length}} 条单据`;
  const tb = document.getElementById("tbody");
  if(!data.length){{
    tb.innerHTML = '<tr><td colspan="10" style="text-align:center;color:#94a3b8;padding:28px">当前分类暂无单据</td></tr>';
    return;
  }}
  tb.innerHTML = data.map(d=>`<tr>
    <td class="mono"><a class="link" href="/doc/${{encodeURIComponent(d.approval_no)}}">${{esc(d.approval_no)}}</a></td>
    <td><span class="badge st-${{esc(d.status)}}">${{esc(ST_LABEL[d.status]||d.status)}}</span></td>
    <td><b>${{esc(d.plate)}}</b></td>
    <td>${{esc(d.repair_type)}}</td>
    <td class="num">¥${{Number(d.cost||0).toLocaleString("zh-CN",{{minimumFractionDigits:2,maximumFractionDigits:2}})}}</td>
    <td>${{esc(d.sender)}}</td>
    <td style="font-size:12px;color:#475569">${{esc(d.create_dept)}}</td>
    <td>${{(d.attachments||[]).length ? `📎 ${{d.attachments.length}} 个` : '<span style="color:#dc2626">无附件</span>'}}</td>
    <td class="mono" style="font-size:12px">${{esc(d.draft_time)}}</td>
    <td><a class="link" href="/doc/${{encodeURIComponent(d.approval_no)}}">打开办理 →</a></td>
  </tr>`).join("");
}}

async function resetDemo(){{
  if(!confirm("确认重置 5 条仿真待办至初始「待审核」状态？（通过 user 新发起的测试单将保留）")) return;
  await fetch("/api/reset", {{method:"POST"}});
  loadList("pending", document.querySelector('#tabs button[data-st="pending"]'));
}}

loadList("pending");
</script>
</body>
</html>"""


def _render_doc_page(doc: dict[str, object]) -> str:
    st_map = {"pending": ("待审核", "st-pending"), "approved": ("已办结", "st-approved"), "rejected": ("已驳回", "st-rejected")}
    st_label, st_cls = st_map.get(str(doc["status"]), (str(doc["status"]), "st-pending"))

    items_rows = "".join(
        f"<tr><td>{_esc(it.get('seq',''))}</td><td>{_esc(it.get('proj',''))}</td>"
        f"<td class='num'>¥{_esc(it.get('amt',''))}</td><td>{_esc(it.get('note',''))}</td></tr>"
        for it in (doc["items"] or [])
    ) or "<tr><td colspan='4' style='color:#94a3b8'>无明细</td></tr>"

    att_html = ""
    for att in (doc["attachments"] or []):
        url = _esc(att.get("url", ""))
        name = _esc(att.get("name", "附件"))
        att_html += (
            f"<div class='att'><a href='{url}' target='_blank'>📎 {name}（点击查看大图）</a>"
            f"<br><a href='{url}' target='_blank'><img src='{url}' alt='{name}'></a></div>"
        )
    if not att_html:
        att_html = "<p style='color:#b91c1c;font-weight:600'>⚠ 本审批单未上传报价单或维修清单附件</p>"

    flow_rows = "".join(
        f"<tr><td>{_esc(f.get('step',''))}</td><td>{_esc(f.get('actor',''))}</td>"
        f"<td class='mono'>{_esc(f.get('time',''))}</td><td>{_esc(f.get('opinion',''))}</td></tr>"
        for f in (doc["flow_log"] or [])
    )

    action_box = ""
    if doc["status"] == "pending":
        action_box = """
  <div class="card">
    <h3>车管员审核意见（当前节点：综管部车辆管理人员审核）</h3>
    <textarea id="comment" rows="3" placeholder="请输入拟办意见或驳回理由，例如：已审核。车牌在册，报价单金额与明细核验一致，呈领导审批。"></textarea>
    <div class="act-row">
      <button class="btn-ok" onclick="doAction('approve')">✓ 呈领导审批（办结）</button>
      <button class="btn-bad" onclick="doAction('reject')">✗ 驳回至起草人</button>
      <span id="msg" style="font-size:13px;color:#475569"></span>
    </div>
  </div>"""

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>{_esc(doc['approval_no'])} · 车辆维修维保审批单（仿真 OA）</title>
<style>
  body{{background:#f2f5f9;color:#1e293b;font:14px/1.6 "Microsoft YaHei",system-ui,sans-serif;margin:0;padding:20px 24px 50px}}
  .wrap{{max-width:980px;margin:0 auto}}
  .top{{display:flex;justify-content:space-between;align-items:center;margin-bottom:14px}}
  .top a{{color:#1d4ed8;text-decoration:none;font-weight:600}}
  .card{{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:18px 22px;margin-bottom:14px}}
  h1{{font-size:20px;margin:0 0 6px;display:flex;align-items:center;gap:10px}}
  h3{{font-size:15px;margin:0 0 10px;border-left:4px solid #1d4ed8;padding-left:10px}}
  .badge{{padding:2px 10px;border-radius:10px;font-size:12px;font-weight:600}}
  .st-pending{{background:#fef3c7;color:#92400e}} .st-approved{{background:#dcfce7;color:#166534}} .st-rejected{{background:#fee2e2;color:#991b1b}}
  .grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:10px 18px;margin-top:12px}}
  .kv b{{display:block;font-size:11.5px;color:#64748b}}
  .kv span{{font-size:14px;font-weight:600}}
  table{{width:100%;border-collapse:collapse;font-size:13px}}
  th,td{{padding:8px 10px;border-bottom:1px solid #eef2f7;text-align:left}}
  th{{background:#f8fafc;color:#64748b}}
  .num{{text-align:right;font-variant-numeric:tabular-nums;font-weight:600}}
  .mono{{font-family:Consolas,monospace;font-size:12.5px}}
  .att img{{max-width:100%;max-height:460px;border:1px solid #cbd5e1;border-radius:6px;margin-top:8px}}
  textarea{{width:100%;padding:10px;border:1px solid #cbd5e1;border-radius:8px;font:inherit}}
  .act-row{{margin-top:10px;display:flex;gap:10px;align-items:center}}
  .btn-ok{{background:#15803d;color:#fff;border:none;padding:8px 18px;border-radius:6px;cursor:pointer;font-weight:600}}
  .btn-bad{{background:#b91c1c;color:#fff;border:none;padding:8px 18px;border-radius:6px;cursor:pointer;font-weight:600}}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <a href="/">← 返回仿真 OA 待办列表</a>
    <span class="mono" style="color:#64748b">UNID: {_esc(doc['unid'])}</span>
  </div>
  <div class="card">
    <h1>车辆维修维保审批单 <span class="badge {st_cls}">{st_label}</span></h1>
    <div style="color:#64748b;font-size:12.5px">审批编号：{_esc(doc['approval_no'])}　·　起草时间：{_esc(doc['draft_time'])}</div>
    <div class="grid">
      <div class="kv"><b>车牌号码</b><span>{_esc(doc['plate'])}</span></div>
      <div class="kv"><b>维保类型</b><span>{_esc(doc['repair_type'])}（大型维修：{_esc(doc['is_major'])}）</span></div>
      <div class="kv"><b>费用合计</b><span style="color:#b91c1c;font-size:16px">¥{float(doc['cost']):,.2f}</span></div>
      <div class="kv"><b>送修人 / 起草人</b><span>{_esc(doc['sender'])} / {_esc(doc['drafter'])}</span></div>
      <div class="kv"><b>创建部门</b><span>{_esc(doc['create_dept'])}</span></div>
      <div class="kv"><b>费用公司承担</b><span>{_esc(doc['cost_by_company'])}</span></div>
      <div class="kv"><b>维修单位</b><span>{_esc(doc['vendor'] or '未填')}</span></div>
      <div class="kv" style="grid-column:span 2"><b>备注</b><span>{_esc(doc['remark'] or '—')}</span></div>
    </div>
  </div>
  <div class="card">
    <h3>维保项目明细</h3>
    <table><thead><tr><th>#</th><th>维修项目</th><th class="num">预估金额(元)</th><th>备注</th></tr></thead>
      <tbody>{items_rows}</tbody>
    </table>
  </div>
  <div class="card">
    <h3>附件（报价单 / 维修清单卡）</h3>
    {att_html}
  </div>
  <div class="card">
    <h3>流转信息与审批意见</h3>
    <table><thead><tr><th>环节</th><th>处理人</th><th>时间</th><th>意见</th></tr></thead>
      <tbody>{flow_rows}</tbody>
    </table>
  </div>
  {action_box}
</div>
<script>
async function doAction(act){{
  const cmt = document.getElementById("comment").value.trim() || (act==="approve" ? "已审核，同意呈领导审批。" : "审核不通过，请重新核验。");
  const r = await fetch(`/api/doc/{_esc(doc['approval_no'])}/` + act, {{
    method:"POST", headers:{{"Content-Type":"application/json"}}, body:JSON.stringify({{comment:cmt}})
  }});
  const d = await r.json();
  if(d.ok) location.reload();
  else document.getElementById("msg").textContent = "操作失败：" + (d.error||"");
}}
</script>
</body>
</html>"""


def create_mock_oa_server(
    db_path: Path,
    att_dir: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8592,
    workbench_url: str = "http://127.0.0.1:8591",
) -> ThreadingHTTPServer:
    conn = connect(db_path)
    conn.executescript(MOCK_OA_SCHEMA)
    conn.close()
    att_dir.mkdir(parents=True, exist_ok=True)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, body: bytes | dict | list | str, ctype: str = "application/json; charset=utf-8") -> None:
            if isinstance(body, (dict, list)):
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            elif isinstance(body, str):
                raw = body.encode("utf-8")
            else:
                raw = body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/":
                self._send(200, _render_list_page(workbench_url), "text/html; charset=utf-8")
                return

            if path == "/api/health":
                c = connect(db_path)
                counts = dict(c.execute("SELECT status, COUNT(*) FROM oa_docs GROUP BY status").fetchall())
                c.close()
                self._send(200, {"ok": True, "counts": counts})
                return

            if path == "/api/todos":
                st = (qs.get("status") or ["pending"])[0]
                c = connect(db_path, row_factory=True)
                if st == "all":
                    rows = c.execute("SELECT * FROM oa_docs ORDER BY draft_time DESC LIMIT 100").fetchall()
                else:
                    rows = c.execute("SELECT * FROM oa_docs WHERE status=? ORDER BY draft_time DESC", (st,)).fetchall()
                c.close()
                self._send(200, [_row_to_doc(r) for r in rows])
                return

            if path.startswith("/api/doc/"):
                ano = unquote(path[len("/api/doc/"):]).strip("/")
                c = connect(db_path, row_factory=True)
                row = c.execute("SELECT * FROM oa_docs WHERE approval_no=?", (ano,)).fetchone()
                c.close()
                if not row:
                    self._send(404, {"error": f"未找到单据 {ano}"})
                    return
                self._send(200, _row_to_doc(row))
                return

            if path.startswith("/doc/"):
                ano = unquote(path[len("/doc/"):]).strip("/")
                c = connect(db_path, row_factory=True)
                row = c.execute("SELECT * FROM oa_docs WHERE approval_no=?", (ano,)).fetchone()
                c.close()
                if not row:
                    self._send(404, f"<h3>未找到审批单 {_esc(ano)}</h3>", "text/html; charset=utf-8")
                    return
                self._send(200, _render_doc_page(_row_to_doc(row)), "text/html; charset=utf-8")
                return

            if path.startswith("/attachments/"):
                fname = Path(unquote(path[len("/attachments/"):])).name
                fpath = (att_dir / fname).resolve()
                if not fpath.is_file() or att_dir.resolve() not in fpath.parents:
                    self._send(404, {"error": "attachment not found"})
                    return
                ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
                self._send(200, fpath.read_bytes(), ctype)
                return

            self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path == "/api/submit":
                try:
                    payload = self._read_json()
                except Exception as exc:
                    self._send(400, {"ok": False, "error": f"JSON 解析失败: {exc}"})
                    return

                plate = str(payload.get("plate", "")).strip()
                if not plate:
                    self._send(400, {"ok": False, "error": "缺少车牌号 plate"})
                    return
                try:
                    cost = float(payload.get("cost", 0))
                except (ValueError, TypeError):
                    self._send(400, {"ok": False, "error": "cost 必须为数字"})
                    return

                c = connect(db_path)
                ano = _next_approval_no(c)
                unid = f"48258EFF0000000000000000{abs(hash(ano)) % 0xFFFFFFFF:08X}"
                ts = now_str()
                sender = str(payload.get("sender") or "一线送修人").strip()
                drafter = str(payload.get("drafter") or sender).strip()
                dept = str(payload.get("create_dept") or "业务班组/运营部").strip()
                rtype = str(payload.get("repair_type") or "故障维修").strip()
                is_major = "是" if cost >= 3000 else str(payload.get("is_major") or "否")
                vendor = str(payload.get("vendor") or "").strip()
                remark = str(payload.get("remark") or (f"维修单位：{vendor}" if vendor else "")).strip()
                items = payload.get("items") or []

                attachments: list[dict[str, str]] = []
                att_b64 = payload.get("attachment_base64")
                att_name = payload.get("attachment_name")
                if att_b64 and att_name:
                    safe_ext = Path(str(att_name)).suffix.lower() or ".png"
                    saved_name = f"{ano}_upload{safe_ext}"
                    (att_dir / saved_name).write_bytes(base64.b64decode(att_b64))
                    attachments.append({"name": saved_name, "url": f"/attachments/{saved_name}"})

                flow_log = [
                    {"step": "1. user 拍照发起审批（已流转至 admin 车管管理员待办）", "actor": drafter, "time": ts, "opinion": "通过智能体识别报价单并复核确认后自动发起，待车管管理员审批"}
                ]
                c.execute(
                    """INSERT INTO oa_docs(
                         approval_no, unid, status, plate, sender, drafter, create_dept, repair_type,
                         is_major, cost, cost_by_company, vendor, remark, items_json, attachments_json,
                         flow_log_json, draft_time, updated_at
                       ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        ano, unid, "pending", plate, sender, drafter, dept, rtype,
                        is_major, cost, "是", vendor, remark,
                        json.dumps(items, ensure_ascii=False),
                        json.dumps(attachments, ensure_ascii=False),
                        json.dumps(flow_log, ensure_ascii=False),
                        ts, ts,
                    ),
                )
                c.commit()
                c.close()
                self._send(201, {
                    "ok": True,
                    "approval_no": ano,
                    "unid": unid,
                    "status": "pending",
                    "doc_url": f"http://{host}:{port}/doc/{ano}",
                    "attachments": attachments,
                })
                return

            m = re.match(r"^/api/doc/([^/]+)/(approve|reject)$", path)
            if m:
                ano = unquote(m.group(1))
                action = m.group(2)
                payload = self._read_json()
                comment = str(payload.get("comment") or ("已审核，呈领导审批。" if action == "approve" else "审核不通过，请重新核验。")).strip()
                actor = str(payload.get("actor") or "车管管理员").strip()

                c = connect(db_path, row_factory=True)
                row = c.execute("SELECT * FROM oa_docs WHERE approval_no=?", (ano,)).fetchone()
                if not row:
                    c.close()
                    self._send(404, {"ok": False, "error": f"未找到单据 {ano}"})
                    return
                flow = json.loads(row["flow_log_json"] or "[]")
                ts = now_str()
                new_status = "approved" if action == "approve" else "rejected"
                step_name = "2. 车管员审核通过（呈领导审批）" if action == "approve" else "2. 车管员驳回（退回起草人）"
                flow.append({"step": step_name, "actor": actor, "time": ts, "opinion": comment})
                c.execute(
                    "UPDATE oa_docs SET status=?, flow_log_json=?, updated_at=? WHERE approval_no=?",
                    (new_status, json.dumps(flow, ensure_ascii=False), ts, ano),
                )
                c.commit()
                c.close()
                self._send(200, {"ok": True, "approval_no": ano, "status": new_status, "message": "文件已提交给审批人（仿真）" if action == "approve" else "文件已退回起草人（仿真）"})
                return

            if path == "/api/reset":
                c = connect(db_path, row_factory=True)
                # 清理演示期间新建的 0906 及以后单据，还原 5 条标准预置待办
                c.execute("DELETE FROM oa_docs WHERE approval_no > 'CLWXWB2026000905'")
                for ano in (
                    "CLWXWB2026000901", "CLWXWB2026000902", "CLWXWB2026000903",
                    "CLWXWB2026000904", "CLWXWB2026000905",
                ):
                    row = c.execute("SELECT draft_time, drafter FROM oa_docs WHERE approval_no=?", (ano,)).fetchone()
                    if row:
                        init_log = [{"step": "1. 起草申请", "actor": row["drafter"], "time": row["draft_time"], "opinion": "提交车辆维修维保审批"}]
                        c.execute(
                            "UPDATE oa_docs SET status='pending', flow_log_json=?, updated_at=? WHERE approval_no=?",
                            (json.dumps(init_log, ensure_ascii=False), now_str(), ano),
                        )
                c.commit()
                c.close()
                self._send(200, {"ok": True, "reset": 5})
                return

            self._send(404, {"error": "not found"})

    return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    ap = argparse.ArgumentParser(description="启动高仿真模拟 OA 车辆维修审批系统")
    ap.add_argument("--db", default=str(settings.repo_root / "data" / "mock_oa" / "mock_oa.db"))
    ap.add_argument("--attachments", default=str(settings.repo_root / "data" / "mock_oa" / "attachments"))
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8592)
    args = ap.parse_args(argv)

    srv = create_mock_oa_server(
        Path(args.db),
        Path(args.attachments),
        host=args.host,
        port=args.port,
        workbench_url=f"http://{args.host}:{settings.repair_port}",
    )
    print(f"模拟 OA 车辆维修审批系统已启动: http://{args.host}:{args.port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n模拟 OA 服务已停止。")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

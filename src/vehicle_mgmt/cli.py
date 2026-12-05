"""统一命令行入口：`vm <command>` 或 `python -m vehicle_mgmt <command>`."""

from __future__ import annotations

import sys

USAGE_TEXT = """车辆维修维保整体管理工具包 CLI (vehicle-repair-mgmt)

用法:
  python -m vehicle_mgmt <domain> [action] [options]

运维与部署:
  doctor               一键环境、数据库、模拟 OA 与多模态探针自检
  install-skills       按角色（user / admin / all）一键安装 Agent 技能包
  demo seed            一键生成 100% 脱敏仿真维修库、模拟 OA 待办与高清报价单图片

user 角色（一线送修人）:
  submit preview       对报价单识别结果执行金额自洽与三轨车牌预检，生成复核草稿
  submit create        user 确认无误后自动 Hook 发起模拟 OA 维修审批并上传附件

admin 角色（车管审核与资产分析）:
  audit scan           扫描待审核车辆维修待办（默认对接本地模拟 OA）
  audit fetch          拉取单条待办详情与报价单附件至暂存目录
  audit check-plate    三轨制车牌台账核对与历史维修 8 维风控异常分析
  audit check-risk     对待审单据实时运行 8 维异常/套现规则引擎并生成白话追问话术
  audit approve        执行审核通过（呈领导审批）
  audit reject         执行审核驳回（退回起草人）
  audit import-record  审核通过后幂等入库维修事实库
  audit enrich         从页面渲染文本补齐维保明细与真实起草时间

  repair init-db       建维修库并导入台账与存量维保 Excel
  repair import-excel  增量分析/落库月度维保审批 Excel (--analyze / --commit)
  repair update-ledger 台账同步更新（默认干跑，--apply 备份后落库）
  repair profile       生成单车维修档案 HTML 交付页
  repair risk-scan     全库或单车运行 10 维确定性异常与套现风控扫描
  repair audit-db      审计维修库数据质量（可选 --fix-hygiene --apply）

定点维修企业、合同与核价基准:
  contract list        查看中标定点维修企业、合同期限、工时价与折扣率台账
  contract add         采购完成后录入新的定点维修合同（自动备份）
  contract benchmarks  查看标准工时定额库、固定配件价目表与网购市场基准价库
  contract check-quote 按合同条款、工时定额与网购基准价实时核验报价单合规性

本地 HTML 管理工作台与模拟 OA:
  web workbench        一键同时启动「维修管理工作台 (:8591)」与「模拟 OA (:8592)」
  web repair           仅启动车辆维修查询工作台（零依赖原生 HTTP，默认端口 8591）
  web mock-oa          仅启动高仿真模拟 OA 审批系统（默认端口 8592）
"""


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(USAGE_TEXT)
        return 0 if args else 1

    domain = args[0]
    rest1 = args[1:]

    if domain == "doctor":
        from vehicle_mgmt.ops import main_doctor
        return main_doctor(rest1)
    if domain == "install-skills":
        from vehicle_mgmt.ops import main_install
        return main_install(rest1)

    if len(args) < 2:
        print(USAGE_TEXT)
        return 1

    action, rest = args[1], args[2:]

    if domain == "demo" and action == "seed":
        from vehicle_mgmt.demo.seed import main as fn
        return fn(rest)

    if domain == "submit" and action in ("preview", "create"):
        from vehicle_mgmt.oa_audit.submit import main as fn
        return fn([action, *rest])

    if domain == "repair":
        if action == "init-db":
            from vehicle_mgmt.repair.init_db import main as fn
            return fn(rest)
        if action == "import-excel":
            from vehicle_mgmt.repair.import_excel import main as fn
            return fn(rest)
        if action == "update-ledger":
            from vehicle_mgmt.repair.update_ledger import main as fn
            return fn(rest)
        if action == "profile":
            from vehicle_mgmt.repair.profile import main as fn
            return fn(rest)
        if action == "risk-scan":
            from vehicle_mgmt.repair.risk_engine import main as fn
            return fn(rest)
        if action == "audit-db":
            from vehicle_mgmt.repair.audit_db import main as fn
            return fn(rest)

    if domain == "audit":
        if action in ("scan", "fetch", "check-plate", "check-risk", "approve", "reject", "import-record"):
            from vehicle_mgmt.oa_audit.client import main as fn
            return fn([action, *rest])
        if action == "enrich":
            from vehicle_mgmt.oa_audit.enrich import main as fn
            return fn(rest)

    if domain == "contract" and action in ("list", "add", "benchmarks", "check-quote"):
        from vehicle_mgmt.repair.contract import main as fn
        return fn([action, *rest])

    if domain == "web":
        if action == "workbench":
            from vehicle_mgmt.web.workbench import main as fn
            return fn(rest)
        if action == "repair":
            from vehicle_mgmt.web.repair_app.server import main as fn
            return fn(rest)
        if action == "mock-oa":
            from vehicle_mgmt.web.mock_oa.server import main as fn
            return fn(rest)

    print(f"未知命令: {domain} {action}\n\n{USAGE_TEXT}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

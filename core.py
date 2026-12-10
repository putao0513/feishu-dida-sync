import hashlib
import json
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CFG_FILE = ROOT / "config.json"
STATE = ROOT / "state"
STATE.mkdir(exist_ok=True)
MAP_FILE = STATE / "mapping.json"
TASK_MAP_FILE = STATE / "task_mapping.json"
BOARD_MAP_FILE = STATE / "board_mapping.json"
CAPTURED_FILE = STATE / "captured.json"

# ── 所有非敏感配置直接写死在此，无需 config.json ──
# 滴答凭据通过环境变量注入（GitHub Secrets），本地开发可用 config.json 或环境变量
_BUILTIN = {
    "identity": "user",
    "base_token": "DxI8bVCCMaehZwsXc1Qc9ptEnXe",
    "table_id": "tblqjWO6QRSikPZL",
    "table_name": "待办任务",
    "base_url": "https://chagee.feishu.cn/base/DxI8bVCCMaehZwsXc1Qc9ptEnXe",
    "dry_run": False,
    "port": 8765,
    "fields": {
        "title": "任务名称",
        "content": "任务描述",
        "url": "超链接",
        "due": "截止日期",
        "status": "状态",
        "disposition": "处置状态",
        "priority": "优先级",
        "business": "业务方",
        "creator": "提出人or对接人",
        "source": "来源",
        "record_type": "记录类型",
        "prd_code": "PRD 编号",
        "prd_stage": "PRD 阶段",
        "prd_version": "版本",
        "prd_doubt": "存疑点状态",
        "prd_progress": "进度%",
        "created_at": "任务创建时间",
        "completed_at": "完成时间",
        "progress": "进度更新",
    },
    "capture": {
        "default_status": "待办",
        "default_disposition": "有效",
        "default_priority": "中优先级",
        "default_record_type": "日常待办",
    },
    "project_boards": [
        {
            "key": "landray",
            "name": "茶姬 & 蓝凌 BPM 项目进度看板",
            "base_token": "Vp3fbwwY7aJj0qsRi4kc3QVKnRc",
            "table_id": "tblfVKeNPLct8A5s",
            "base_url": "https://chagee.feishu.cn/base/Vp3fbwwY7aJj0qsRi4kc3QVKnRc",
            "record_type": "蓝凌项目",
            "source_label": "蓝凌看板同步",
            "title_prefix": "[蓝凌] ",
            "default_business": "蓝凌",
            "tag": "蓝凌项目",
        },
    ],
    "sync": {
        "priority_map": {"高优先级": 5, "中优先级": 3, "低优先级": 1},
        "project_id": "",       # ← 填你的滴答清单项目 ID
        "dida_status_field": "",
    },
    "feishu": {
        "app_id": "",
        "app_secret": "",
        "user_access_token": "",
        "user_refresh_token": "",
        "user_redirect_uri": "http://localhost:38001/callback",
        "task_scope": "task:task:read task:comment:read offline_access",
        "refresh_token_out": "",
    },
    "dida": {
        "api_base": "https://api.dida365.com/open/v1",
        "token": "",
        "refresh_token": "",
        "token_obtained_at": "",
        "client_id": "",        # ← 填你的滴答应用 Client ID
        "client_secret": "",
        "redirect_uri": "http://127.0.0.1:38000/callback",
        "enabled": True,
    },
}


def cfg():
    import os

    config = json.loads(json.dumps(_BUILTIN))  # deep copy

    # 本地 config.json（如存在）覆盖内置默认值
    if CFG_FILE.exists():
        try:
            local = json.loads(CFG_FILE.read_text(encoding="utf-8"))
            for k, v in local.items():
                if isinstance(v, dict) and isinstance(config.get(k), dict):
                    config[k].update(v)
                else:
                    config[k] = v
        except Exception:
            pass

    # 环境变量最高优先级——只覆盖敏感凭据（strip 清除尾部换行/空格）
    env_map = {
        "DIDA_TOKEN": ("dida", "token"),
        "DIDA_REFRESH_TOKEN": ("dida", "refresh_token"),
        "DIDA_CLIENT_ID": ("dida", "client_id"),
        "DIDA_CLIENT_SECRET": ("dida", "client_secret"),
        "DIDA_PROJECT_ID": ("sync", "project_id"),
        "FEISHU_APP_ID": ("feishu", "app_id"),
        "FEISHU_APP_SECRET": ("feishu", "app_secret"),
        "FEISHU_USER_ACCESS_TOKEN": ("feishu", "user_access_token"),
        "FEISHU_USER_REFRESH_TOKEN": ("feishu", "user_refresh_token"),
        "FEISHU_REFRESH_TOKEN_OUT": ("feishu", "refresh_token_out"),
    }
    for env_key, (section, field) in env_map.items():
        val = os.getenv(env_key)
        if val:
            val = val.strip()
            config.setdefault(section, {})[field] = val

    return config


def _read(path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


# ── 飞书 Base HTTP API（替代 lark-cli，适用于 GitHub Actions） ──

_feishu_token_cache = {"token": "", "expires": 0.0}
_feishu_user_token_cache = {"token": "", "expires": 0.0}
_user_name_cache = {}


def _feishu_token():
    now = time.time()
    if _feishu_token_cache["token"] and _feishu_token_cache["expires"] > now + 60:
        return _feishu_token_cache["token"]
    f = cfg().get("feishu") or {}
    app_id = (f.get("app_id") or "").strip()
    app_secret = (f.get("app_secret") or "").strip()
    if not app_id or not app_secret:
        raise RuntimeError("FEISHU_APP_ID / FEISHU_APP_SECRET 环境变量未设置")
    req = urllib.request.Request(
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        data=json.dumps({"app_id": app_id, "app_secret": app_secret}).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        resp = json.loads(r.read().decode("utf-8"))
    if resp.get("code") != 0:
        raise RuntimeError("飞书认证失败: %s" % resp.get("msg", resp))
    _feishu_token_cache["token"] = resp["tenant_access_token"]
    _feishu_token_cache["expires"] = now + resp.get("expire", 7200)
    return _feishu_token_cache["token"]


def _feishu_user_token():
    """获取飞书 user_access_token：优先用 refresh_token 滚动刷新并落盘/输出。"""
    now = time.time()
    if _feishu_user_token_cache["token"] and _feishu_user_token_cache["expires"] > now + 60:
        return _feishu_user_token_cache["token"]
    f = cfg().get("feishu") or {}
    app_id = (f.get("app_id") or "").strip()
    app_secret = (f.get("app_secret") or "").strip()
    rt = (f.get("user_refresh_token") or "").strip()
    at = (f.get("user_access_token") or "").strip()
    out_file = (f.get("refresh_token_out") or "").strip() or None
    if rt and app_id and app_secret:
        from feishu_oauth import refresh_feishu_user_token
        res = refresh_feishu_user_token(app_id, app_secret, rt, out_file=out_file)
        _feishu_user_token_cache["token"] = res["access_token"]
        _feishu_user_token_cache["expires"] = now + res["expires_in"]
        # 本地开发若存在 config.json 且未走环境变量，则顺带回写最新令牌
        import os
        if CFG_FILE.exists() and not os.getenv("FEISHU_USER_REFRESH_TOKEN"):
            try:
                local = json.loads(CFG_FILE.read_text(encoding="utf-8"))
                lf = local.setdefault("feishu", {})
                lf["user_access_token"] = res["access_token"]
                if res.get("refresh_token"):
                    lf["user_refresh_token"] = res["refresh_token"]
                lf["user_token_obtained_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                _write(CFG_FILE, local)
            except Exception:
                pass
        return _feishu_user_token_cache["token"]
    if at:
        _feishu_user_token_cache["token"] = at
        _feishu_user_token_cache["expires"] = now + 1800
        return at
    raise RuntimeError("未配置 FEISHU_USER_REFRESH_TOKEN / FEISHU_USER_ACCESS_TOKEN")


def _feishu_api(method, path, body=None, token=None):
    tok = token or _feishu_token()
    url = "https://open.feishu.cn/open-apis" + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + tok,
        "Content-Type": "application/json; charset=utf-8",
    })
    with urllib.request.urlopen(req, timeout=60) as r:
        resp = json.loads(r.read().decode("utf-8"))
    if resp.get("code") != 0:
        raise RuntimeError("飞书 API %s: %s" % (resp.get("code"), resp.get("msg", "")))
    return resp.get("data", {})


def _resolve_user_name(open_id, user_token=None):
    """Resolve an open_id to a display name; cache misses and failures as empty."""
    import urllib.parse
    key = str(open_id or "").strip()
    if not key:
        return ""
    if key in _user_name_cache:
        return _user_name_cache[key]
    name = ""
    try:
        token = user_token or _feishu_user_token()
        path = "/contact/v3/users/%s?user_id_type=open_id" % urllib.parse.quote(key, safe="")
        data = _feishu_api("GET", path, token=token)
        user = data.get("user") or data
        name = str(user.get("name") or "").strip()
    except Exception:
        pass
    _user_name_cache[key] = name
    return name


def lark(args, payload=None):
    c = cfg()
    exe = shutil.which("lark-cli")
    if not exe:
        raise RuntimeError("lark-cli not found in PATH")
    cmd = [exe, "base"] + list(args) + ["--as", c["identity"]]
    tmp = None
    if payload is not None:
        tmp = STATE / (".payload-%d.json" % int(time.time() * 1000))
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        cmd = [("@" + str(tmp)) if x == "@PAYLOAD" else x for x in cmd]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=90)
        if r.returncode != 0:
            raise RuntimeError("lark-cli rc=%s: %s" % (r.returncode, (r.stderr or "")[:400]))
        data = json.loads(r.stdout)
        if data.get("ok") is False:
            raise RuntimeError("lark-cli: %s" % json.dumps(data, ensure_ascii=False)[:400])
        if "manifest_version" in data:
            return data
        return data.get("data", data)
    finally:
        if tmp and tmp.exists():
            tmp.unlink()


def _normalize_field(v):
    """飞书 API 文本字段返回 [{type,text}] 列表，需归一化为字符串"""
    if isinstance(v, list):
        if v and isinstance(v[0], dict):
            return "".join(seg.get("text", "") for seg in v)
        return v  # 多选字段本身就是字符串列表
    if isinstance(v, dict):
        return v.get("text", "") or v.get("link", "")
    return v


def _extract_url_link(v):
    """提取多维表格 URL 字段中的原始链接，供 guid 兜底匹配。"""
    if isinstance(v, dict):
        return (v.get("link") or v.get("text") or "").strip()
    if isinstance(v, str):
        import re
        m = re.search(r"\((https?://[^)]+)\)", v)
        if m:
            return m.group(1).strip()
        return v.strip()
    return ""


def _feishu_list_via_cli():
    """本地未配 FEISHU_APP_ID/SECRET 时，回退用本机 lark-cli 读取多维表格记录。"""
    c = cfg()
    manifest = lark([
        "+record-list",
        "--base-token", c["base_token"],
        "--table-id", c["table_id"],
        "--format", "ndjson",
    ])
    rec_file = Path(manifest["record_file"])
    man_file = Path(manifest.get("manifest_file") or "")
    records = []
    try:
        if rec_file.exists():
            for line in rec_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                item = json.loads(line)
                row = {"record_id": item["record_id"]}
                fields = item.get("fields") or item
                for k, v in fields.items():
                    if k == "record_id":
                        continue
                    row[k] = _normalize_field(v)
                    if k == c["fields"]["url"]:
                        row["_url_link"] = _extract_url_link(v)
                records.append(row)
    finally:
        for p in (rec_file, man_file):
            try:
                if p and p.exists():
                    p.unlink()
            except Exception:
                pass
    return records


def feishu_list():
    c = cfg()
    f = c.get("feishu") or {}
    if not (f.get("app_id") and f.get("app_secret")) and shutil.which("lark-cli"):
        return _feishu_list_via_cli()
    app_token, table_id = c["base_token"], c["table_id"]
    records, page_token = [], ""
    while True:
        path = "/bitable/v1/apps/%s/tables/%s/records/search?page_size=500" % (app_token, table_id)
        if page_token:
            path += "&page_token=" + page_token
        # 不在 API 查询层过滤状态：同步需要看到已完成、已失效以及映射记录，
        # 才能更新完成状态并清理被删除/失效的滴答任务。
        data = _feishu_api("POST", path, {"automatic_fields": False})
        for item in data.get("items", []):
            row = {"record_id": item["record_id"]}
            for k, v in item.get("fields", {}).items():
                row[k] = _normalize_field(v)
                if k == c["fields"]["url"]:
                    row["_url_link"] = _extract_url_link(v)
            records.append(row)
        if not data.get("has_more") or not data.get("page_token"):
            break
        page_token = data["page_token"]
    return records


def feishu_list_board(base_token, table_id, url_field=None):
    """只读拉取外部协作项目看板（如蓝凌项目进度总表）；云端走 tenant_access_token，本机无 App 凭据时回退 lark-cli。"""
    c = cfg()
    f = c.get("feishu") or {}
    if not (f.get("app_id") and f.get("app_secret")) and shutil.which("lark-cli"):
        manifest = lark([
            "+record-list",
            "--base-token", base_token,
            "--table-id", table_id,
            "--format", "ndjson",
        ])
        rec_file = Path(manifest["record_file"])
        man_file = Path(manifest.get("manifest_file") or "")
        records = []
        try:
            if rec_file.exists():
                for line in rec_file.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    item = json.loads(line)
                    row = {"record_id": item["record_id"]}
                    fields = item.get("fields") or item
                    for k, v in fields.items():
                        if k == "record_id":
                            continue
                        row[k] = _normalize_field(v)
                        if url_field and k == url_field:
                            row["_url_link"] = _extract_url_link(v)
                    records.append(row)
        finally:
            for p in (rec_file, man_file):
                try:
                    if p and p.exists():
                        p.unlink()
                except Exception:
                    pass
        return records, "cli"

    records, page_token = [], ""
    while True:
        path = "/bitable/v1/apps/%s/tables/%s/records/search?page_size=500" % (base_token, table_id)
        if page_token:
            path += "&page_token=" + page_token
        data = _feishu_api("POST", path, {"automatic_fields": False})
        for item in data.get("items", []):
            row = {"record_id": item["record_id"]}
            for k, v in item.get("fields", {}).items():
                row[k] = _normalize_field(v)
                if url_field and k == url_field:
                    row["_url_link"] = _extract_url_link(v)
            records.append(row)
        if not data.get("has_more") or not data.get("page_token"):
            break
        page_token = data["page_token"]
    return records, "api"


def _board_first_text(row, key):
    vals = _as_values(row.get(key))
    return str(vals[0]).strip() if vals else ""


def _format_date_ymd(ms):
    import datetime
    if not ms:
        return ""
    tz = datetime.timezone(datetime.timedelta(hours=8))
    return datetime.datetime.fromtimestamp(ms / 1000, tz).strftime("%Y-%m-%d")


def _pick_board_due_ms(row):
    """在 UAT / 上线 / 验收三个日期中，优先取 >= 今日的最近里程碑；若均已过则取最晚非空日。"""
    import datetime
    tz = datetime.timezone(datetime.timedelta(hours=8))
    today_start_ms = int(
        datetime.datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
    )
    candidates = []
    for key in ("预计 UAT 就绪日", "预计/实际上线日", "预计/实际验收日"):
        ms = _parse_task_time_ms(row.get(key))
        if ms:
            candidates.append(ms)
    if not candidates:
        return None
    upcoming = [m for m in candidates if m >= today_start_ms]
    return min(upcoming) if upcoming else max(candidates)


def _map_board_priority(pri_text):
    if pri_text.startswith(("P0", "P1")):
        return "高优先级"
    if pri_text.startswith("P3"):
        return "低优先级"
    return "中优先级"


def _map_board_status(stage_text):
    if "已验收闭环" in stage_text or stage_text.startswith("⑩"):
        return "已完成"
    if any(stage_text.startswith(p) for p in ("①", "②", "③")):
        return "待办"
    return "进行中"


def _build_bitable_fields_from_board_row(board, src_row):
    """将外部项目看板记录映射为个人工作台「待办任务」字段（对外看板为单向权威源）。"""
    c = cfg()
    f = c["fields"]
    title = str(src_row.get("项目/需求名称") or "").strip()
    line = _board_first_text(src_row, "所属条线")
    pri_raw = _board_first_text(src_row, "优先级")
    stage = _board_first_text(src_row, "当前阶段")
    health = _board_first_text(src_row, "健康状态")
    wait_for = _board_first_text(src_row, "当前等待方")
    blocker = str(src_row.get("当前卡点 / 下一步动作") or "").strip()
    biz_owner = str(src_row.get("业务负责人") or "").strip()
    vendor_owner = str(src_row.get("蓝凌负责人") or src_row.get("甄零/厂商负责人") or "").strip()
    mandays = src_row.get("报价人天")
    quote_status = _board_first_text(src_row, "报价确认状态")
    cost_owner = _board_first_text(src_row, "费用归属 / 合同")
    source_chat = str(src_row.get("关联群聊/来源") or "").strip()
    prd_url = src_row.get("_url_link") or _extract_url_link(src_row.get("PRD / 方案链接"))
    uat_ms = _parse_task_time_ms(src_row.get("预计 UAT 就绪日"))
    go_ms = _parse_task_time_ms(src_row.get("预计/实际上线日"))
    acc_ms = _parse_task_time_ms(src_row.get("预计/实际验收日"))
    due_ms = _pick_board_due_ms(src_row)
    upd_ms = _parse_task_time_ms(src_row.get("最后更新时间"))

    # 顶部高密度摘要行（同步到滴答 -> Notion 后直接一屏可读）
    head_parts = [p for p in (stage, health, ("等待方：%s" % wait_for) if wait_for else "") if p]
    if mandays not in (None, ""):
        md_txt = "%s人天" % mandays
        if quote_status:
            md_txt += "（%s）" % quote_status
        head_parts.append(md_txt)
    elif quote_status:
        head_parts.append("报价：%s" % quote_status)
    if line:
        head_parts.append("条线：%s" % line)

    desc_lines = []
    if head_parts:
        desc_lines.append("📌 " + " | ".join(head_parts))
    if blocker:
        desc_lines.append("卡点与下一步：" + blocker)
    schedule_parts = []
    if uat_ms:
        schedule_parts.append("UAT " + _format_date_ymd(uat_ms))
    if go_ms:
        schedule_parts.append("上线 " + _format_date_ymd(go_ms))
    if acc_ms:
        schedule_parts.append("验收 " + _format_date_ymd(acc_ms))
    if schedule_parts:
        desc_lines.append("排期：" + " · ".join(schedule_parts))
    owner_parts = []
    if biz_owner:
        owner_parts.append("业务 " + biz_owner)
    if vendor_owner:
        owner_parts.append("厂商 " + vendor_owner)
    if cost_owner:
        owner_parts.append("费用 " + cost_owner)
    if owner_parts:
        desc_lines.append("对接：" + " | ".join(owner_parts))
    if source_chat:
        desc_lines.append("关联群聊：" + source_chat)
    if prd_url:
        desc_lines.append("PRD/方案：" + prd_url)

    src_url = "%s?table=%s&record_id=%s" % (board["base_url"], board["table_id"], src_row["record_id"])
    target_status = _map_board_status(stage)
    creator_parts = [p for p in (
        ("业务:" + biz_owner) if biz_owner else "",
        ("厂商:" + vendor_owner) if vendor_owner else "",
    ) if p]
    prog_time = _format_date_ymd(upd_ms) or time.strftime("%Y-%m-%d")
    progress_line = "[%s] %s｜%s｜等:%s｜%s" % (
        prog_time, stage or "-", health or "-", wait_for or "-", blocker[:120]
    )

    fields = {
        f["title"]: title,
        f["content"]: "\n".join(desc_lines),
        f["status"]: target_status,
        f["disposition"]: "有效",
        f["priority"]: _map_board_priority(pri_raw),
        f["record_type"]: board["record_type"],
        f["source"]: board["source_label"],
        f["business"]: [board["default_business"]],
        f["url"]: {"link": src_url, "text": "打开" + board["record_type"] + "看板"},
        f["progress"]: progress_line,
    }
    if creator_parts:
        fields[f["creator"]] = " / ".join(creator_parts)[:100]
    if due_ms is not None:
        fields[f["due"]] = due_ms
    if target_status == "已完成" and (acc_ms or upd_ms):
        fields[f["completed_at"]] = acc_ms or upd_ms
    return fields


def _board_row_hash(board, src_row, target_fields):
    raw = json.dumps({
        "board": board["key"],
        "src_id": src_row["record_id"],
        "fields": target_fields,
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _extract_board_src_id_from_row(row):
    import re
    u = row.get("_url_link") or ""
    m = re.search(r"[?&]record_id=(rec[a-zA-Z0-9]+)", u)
    return m.group(1) if m else ""


def sync_project_boards_to_bitable(run=False, limit=0):
    """阶段 1B：将独立协作的项目看板（如蓝凌 BPM 看板）单向幂等汇聚到个人工作台「待办任务」。"""
    c = cfg()
    f = c.get("feishu") or {}
    boards = c.get("project_boards") or []
    if not boards:
        return {
            "stage": "project_boards_to_bitable",
            "skipped_stage": True,
            "reason": "未配置 project_boards",
            "source_mode": "bitable",
            "dry_run": True,
            "scanned": 0,
            "blank_skipped": 0,
            "counts": {"create": 0, "update": 0, "archive": 0, "skip": 0},
            "plan": [],
            "executed": [],
            "errors": [],
        }

    wb_rows = feishu_list()
    wb_by_id = {r["record_id"]: r for r in wb_rows}
    wb_by_src = {}
    for r in wb_rows:
        sid = _extract_board_src_id_from_row(r)
        if sid:
            wb_by_src[sid] = r

    mapping = _read(BOARD_MAP_FILE, {})
    plan, blank, errors = [], [], []
    scanned = 0
    source_modes = set()
    active_keys = set()

    for board in boards:
        try:
            src_rows, mode = feishu_list_board(board["base_token"], board["table_id"], url_field="PRD / 方案链接")
            source_modes.add(mode)
        except Exception as e:
            errors.append({"record_id": board["key"], "error": _notify_error_text(e)})
            continue

        for src_row in src_rows:
            scanned += 1
            src_id = src_row["record_id"]
            title = str(src_row.get("项目/需求名称") or "").strip()
            if not title:
                blank.append(src_id)
                continue
            mkey = "%s:%s" % (board["key"], src_id)
            active_keys.add(mkey)
            fields = _build_bitable_fields_from_board_row(board, src_row)
            h = _board_row_hash(board, src_row, fields)

            mapped = mapping.get(mkey) or {}
            target_rid = mapped.get("record_id")
            if target_rid and target_rid not in wb_by_id:
                target_rid = None
            if not target_rid and src_id in wb_by_src:
                target_rid = wb_by_src[src_id]["record_id"]

            if target_rid and mapped.get("record_id") == target_rid and mapped.get("hash") == h:
                action = "skip"
            elif target_rid:
                action = "update"
            else:
                action = "create"

            plan.append({
                "key": mkey,
                "board": board["key"],
                "src_record_id": src_id,
                "record_id": target_rid,
                "title": board["title_prefix"] + title,
                "action": action,
                "hash": h,
                "fields": fields,
            })

    # 源看板中已删除的记录：将个人工作台对应行标记为「已存档」（由阶段 2 自动清理滴答任务）
    if not errors:
        for mkey, mapped in list(mapping.items()):
            if mkey not in active_keys:
                target_rid = mapped.get("record_id")
                if target_rid and target_rid in wb_by_id:
                    wb_row = wb_by_id[target_rid]
                    if "已存档" not in _as_values(wb_row.get(c["fields"]["disposition"])):
                        plan.append({
                            "key": mkey,
                            "board": mkey.split(":", 1)[0],
                            "src_record_id": mkey.split(":", 1)[-1],
                            "record_id": target_rid,
                            "title": str(wb_row.get(c["fields"]["title"]) or "(archived)"),
                            "action": "archive",
                            "hash": None,
                            "fields": {c["fields"]["disposition"]: "已存档"},
                        })

    can_write_bitable = bool(f.get("app_id") and f.get("app_secret"))
    dry = (not run) or c["dry_run"] or (not can_write_bitable)
    executed = []
    exec_plan = plan[:limit] if limit and limit > 0 else plan
    if not dry:
        for item in exec_plan:
            if item["action"] == "skip":
                continue
            try:
                if item["action"] == "create":
                    rid = feishu_bitable_create(item["fields"])
                else:
                    rid = item["record_id"]
                    feishu_bitable_update(rid, item["fields"])
                if item["action"] == "archive":
                    mapping.pop(item["key"], None)
                else:
                    mapping[item["key"]] = {
                        "record_id": rid,
                        "hash": item["hash"],
                        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    }
                executed.append({"key": item["key"], "record_id": rid, "action": item["action"]})
            except Exception as e:
                errors.append({"record_id": item["key"], "error": _notify_error_text(e)})
        _write(BOARD_MAP_FILE, mapping)

    return {
        "stage": "project_boards_to_bitable",
        "skipped_stage": False,
        "source_mode": ",".join(sorted(source_modes)) or "bitable",
        "dry_run": dry,
        "scanned": scanned,
        "blank_skipped": len(blank),
        "counts": {a: sum(1 for x in plan if x["action"] == a) for a in ("create", "update", "archive", "skip")},
        "blockers": [b for b, ok in (
            ("FEISHU_APP_ID/SECRET", can_write_bitable),
            ("config.dry_run=false", not c["dry_run"]),
        ) if not ok],
        "plan": plan,
        "executed": executed,
        "errors": errors,
    }


# ── 阶段 1：飞书原生任务 → 飞书多维表格「待办任务」 ──


def _parse_task_due_ms(task):
    due = task.get("due") or {}
    ts = due.get("timestamp")
    if ts is not None and str(ts).strip():
        try:
            return int(str(ts).strip())
        except ValueError:
            pass
    due_at = (task.get("due_at") or "").strip()
    if due_at:
        import datetime
        try:
            dt = datetime.datetime.fromisoformat(due_at.replace("Z", "+00:00"))
            return int(dt.timestamp() * 1000)
        except Exception:
            pass
    return None


def _parse_task_time_ms(value):
    """Parse Feishu task timestamps represented as milliseconds or date strings."""
    import datetime
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) or str(value).strip().isdigit():
        try:
            return int(float(value))
        except (TypeError, ValueError, OverflowError):
            return None
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return int(dt.timestamp() * 1000)
    except (TypeError, ValueError, OverflowError):
        return None


def _source_label(value):
    if isinstance(value, dict):
        value = value.get("source") or value.get("type") or value.get("value")
    try:
        source = int(value)
    except (TypeError, ValueError):
        source = None
    if source == 2:
        return "飞书消息转任务"
    if source == 6:
        return "飞书文档任务"
    return "飞书任务"


def _normalize_feishu_task(task):
    guid = (task.get("guid") or task.get("task_guid") or "").strip()
    summary = (task.get("summary") or "").strip()
    description = (task.get("description") or "").strip()
    url = (task.get("url") or "").strip()
    if not url and guid:
        url = "https://applink.feishu.cn/client/todo/detail?guid=" + guid
    status_str = (task.get("status") or "").strip().lower()
    completed = bool(
        task.get("completed") is True
        or status_str == "done"
        or (task.get("completed_at") and str(task.get("completed_at")).strip() not in ("", "0"))
    )
    due_ms = _parse_task_due_ms(task)
    created_ms = _parse_task_time_ms(task.get("created_at"))
    completed_ms = _parse_task_time_ms(task.get("completed_at"))
    creator = task.get("creator") or {}
    return {
        "guid": guid,
        "summary": summary,
        "description": description,
        "url": url,
        "due_ms": due_ms,
        "completed": completed,
        "source_label": _source_label(task.get("source")),
        "created_ms": created_ms,
        "completed_ms": completed_ms,
        "creator_id": str(creator.get("id") or creator.get("open_id") or "").strip(),
        "creator_name": "",
        "comments_text": "",
    }


def _feishu_list_tasks_api():
    """通过飞书 Task v2 HTTP API（user_access_token）拉取与我相关的全部任务。"""
    import urllib.error
    token = _feishu_user_token()
    # 优先使用 list_related_task（覆盖我创建 / 我负责 / 我关注，含未完成与已完成）
    endpoints = [
        ("/task/v2/task_v2/list_related_task?page_size=100&user_id_type=open_id", "list_related_task"),
        ("/task/v2/tasks?type=my_tasks&page_size=50&user_id_type=open_id", "my_tasks"),
    ]
    last_err = None
    for base_path, mode_name in endpoints:
        tasks, page_token = [], ""
        try:
            for _ in range(40):
                path = base_path + ("&page_token=" + page_token if page_token else "")
                data = _feishu_api("GET", path, token=token)
                tasks.extend(data.get("items") or [])
                if not data.get("has_more") or not data.get("page_token"):
                    return [_normalize_feishu_task(t) for t in tasks if (t.get("guid") or t.get("task_guid"))], mode_name
                page_token = data["page_token"]
            return [_normalize_feishu_task(t) for t in tasks if (t.get("guid") or t.get("task_guid"))], mode_name
        except (urllib.error.HTTPError, RuntimeError) as e:
            last_err = e
            continue
    raise RuntimeError("飞书任务 API 读取失败: %s" % last_err)


def _feishu_list_tasks_cli():
    """本地开发兜底：使用本机已登录的 lark-cli 读取与我相关的全部飞书任务。"""
    exe = shutil.which("lark-cli")
    if not exe:
        raise RuntimeError("lark-cli not found in PATH")
    cmd = [exe, "task", "+get-related-tasks", "--as", "user", "--page-all", "--json"]
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=90)
    if r.returncode != 0:
        raise RuntimeError("lark-cli task rc=%s: %s" % (r.returncode, (r.stderr or "")[:400]))
    payload = json.loads(r.stdout)
    if payload.get("ok") is False:
        raise RuntimeError("lark-cli task: %s" % json.dumps(payload, ensure_ascii=False)[:400])
    items = (payload.get("data") or {}).get("items") or []
    return [_normalize_feishu_task(t) for t in items if (t.get("guid") or t.get("task_guid"))], "lark-cli"


def _format_task_comments(comments):
    import datetime
    normalized = []
    for comment in comments or []:
        if not isinstance(comment, dict):
            continue
        content = comment.get("content") or comment.get("text") or ""
        if isinstance(content, dict):
            content = content.get("text") or ""
        content = str(content).strip()
        if not content:
            continue
        created_ms = _parse_task_time_ms(comment.get("created_at") or comment.get("create_time"))
        if created_ms is None:
            continue
        creator = comment.get("creator") or {}
        open_id = creator.get("id") or creator.get("open_id") or ""
        name = _resolve_user_name(open_id)
        normalized.append((created_ms, name, content))
    normalized.sort(key=lambda x: x[0])
    tz = datetime.timezone(datetime.timedelta(hours=8))
    lines = []
    for created_ms, name, content in normalized:
        stamp = datetime.datetime.fromtimestamp(created_ms / 1000, tz).strftime("%Y-%m-%d %H:%M")
        speaker = (name + "：") if name else ""
        lines.append("[%s] %s%s" % (stamp, speaker, content))
    return "\n".join(lines)


def _feishu_task_comments_api(guid):
    import urllib.parse
    comments, page_token = [], ""
    resource_id = urllib.parse.quote(str(guid), safe="")
    while True:
        path = "/task/v2/comments?resource_type=task&resource_id=%s&page_size=50" % resource_id
        if page_token:
            path += "&page_token=" + urllib.parse.quote(page_token, safe="")
        data = _feishu_api("GET", path, token=_feishu_user_token())
        comments.extend(data.get("items") or [])
        if not data.get("has_more") or not data.get("page_token"):
            return comments
        page_token = data["page_token"]


def _feishu_task_comments_cli(guid):
    exe = shutil.which("lark-cli")
    if not exe:
        raise RuntimeError("lark-cli not found in PATH")
    cmd = [exe, "task", "comments", "list", "--resource-type", "task",
           "--resource-id", str(guid), "--as", "user", "--page-all", "--json"]
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    if r.returncode != 0:
        raise RuntimeError("lark-cli task comments rc=%s" % r.returncode)
    payload = json.loads(r.stdout)
    if payload.get("ok") is False:
        raise RuntimeError("lark-cli task comments failed")
    data = payload.get("data") or {}
    return data.get("items") or payload.get("items") or []


def _load_task_comments(guid, source_mode):
    try:
        if source_mode == "lark-cli":
            comments = _feishu_task_comments_cli(guid)
        else:
            comments = _feishu_task_comments_api(guid)
        return _format_task_comments(comments)
    except Exception:
        # 评论权限/接口异常不得阻断主任务同步，也不得覆盖人工进度字段。
        return ""


def feishu_list_tasks(source="auto"):
    f = cfg().get("feishu") or {}
    has_api_creds = bool(f.get("user_access_token") or (f.get("user_refresh_token") and f.get("app_id") and f.get("app_secret")))
    if source == "api":
        return _feishu_list_tasks_api()
    if source == "cli":
        return _feishu_list_tasks_cli()
    if has_api_creds:
        return _feishu_list_tasks_api()
    if shutil.which("lark-cli"):
        return _feishu_list_tasks_cli()
    return None, "unconfigured"


def _task_hash(task):
    raw = json.dumps([
        task["summary"],
        task["description"],
        task["url"],
        task["due_ms"],
        task["completed"],
        task.get("source_label"),
        task.get("created_ms"),
        task.get("completed_ms"),
        task.get("comments_text"),
        task.get("creator_name"),
    ], ensure_ascii=False, sort_keys=True)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _extract_guid_from_row(row):
    import re
    link = row.get("_url_link") or ""
    if link:
        m = re.search(r"[?&]guid=([0-9a-fA-F-]{8,})", link)
        if m:
            return m.group(1)
    return None


def _build_bitable_fields_from_task(task, is_create=True, existing_row=None):
    """构建飞书任务→多维表格字段；更新时坚持「多维表格本地优先」，不覆盖人工编辑过的字段。"""
    c = cfg()
    f, d = c["fields"], c["capture"]
    row = existing_row or {}
    existing_status = _as_values(row.get(f["status"]))

    if is_create:
        target_status = "已完成" if task["completed"] else d["default_status"]
        fields = {
            f["title"]: task["summary"],
            f["content"]: task["description"],
            f["status"]: target_status,
            f["source"]: task["source_label"],
            f["disposition"]: d["default_disposition"],
            f["priority"]: d["default_priority"],
            f["record_type"]: d["default_record_type"],
        }
        if task.get("creator_name"):
            fields[f["creator"]] = task["creator_name"]
        if task["url"]:
            fields[f["url"]] = {"link": task["url"], "text": "查看飞书任务"}
        if task["due_ms"] is not None:
            fields[f["due"]] = task["due_ms"]
        if task.get("created_ms") is not None:
            fields[f["created_at"]] = task["created_ms"]
        if task["completed"] and task.get("completed_ms") is not None:
            fields[f["completed_at"]] = task["completed_ms"]
        if task.get("comments_text"):
            fields[f["progress"]] = task["comments_text"]
        return fields

    # ── 更新模式：多维表格本地人工编辑优先，仅做空值补齐与单向完成推进 ──
    fields = {}
    if not str(row.get(f["title"]) or "").strip() and task["summary"]:
        fields[f["title"]] = task["summary"]
    if not str(row.get(f["content"]) or "").strip() and task["description"]:
        fields[f["content"]] = task["description"]
    if not _as_values(row.get(f["source"])) and task["source_label"]:
        fields[f["source"]] = task["source_label"]
    if not str(row.get(f["creator"]) or "").strip() and task.get("creator_name"):
        fields[f["creator"]] = task["creator_name"]
    if not row.get("_url_link") and task["url"]:
        fields[f["url"]] = {"link": task["url"], "text": "查看飞书任务"}
    if not row.get(f["due"]) and task["due_ms"] is not None:
        fields[f["due"]] = task["due_ms"]
    if not row.get(f["created_at"]) and task.get("created_ms") is not None:
        fields[f["created_at"]] = task["created_ms"]

    # 状态只单向推进至「已完成」：多维表格已标「已完成」或「进行中」绝不被飞书未完成覆写回去
    if task["completed"] and "已完成" not in existing_status:
        fields[f["status"]] = "已完成"
    if (task["completed"] or "已完成" in existing_status) and (not row.get(f["completed_at"])) and task.get("completed_ms") is not None:
        fields[f["completed_at"]] = task["completed_ms"]

    # 进度更新：仅当多维表格为空，或原内容本身就是同步评论格式（[YYYY-MM-DD 开头）时才同步评论，保护人工进度
    existing_progress = str(row.get(f["progress"]) or "").strip()
    if task.get("comments_text") and (not existing_progress or existing_progress.startswith("[20")):
        if existing_progress != task["comments_text"]:
            fields[f["progress"]] = task["comments_text"]

    return fields


def feishu_bitable_create(fields):
    c = cfg()
    data = _feishu_api(
        "POST",
        "/bitable/v1/apps/%s/tables/%s/records/batch_create" % (c["base_token"], c["table_id"]),
        {"records": [{"fields": fields}]},
    )
    recs = data.get("records") or []
    if not recs or not recs[0].get("record_id"):
        raise RuntimeError("多维表格新建记录未返回 record_id")
    return recs[0]["record_id"]


def feishu_bitable_update(record_id, fields):
    c = cfg()
    _feishu_api(
        "PUT",
        "/bitable/v1/apps/%s/tables/%s/records/%s" % (c["base_token"], c["table_id"], record_id),
        {"fields": fields},
    )


def sync_feishu_tasks_to_bitable(run=False, limit=0, source="auto"):
    """阶段 1：将飞书原生任务（含历史已完成）幂等同步到飞书多维表格「待办任务」。"""
    c = cfg()
    f = c.get("feishu") or {}
    tasks, mode = feishu_list_tasks(source=source)
    if tasks is None:
        return {
            "stage": "feishu_tasks_to_bitable",
            "skipped_stage": True,
            "reason": "未配置 FEISHU_USER_REFRESH_TOKEN 且本机无 lark-cli，跳过阶段 1（不影响多维表格→滴答同步）",
            "source_mode": mode,
            "dry_run": True,
            "scanned": 0,
            "counts": {"create": 0, "update": 0, "skip": 0},
            "plan": [],
            "executed": [],
            "errors": [],
        }

    for task in tasks:
        task["comments_text"] = _load_task_comments(task["guid"], mode)
        if task.get("creator_id"):
            task["creator_name"] = _resolve_user_name(task["creator_id"])

    rows = feishu_list()
    row_by_id = {r["record_id"]: r for r in rows}
    row_by_guid = {}
    for r in rows:
        g = _extract_guid_from_row(r)
        if g:
            row_by_guid[g] = r

    mapping = _read(TASK_MAP_FILE, {})
    plan = []
    blank = []
    for task in tasks:
        if not task["summary"]:
            blank.append(task["guid"])
            continue
        guid = task["guid"]
        h = _task_hash(task)
        mapped = mapping.get(guid) or {}
        record_id = mapped.get("record_id")
        if record_id and record_id not in row_by_id:
            record_id = None
        if not record_id and guid in row_by_guid:
            record_id = row_by_guid[guid]["record_id"]

        if record_id and mapped.get("record_id") == record_id and mapped.get("hash") == h:
            action = "skip"
        elif record_id:
            action = "update"
        else:
            action = "create"

        existing_row = row_by_id.get(record_id) if record_id else None
        fields = _build_bitable_fields_from_task(task, is_create=(action == "create"), existing_row=existing_row)
        if action == "update" and not fields:
            action = "skip"
        plan.append({
            "guid": guid,
            "title": task["summary"],
            "completed": task["completed"],
            "action": action,
            "record_id": record_id,
            "hash": h,
            "fields": fields,
        })

    can_write_bitable = bool(f.get("app_id") and f.get("app_secret"))
    dry = (not run) or c["dry_run"] or (not can_write_bitable)
    executed, errors = [], []
    exec_plan = plan[:limit] if limit and limit > 0 else plan
    if not dry:
        for item in exec_plan:
            if item["action"] == "skip":
                continue
            try:
                if item["action"] == "create":
                    rid = feishu_bitable_create(item["fields"])
                else:
                    rid = item["record_id"]
                    feishu_bitable_update(rid, item["fields"])
                mapping[item["guid"]] = {
                    "record_id": rid,
                    "hash": item["hash"],
                    "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
                executed.append({
                    "guid": item["guid"],
                    "record_id": rid,
                    "action": item["action"],
                })
            except Exception as e:
                errors.append({"guid": item["guid"], "error": str(e)[:200]})
        _write(TASK_MAP_FILE, mapping)

    return {
        "stage": "feishu_tasks_to_bitable",
        "skipped_stage": False,
        "source_mode": mode,
        "dry_run": dry,
        "scanned": len(tasks),
        "blank_skipped": len(blank),
        "counts": {a: sum(1 for x in plan if x["action"] == a) for a in ("create", "update", "skip")},
        "blockers": [b for b, ok in (
            ("FEISHU_APP_ID/SECRET", can_write_bitable),
            ("config.dry_run=false", not c["dry_run"]),
        ) if not ok],
        "plan": plan,
        "executed": executed,
        "errors": errors,
    }


def build_fields(p):
    c = cfg()
    f, d = c["fields"], c["capture"]
    fields = {
        f["title"]: (p.get("title") or "").strip(),
        f["content"]: p.get("content") or "",
        f["status"]: [d["default_status"]],
        f["disposition"]: [d["default_disposition"]],
        f["priority"]: [p.get("priority") or d["default_priority"]],
        f["record_type"]: [p.get("record_type") or d["default_record_type"]],
    }
    if p.get("url"):
        fields[f["url"]] = p["url"]
    if p.get("due"):
        fields[f["due"]] = p["due"]
    if p.get("business"):
        fields[f["business"]] = [p["business"]]
    return fields


def feishu_create(fields, dry=None):
    c = cfg()
    dry_run = c["dry_run"] if dry is None else dry
    if dry_run:
        return {"dry_run": True, "record_id": None, "fields": fields}
    data = _feishu_api("POST",
        "/bitable/v1/apps/%s/tables/%s/records/batch_create" % (c["base_token"], c["table_id"]),
        {"records": [{"fields": fields}]})
    recs = data.get("records", [])
    return {"dry_run": False, "record_id": recs[0]["record_id"] if recs else None, "raw": data}


def capture(p):
    title = (p.get("title") or "").strip()
    if not title:
        raise ValueError("title is required")
    digest = hashlib.md5((title + "|" + (p.get("content") or "")).encode("utf-8")).hexdigest()
    seen = _read(CAPTURED_FILE, [])
    if digest in seen and not p.get("force"):
        return {"duplicate": True, "message": "same title+content already captured"}
    fields = build_fields(p)
    res = feishu_create(fields)
    if not res["dry_run"]:
        seen.append(digest)
        _write(CAPTURED_FILE, seen[-300:])
    return {"duplicate": False, "title": title, **res}


def _hash(row):
    c = cfg()
    f = c["fields"]
    keys = (
        f["title"], f["content"], f["due"], f["priority"], f["status"],
        f["disposition"], f["source"], f["record_type"], f["business"],
        f["prd_stage"], f["prd_version"], f["prd_doubt"], f["prd_progress"],
    )
    raw = json.dumps([*[row.get(k) for k in keys], row.get("_url_link")], ensure_ascii=False, sort_keys=True)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def normalize_due(v):
    import datetime
    import re
    if isinstance(v, (int, float)):
        tz = datetime.timezone(datetime.timedelta(hours=8))
        return datetime.datetime.fromtimestamp(v / 1000, tz).isoformat(timespec="seconds")
    return re.sub(r"\.\d{3}(?=[+-]\d{2}:?\d{2}|Z$)", "", str(v).strip())


def _as_values(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _clean_tag(text):
    import re
    s = re.sub(r"[/\\\s]+", "-", str(text or "").strip()).strip("-")
    return s[:30]


def build_task(row, task_id=None):
    c = cfg()
    f, s = c["fields"], c["sync"]
    title = (row.get(f["title"]) or "").strip() or "(untitled)"
    record_types = _as_values(row.get(f["record_type"]))
    source_values = _as_values(row.get(f["source"]))
    boards = c.get("project_boards") or []
    matched_board = next((b for b in boards if b["record_type"] in record_types), None)
    is_prd = "PRD 管理" in record_types
    if is_prd and not title.startswith("[PRD]"):
        title = "[PRD] " + title
    elif matched_board and not title.startswith(matched_board["title_prefix"].strip()):
        title = matched_board["title_prefix"] + title
    elif (not is_prd) and (not matched_board) and any(str(value).startswith("飞书") for value in source_values) and not title.startswith("[飞书任务]"):
        title = "[飞书任务] " + title
    desc = row.get(f["content"]) or ""
    ref = "[feishu] %s?table=%s  record_id=%s" % (c["base_url"], c["table_id"], row["record_id"])
    direct_url = row.get("_url_link") or ""
    pieces = []
    if is_prd:
        meta_parts = []
        stage = (_as_values(row.get(f["prd_stage"])) or [""])[0]
        prog = str(row.get(f["prd_progress"]) or "").strip()
        if stage:
            meta_parts.append("阶段：%s%s" % (stage, (" (%s%%)" % prog) if prog != "" else ""))
        ver = (_as_values(row.get(f["prd_version"])) or [""])[0]
        if ver:
            meta_parts.append("版本：%s" % ver)
        doubt = (_as_values(row.get(f["prd_doubt"])) or [""])[0]
        if doubt:
            meta_parts.append("存疑：%s" % doubt)
        if meta_parts:
            pieces.append("📌 " + " | ".join(meta_parts))
    if desc:
        pieces.append(desc)
    if direct_url:
        link_label = "PRD 文档" if is_prd else ((matched_board["record_type"] + "看板") if matched_board else "飞书任务")
        pieces.append("%s：%s" % (link_label, direct_url))
    pieces.append(ref)
    desc = "\n\n".join(pieces)
    pri = row.get(f["priority"]) or []
    if isinstance(pri, str):
        pri = [pri]
    tags = []
    if is_prd:
        tags.append("PRD")
    if matched_board and matched_board.get("tag"):
        bt = _clean_tag(matched_board["tag"])
        if bt and bt not in tags:
            tags.append(bt)
    for biz in _as_values(row.get(f["business"])):
        t = _clean_tag(biz)
        if t and t not in tags:
            tags.append(t)
    task = {
        "title": title,
        "content": desc,
        "priority": s["priority_map"].get(pri[0] if pri else "", 0),
        "status": 2 if "已完成" in _as_values(row.get(f["status"])) else 0,
        "projectId": s["project_id"],
    }
    if tags:
        task["tags"] = tags
    if row.get(f["due"]):
        task["dueDate"] = normalize_due(row[f["due"]])
    if task_id:
        task["id"] = task_id  # 滴答 OpenAPI 更新任务时 body 的 id 为必填
    return task


def dida_request(method, path, body=None, _retry=True):
    import urllib.error
    d = cfg()["dida"]
    if not d.get("token"):
        raise RuntimeError("dida.token is empty")

    def _call(token):
        req = urllib.request.Request(
            d["api_base"].rstrip("/") + path,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None,
            method=method,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read().decode("utf-8")
            return json.loads(raw) if raw else {}

    try:
        return _call(d["token"])
    except urllib.error.HTTPError as e:
        if e.code == 401 and _retry:
            from oauth import refresh_access_token
            fresh = refresh_access_token()
            if fresh:
                return _call(fresh)
            raise RuntimeError("dida token 已过期且无 refresh_token，请重新运行：python oauth.py auth") from e
        raise


def _sync_dida_completions_to_bitable(rows, mapping, run=False):
    """反向轻量闭环：滴答已勾选完成但多维表格仍未完成时，自动回写多维表格状态与完成时间。"""
    import urllib.error
    c = cfg()
    f = c["fields"]
    pid = c["sync"].get("project_id")
    token_ok = bool(c["dida"].get("token")) and c["dida"].get("enabled")
    can_write_bitable = bool(c["feishu"].get("app_id") and c["feishu"].get("app_secret"))
    dry = (not run) or c["dry_run"] or (not can_write_bitable)
    result = {"checked": 0, "completed_in_dida": [], "executed": [], "errors": []}
    if not token_ok or not pid or not mapping:
        return result

    board_record_types = {b["record_type"] for b in (c.get("project_boards") or [])}
    candidates = []
    for row in rows:
        rid = row["record_id"]
        if "有效" not in _as_values(row.get(f["disposition"])):
            continue
        if "已完成" in _as_values(row.get(f["status"])):
            continue
        # 外部项目看板（如蓝凌项目）由源看板单向权威驱动，不做滴答反向回写完成，避免与源看板震荡
        if any(rt in board_record_types for rt in _as_values(row.get(f["record_type"]))):
            continue
        tid = (mapping.get(rid) or {}).get("taskId")
        if tid:
            candidates.append((row, tid))
    if not candidates:
        return result

    try:
        pdata = dida_request("GET", "/project/%s/data" % pid)
        open_ids = {t.get("id") for t in (pdata.get("tasks") or []) if isinstance(t, dict) and t.get("id")}
    except Exception as e:
        result["errors"].append({"record_id": "dida_project_data", "error": _notify_error_text(e)})
        return result

    for row, tid in candidates:
        result["checked"] += 1
        if tid in open_ids:
            continue
        try:
            task_detail = dida_request("GET", "/project/%s/task/%s" % (pid, tid))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue  # 滴答侧被删除的任务不误标为已完成
            result["errors"].append({"record_id": row["record_id"], "error": _notify_error_text(e)})
            continue
        except Exception as e:
            result["errors"].append({"record_id": row["record_id"], "error": _notify_error_text(e)})
            continue

        if not isinstance(task_detail, dict) or task_detail.get("status") != 2:
            continue

        completed_ms = _parse_task_time_ms(task_detail.get("completedTime")) or int(time.time() * 1000)
        title = (row.get(f["title"]) or "").strip()
        result["completed_in_dida"].append({"record_id": row["record_id"], "taskId": tid, "title": title})
        if not dry:
            try:
                upd = {f["status"]: "已完成"}
                if not row.get(f["completed_at"]):
                    upd[f["completed_at"]] = completed_ms
                feishu_bitable_update(row["record_id"], upd)
                row[f["status"]] = "已完成"
                if not row.get(f["completed_at"]):
                    row[f["completed_at"]] = completed_ms
                # 同步刷新 mapping hash，避免后续阶段 2 重复更新滴答
                if row["record_id"] in mapping:
                    mapping[row["record_id"]]["hash"] = _hash(row)
                    mapping[row["record_id"]]["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                result["executed"].append({"record_id": row["record_id"], "taskId": tid, "title": title, "action": "writeback_done"})
            except Exception as e:
                result["errors"].append({"record_id": row["record_id"], "error": _notify_error_text(e)})
    return result


def sync_once(run=False, limit=0):
    c = cfg()
    token_ok = bool(c["dida"].get("token")) and c["dida"].get("enabled")
    project_ok = bool(c["sync"].get("project_id"))
    dry = (not run) or c["dry_run"] or not token_ok or not project_ok
    rows = feishu_list()
    mapping = _read(MAP_FILE, {})
    writeback = _sync_dida_completions_to_bitable(rows, mapping, run=run)
    plan = []
    blank = []
    active_ids = set()
    for row in rows:
        rid = row["record_id"]
        # 只把处置状态为“有效”的飞书记录保留在滴答；状态“已完成”仍是有效任务。
        if "有效" not in _as_values(row.get(c["fields"]["disposition"])):
            continue
        active_ids.add(rid)
        if not (row.get(c["fields"]["title"]) or "").strip():
            blank.append(rid)
            continue
        h = _hash(row)
        m = mapping.get(rid)
        action = "skip" if m and m.get("hash") == h else ("update" if m else "create")
        plan.append({
            "record_id": rid,
            "title": row.get(c["fields"]["title"]),
            "action": action,
            "task_id": (m or {}).get("taskId"),
            "hash": h,
            "task": build_task(row, (m or {}).get("taskId")),
        })
    # 已物理删除或处置为无效的飞书记录：删除映射对应的滴答任务。
    for rid, mapped in mapping.items():
        if rid not in active_ids and mapped.get("taskId"):
            plan.append({"record_id": rid, "title": "(deleted or inactive)",
                         "action": "delete", "task_id": mapped["taskId"],
                         "hash": None, "task": None})
    executed, errors = [], list(writeback.get("errors") or [])
    exec_plan = plan[:limit] if limit and limit > 0 else plan
    if not dry:
        for item in exec_plan:
            if item["action"] == "skip":
                continue
            try:
                if item["action"] == "delete":
                    tid = item["task_id"]
                    dida_request("DELETE", "/project/%s/task/%s" % (c["sync"]["project_id"], tid))
                    mapping.pop(item["record_id"], None)
                    executed.append({"record_id": item["record_id"], "taskId": tid,
                                     "action": "delete"})
                    continue
                if item["action"] == "create":
                    res = dida_request("POST", "/task", item["task"])
                    tid = res.get("id")
                else:
                    tid = item["task_id"]
                    dida_request("POST", "/task/" + tid, item["task"])
                mapping[item["record_id"]] = {
                    "taskId": tid, "hash": item["hash"],
                    "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
                executed.append({"record_id": item["record_id"], "taskId": tid,
                                 "action": item["action"]})
            except Exception as e:
                errors.append({"record_id": item["record_id"], "error": str(e)[:200]})
        _write(MAP_FILE, mapping)
    return {
        "dry_run": dry,
        "scanned": len(rows),
        "blank_skipped": len(blank),
        "blank_ids": blank[:20],
        "writeback": writeback,
        "counts": {a: sum(1 for x in plan if x["action"] == a) for a in ("create", "update", "delete", "skip")},
        "blockers": [b for b, ok in (("dida.token/enabled", token_ok),
                                     ("sync.project_id", project_ok),
                                     ("config.dry_run=false", not c["dry_run"])) if not ok],
        "plan": plan,
        "executed": executed,
        "errors": errors,
    }


def _notify_error_text(exc):
    import re
    text = str(exc) or type(exc).__name__
    text = re.sub(r"(?i)(access[_-]?token|refresh[_-]?token|client[_-]?secret|app[_-]?secret)(\s*[=:]\s*)[^\s,;]+", r"\1\2[redacted]", text)
    text = re.sub(r"(?i)bearer\s+[^\s,;]+", "Bearer [redacted]", text)
    return text[:180]


def _send_feishu_dm(message):
    import os
    recipient = (os.getenv("FEISHU_NOTIFY_OPEN_ID") or "ou_2f18a355b9d39a19336c9f370eed4664").strip()
    body = {"receive_id": recipient, "msg_type": "text",
            "content": json.dumps({"text": message}, ensure_ascii=False)}
    failures = []
    try:
        _feishu_api("POST", "/im/v1/messages?receive_id_type=open_id", body, token=_feishu_token())
        return {"notified": True, "channel": "tenant_access_token"}
    except Exception as e:
        failures.append("tenant: " + _notify_error_text(e))
    try:
        _feishu_api("POST", "/im/v1/messages?receive_id_type=open_id", body, token=_feishu_user_token())
        return {"notified": True, "channel": "user_access_token"}
    except Exception as e:
        failures.append("user: " + _notify_error_text(e))
    return {"notified": False, "notify_error": "; ".join(failures)}


def notify_feishu_success(result, run_url="", force=False):
    """Send a best-effort Feishu DM after a clean sync; notification errors never fail sync."""
    stage1 = result.get("tasks_to_bitable") or {}
    stage1b = result.get("boards_to_bitable") or {}
    stage2 = result.get("bitable_to_dida") or {}
    stages = [stage1, stage1b, stage2]
    errors = [e for stage in stages for e in (stage.get("errors") or [])]
    if errors:
        return {"notified": False, "reason": "sync_errors"}
    wb_exec = len(((stage2.get("writeback") or {}).get("executed") or []))
    executed_count = sum(len(stage.get("executed") or []) for stage in stages) + wb_exec
    if executed_count == 0 and not force:
        return {"notified": False, "reason": "no_changes"}

    count1 = stage1.get("counts") or {}
    count1b = stage1b.get("counts") or {}
    count2 = stage2.get("counts") or {}
    lines = [
        "✅ 飞书工作台同步完成",
        "飞书任务 → 个人工作台：扫描 %s 条，新增 %s / 更新 %s / 跳过 %s" % (
            stage1.get("scanned", 0), count1.get("create", 0), count1.get("update", 0), count1.get("skip", 0)),
    ]
    if stage1b and not stage1b.get("skipped_stage"):
        lines.append("项目看板 → 个人工作台：扫描 %s 条，新增 %s / 更新 %s / 归档 %s / 跳过 %s" % (
            stage1b.get("scanned", 0), count1b.get("create", 0), count1b.get("update", 0),
            count1b.get("archive", 0), count1b.get("skip", 0)))
    plans = {item.get("guid"): item for item in (stage1.get("plan") or []) if item.get("guid")}
    titles = []
    for item in stage1.get("executed") or []:
        if item.get("action") not in ("create", "update"):
            continue
        planned = plans.get(item.get("guid")) or {}
        title = str(planned.get("title") or "").replace("\r", " ").replace("\n", " ").strip()
        if title and title not in titles:
            titles.append(title)
        if len(titles) >= 8:
            break
    board_plans = {item.get("key"): item for item in (stage1b.get("plan") or []) if item.get("key")}
    for item in stage1b.get("executed") or []:
        if item.get("action") not in ("create", "update", "archive"):
            continue
        planned = board_plans.get(item.get("key")) or {}
        title = str(planned.get("title") or "").replace("\r", " ").replace("\n", " ").strip()
        if title and title not in titles:
            titles.append(title)
        if len(titles) >= 10:
            break
    if titles:
        lines.extend("- " + title for title in titles)
    if wb_exec > 0:
        lines.append("滴答已完成 → 回写多维表格：%d 条" % wb_exec)
        for item in (stage2.get("writeback") or {}).get("executed") or []:
            if item.get("title"):
                lines.append("- [已完成] " + str(item["title"]).strip())
    lines.append("个人工作台 → 滴答清单：扫描 %s 条，新增 %s / 更新 %s / 删除 %s / 跳过 %s" % (
        stage2.get("scanned", 0), count2.get("create", 0), count2.get("update", 0),
        count2.get("delete", 0), count2.get("skip", 0)))
    if run_url:
        lines.append("运行记录：" + str(run_url).strip())
    return _send_feishu_dm("\n".join(lines))


def notify_feishu_failure(result=None, error_text="", run_url=""):
    """同步出现异常或接口报错时发送飞书私聊告警（走 tenant_access_token，不受个人 token 失效影响）。"""
    result = result or {}
    err_lines = []
    if error_text:
        err_lines.append("运行时异常：" + _notify_error_text(error_text))
    for label, key in (
        ("阶段 1A（飞书任务→个人工作台）", "tasks_to_bitable"),
        ("阶段 1B（项目看板→个人工作台）", "boards_to_bitable"),
        ("阶段 2（个人工作台↔滴答）", "bitable_to_dida"),
    ):
        st = result.get(key) or {}
        for b in st.get("blockers") or []:
            err_lines.append("%s 阻塞：%s" % (label, b))
        for e in (st.get("errors") or [])[:5]:
            k = e.get("record_id") or e.get("guid") or "unknown"
            err_lines.append("%s [%s]：%s" % (label, k, _notify_error_text(e.get("error", ""))))
    if not err_lines:
        return {"notified": False, "reason": "no_errors"}

    joined = "\n".join(err_lines)
    hints = []
    low = joined.lower()
    if "401" in low or "dida" in low:
        hints.append("滴答 Token 过期：本机运行 python oauth.py auth 后更新 GitHub Secret DIDA_TOKEN")
    if "refresh_token" in low or "user_access_token" in low or "20003" in low or "20004" in low:
        hints.append("飞书用户态令牌失效：本机运行 python feishu_oauth.py auth 后更新 Secret FEISHU_USER_REFRESH_TOKEN")

    lines = ["⚠️ 飞书-滴答同步异常告警"] + ["- " + x for x in err_lines[:8]]
    if hints:
        lines.append("排查建议：")
        lines.extend("• " + h for h in hints)
    if run_url:
        lines.append("运行日志：" + str(run_url).strip())
    return _send_feishu_dm("\n".join(lines))


def build_daily_digest():
    """生成工作日 10:00 飞书私聊简报：逾期/今日到期、蓝凌项目、PRD 进展与卡点、日常待办统计。"""
    import datetime
    c = cfg()
    f = c["fields"]
    rows = feishu_list()
    tz = datetime.timezone(datetime.timedelta(hours=8))
    now = datetime.datetime.now(tz)
    today = now.date()
    week_ago = now - datetime.timedelta(days=7)
    boards = c.get("project_boards") or []
    board_by_type = {b["record_type"]: b for b in boards}

    overdue, due_today, prds, board_items = [], [], [], []
    todo_cnt = doing_cnt = done_week_cnt = 0
    done_durations = []

    for row in rows:
        if "有效" not in _as_values(row.get(f["disposition"])):
            continue
        title = (row.get(f["title"]) or "").strip()
        if not title:
            continue
        rtypes = _as_values(row.get(f["record_type"]))
        status_vals = _as_values(row.get(f["status"]))
        is_done = "已完成" in status_vals
        is_prd = "PRD 管理" in rtypes
        matched_board = next((board_by_type[rt] for rt in rtypes if rt in board_by_type), None)

        if is_prd:
            stage = (_as_values(row.get(f["prd_stage"])) or ["未填"])[0]
            if stage != "已归档":
                code = str(row.get(f["prd_code"]) or "").strip()
                prog = str(row.get(f["prd_progress"]) or "").strip()
                doubt = (_as_values(row.get(f["prd_doubt"])) or [""])[0]
                prds.append({"code": code, "title": title, "stage": stage, "prog": prog, "doubt": doubt})
        elif matched_board:
            if not is_done:
                first_line = str(row.get(f["content"]) or "").splitlines()[0] if row.get(f["content"]) else ""
                pri = (_as_values(row.get(f["priority"])) or [""])[0]
                is_blocked = "🔴" in first_line
                board_items.append({
                    "prefix": matched_board["title_prefix"],
                    "title": title,
                    "summary": first_line.replace("📌 ", "").strip(),
                    "priority": pri,
                    "blocked": is_blocked,
                })
        else:
            if is_done:
                comp_ms = _parse_task_time_ms(row.get(f["completed_at"]))
                if comp_ms and datetime.datetime.fromtimestamp(comp_ms / 1000, tz) >= week_ago:
                    done_week_cnt += 1
                    crt_ms = _parse_task_time_ms(row.get(f["created_at"]))
                    if crt_ms and comp_ms >= crt_ms:
                        done_durations.append((comp_ms - crt_ms) / 86400000.0)
            elif "进行中" in status_vals:
                doing_cnt += 1
            else:
                todo_cnt += 1

        if not is_done and row.get(f["due"]):
            due_ms = _parse_task_time_ms(row.get(f["due"]))
            if due_ms:
                due_date = datetime.datetime.fromtimestamp(due_ms / 1000, tz).date()
                prefix = "[PRD] " if is_prd else (matched_board["title_prefix"] if matched_board else "")
                if due_date < today:
                    overdue.append(((today - due_date).days, prefix + title))
                elif due_date == today:
                    due_today.append(prefix + title)

    overdue.sort(key=lambda x: -x[0])
    board_items.sort(key=lambda x: (0 if x["blocked"] else 1, 0 if x["priority"] == "高优先级" else 1))
    lines = ["☀️ 工作日待办、蓝凌项目与 PRD 晨报（%s）" % today.strftime("%Y-%m-%d")]

    if overdue or due_today:
        lines.append("\n🔴 逾期 / 今日到期（共 %d 项）：" % (len(overdue) + len(due_today)))
        for days, t in overdue[:6]:
            lines.append("- [逾期 %d 天] %s" % (days, t))
        for t in due_today[:6]:
            lines.append("- [今日到期] %s" % t)
    else:
        lines.append("\n🟢 逾期 / 今日到期：无")

    if board_items:
        blocked_cnt = sum(1 for x in board_items if x["blocked"])
        lines.append("\n🔷 外部协同项目推进中（共 %d 项%s）：" % (
            len(board_items), ("，🔴阻塞 %d" % blocked_cnt) if blocked_cnt else ""
        ))
        for b in board_items[:8]:
            lines.append("- %s%s｜%s" % (b["prefix"], b["title"], b["summary"][:60]))

    lines.append("\n📘 PRD 推进中（%d 项）：" % len(prds))
    if prds:
        for p in prds[:10]:
            head = ("%s %s" % (p["code"], p["title"])).strip()
            tail = "%s%s" % (p["stage"], (" %s%%" % p["prog"]) if p["prog"] != "" else "")
            if p["doubt"] == "待确认":
                tail += " · ⚠️待确认"
            lines.append("- %s｜%s" % (head, tail))
    else:
        lines.append("- 暂无进行中 PRD")

    avg_txt = "，平均耗时 %.1f 天" % (sum(done_durations) / len(done_durations)) if done_durations else ""
    lines.append("\n📋 日常待办：待办 %d · 进行中 %d · 近 7 天完成 %d%s" % (todo_cnt, doing_cnt, done_week_cnt, avg_txt))
    lines.append("工作台：" + c["base_url"])
    return {
        "date": today.isoformat(),
        "overdue_count": len(overdue),
        "due_today_count": len(due_today),
        "board_count": len(board_items),
        "prd_count": len(prds),
        "todo_count": todo_cnt,
        "doing_count": doing_cnt,
        "done_week_count": done_week_cnt,
        "message": "\n".join(lines),
    }


def notify_feishu_digest(dry=False):
    digest = build_daily_digest()
    if dry:
        return {"dry_run": True, "digest": digest, "notification": {"notified": False, "reason": "dry_run"}}
    notify_res = _send_feishu_dm(digest["message"])
    return {"dry_run": False, "digest": digest, "notification": notify_res}


def status():
    c = cfg()
    return {
        "base": c["base_url"], "table": c["table_name"], "table_id": c["table_id"],
        "dry_run": c["dry_run"], "port": c["port"],
        "lark_cli": bool(shutil.which("lark-cli")),
        "dida_token": bool(c["dida"].get("token")),
        "dida_enabled": c["dida"].get("enabled"),
        "project_id": c["sync"].get("project_id") or "(empty)",
        "mapping_count": len(_read(MAP_FILE, {})),
    }

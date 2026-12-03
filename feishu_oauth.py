#!/usr/bin/env python3
# status: candidate | 飞书用户态 OAuth2 授权与 refresh_token 滚动刷新工具
"""飞书用户态 OAuth2 授权脚本（供飞书任务同步到多维表格使用）。

用法：
  python feishu_oauth.py auth     # 打开浏览器完成飞书用户授权，保存 refresh_token 到本地 config.json
  python feishu_oauth.py refresh  # 使用 refresh_token 换取新的 access_token 与 refresh_token
  python feishu_oauth.py status   # 查看当前飞书用户态授权配置（不打印凭据明文）
"""
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CFG = ROOT / "config.json"

AUTHORIZE_URL = "https://accounts.feishu.cn/open-apis/authen/v1/authorize"
TOKEN_URL = "https://open.feishu.cn/open-apis/authen/v2/oauth/token"
DEFAULT_REDIRECT_URI = "http://localhost:38001/callback"
DEFAULT_SCOPE = "task:task:read task:comment:read offline_access"
TIMEOUT = 600


def _load_cfg():
    if not CFG.exists():
        return {}
    return json.loads(CFG.read_text(encoding="utf-8"))


def _save_cfg(data):
    CFG.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _json_post(url, payload):
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=raw,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError("飞书 OAuth HTTP %s: %s" % (e.code, detail)) from e


def _get_app_creds(local_cfg):
    f = local_cfg.get("feishu") or {}
    app_id = (os.getenv("FEISHU_APP_ID") or f.get("app_id") or "").strip()
    app_secret = (os.getenv("FEISHU_APP_SECRET") or f.get("app_secret") or "").strip()
    return app_id, app_secret


def refresh_feishu_user_token(app_id, app_secret, refresh_token, out_file=None):
    """使用 refresh_token 换取新的 user_access_token 与滚动 refresh_token。"""
    if not (app_id and app_secret and refresh_token):
        raise RuntimeError("缺少 FEISHU_APP_ID / FEISHU_APP_SECRET / FEISHU_USER_REFRESH_TOKEN")
    res = _json_post(TOKEN_URL, {
        "grant_type": "refresh_token",
        "client_id": app_id,
        "client_secret": app_secret,
        "refresh_token": refresh_token.strip(),
    })
    if res.get("code") not in (None, 0):
        raise RuntimeError("飞书刷新用户令牌失败 code=%s: %s" % (res.get("code"), res.get("error_description") or res.get("msg") or res))
    access_token = (res.get("access_token") or "").strip()
    new_refresh = (res.get("refresh_token") or "").strip()
    if not access_token:
        raise RuntimeError("飞书刷新用户令牌未返回 access_token")
    if new_refresh and out_file:
        out_path = Path(out_file)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(new_refresh, encoding="utf-8")
    return {
        "access_token": access_token,
        "refresh_token": new_refresh,
        "expires_in": int(res.get("expires_in") or 7200),
        "refresh_token_expires_in": int(res.get("refresh_token_expires_in") or 2592000),
    }


class _CallbackHandler(BaseHTTPRequestHandler):
    code = None
    state = None
    error = None

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/callback":
            self.send_error(404)
            return
        q = urllib.parse.parse_qs(parsed.query)
        _CallbackHandler.code = (q.get("code") or [None])[0]
        _CallbackHandler.state = (q.get("state") or [None])[0]
        _CallbackHandler.error = (q.get("error") or [None])[0]
        body = "<!doctype html><meta charset=utf-8><body>飞书用户授权已完成，可关闭此页面并返回终端。</body>"
        raw = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


def cmd_auth():
    cfg = _load_cfg()
    app_id, app_secret = _get_app_creds(cfg)
    f = cfg.setdefault("feishu", {})
    redirect_uri = (f.get("user_redirect_uri") or DEFAULT_REDIRECT_URI).strip()
    scope = (f.get("task_scope") or DEFAULT_SCOPE).strip()
    if "task:comment:read" not in scope.split():
        scope = (scope + " task:comment:read").strip()
    if not (app_id and app_secret):
        print("缺少飞书应用凭据：请设置环境变量 FEISHU_APP_ID / FEISHU_APP_SECRET，或写入 config.json 的 feishu 段。")
        return 1

    state = secrets.token_urlsafe(16)
    auth_url = AUTHORIZE_URL + "?" + urllib.parse.urlencode({
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "state": state,
    })
    port = urllib.parse.urlparse(redirect_uri).port or 38001
    _CallbackHandler.code = None
    _CallbackHandler.state = None
    _CallbackHandler.error = None
    srv = HTTPServer(("127.0.0.1", port), _CallbackHandler)
    srv.timeout = 3

    print("请在飞书开放平台应用「安全设置 -> 重定向 URL」中登记：%s" % redirect_uri)
    print("如浏览器未自动打开，请手动复制访问：\n%s\n" % auth_url)
    try:
        webbrowser.open(auth_url)
    except Exception:
        pass
    print("等待飞书授权回调（最长 %d 秒）..." % TIMEOUT)
    deadline = time.time() + TIMEOUT
    try:
        while time.time() < deadline and not (_CallbackHandler.code or _CallbackHandler.error):
            srv.handle_request()
    finally:
        srv.server_close()

    if _CallbackHandler.error:
        print("授权失败：%s" % _CallbackHandler.error)
        return 1
    if not _CallbackHandler.code:
        print("等待授权超时，请重新执行：python feishu_oauth.py auth")
        return 1
    if _CallbackHandler.state != state:
        print("state 校验失败，已中止。")
        return 1

    res = _json_post(TOKEN_URL, {
        "grant_type": "authorization_code",
        "client_id": app_id,
        "client_secret": app_secret,
        "code": _CallbackHandler.code,
        "redirect_uri": redirect_uri,
    })
    if res.get("code") not in (None, 0) or not res.get("access_token"):
        print("换取令牌失败：%s" % json.dumps(res, ensure_ascii=False))
        return 1

    f["app_id"] = app_id
    f["app_secret"] = app_secret
    f["user_redirect_uri"] = redirect_uri
    f["task_scope"] = scope
    f["user_access_token"] = res["access_token"]
    f["user_refresh_token"] = res.get("refresh_token") or ""
    f["user_token_obtained_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _save_cfg(cfg)
    print("飞书用户授权成功！已保存到本地 config.json。")
    print("has_refresh_token: %s" % bool(f["user_refresh_token"]))
    print("下一步：请将 config.json 中的 feishu.user_refresh_token 写入 GitHub Secret `FEISHU_USER_REFRESH_TOKEN`。")
    return 0


def cmd_refresh():
    cfg = _load_cfg()
    app_id, app_secret = _get_app_creds(cfg)
    f = cfg.setdefault("feishu", {})
    rt = (os.getenv("FEISHU_USER_REFRESH_TOKEN") or f.get("user_refresh_token") or "").strip()
    out_file = os.getenv("FEISHU_REFRESH_TOKEN_OUT")
    data = refresh_feishu_user_token(app_id, app_secret, rt, out_file=out_file)
    if CFG.exists():
        f["user_access_token"] = data["access_token"]
        if data["refresh_token"]:
            f["user_refresh_token"] = data["refresh_token"]
        f["user_token_obtained_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _save_cfg(cfg)
    print("刷新成功：expires_in=%ds, rotated_refresh_token=%s" % (data["expires_in"], bool(data["refresh_token"])))
    return 0


def cmd_status():
    cfg = _load_cfg()
    f = cfg.get("feishu") or {}
    app_id, app_secret = _get_app_creds(cfg)
    print("app_id            : %s" % (app_id or "(empty)"))
    print("app_secret        : %s" % ("(set)" if app_secret else "(empty)"))
    print("user_access_token : %s" % ("(set)" if (os.getenv("FEISHU_USER_ACCESS_TOKEN") or f.get("user_access_token")) else "(empty)"))
    print("user_refresh_token: %s" % ("(set)" if (os.getenv("FEISHU_USER_REFRESH_TOKEN") or f.get("user_refresh_token")) else "(empty)"))
    print("redirect_uri      : %s" % (f.get("user_redirect_uri") or DEFAULT_REDIRECT_URI))
    print("obtained_at       : %s" % (f.get("user_token_obtained_at") or "(never)"))
    return 0


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "auth":
        return cmd_auth()
    if cmd == "refresh":
        return cmd_refresh()
    if cmd == "status":
        return cmd_status()
    print("用法：python feishu_oauth.py [auth|refresh|status]")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

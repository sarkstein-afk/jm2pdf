#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""JM -> PDF 下载站：服务器只做解析/封面预览，下载在用户本机完成。

同一份代码两种用法：
  * 服务器（公网）：解析 JM 号信息并只抓一张封面用于预览，真正的下载交给用户电脑上的本地下载器。
  * 本地（127.0.0.1:8765）：完整下载 / 打包 / 交付 PDF；支持 ?jm=<号>&auto=1 一键下载。

环境变量：
  PORT / HOST / BASE_DIR / MAX_JOBS
  URL_PREFIX   反向代理挂载路径，例如 /jm2pdf（本地留空）
  SECRET_KEY   会话签名密钥
  AUTH_USER / AUTH_PASS   兼容旧版单账号（可选）
  ALLOW_REGISTER = 1 时开放注册，REGISTER_CODE 为邀请码（可选）
命令行：python app.py adduser <用户名> [密码] | deluser <用户名> | listusers
"""
import base64
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import quote

import img2pdf
import jmcomic
from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
)
from PIL import Image
from werkzeug.security import check_password_hash, generate_password_hash

BASE = Path(os.environ.get("BASE_DIR", Path(__file__).resolve().parent)).resolve()
OUT_DIR = BASE / "output"
WORK_DIR = BASE / "work"
OUT_DIR.mkdir(parents=True, exist_ok=True)
WORK_DIR.mkdir(parents=True, exist_ok=True)

IMAGE_EXTS = {".webp", ".jpg", ".jpeg", ".png", ".gif", ".bmp"}
JM_ID_RE = re.compile(r"^\d{4,12}$")
MAX_JOBS = int(os.environ.get("MAX_JOBS", "2"))

AUTH_USER = os.environ.get("AUTH_USER", "")
AUTH_PASS = os.environ.get("AUTH_PASS", "")
ALLOW_REGISTER = os.environ.get("ALLOW_REGISTER", "") in ("1", "true", "yes", "on")
REGISTER_CODE = os.environ.get("REGISTER_CODE", "")
PREVIEW_ONLY = os.environ.get("PREVIEW_ONLY", "") in ("1", "true", "yes", "on")
SECRET_KEY = os.environ.get("SECRET_KEY", "")
PUBLIC_PREFIX = os.environ.get("URL_PREFIX", "").rstrip("/")
USERS_FILE = BASE / "users.json"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{2,24}$")
PUBLIC_PATHS = ("/healthz", "/login", "/register", "/logout", "/favicon.ico")

app = Flask(__name__)
app.config["JSON_AS_ASCII"] = False
app.config["SESSION_COOKIE_NAME"] = "jm2pdf_session"
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.secret_key = SECRET_KEY or ("jm2pdf-dev-" + os.urandom(16).hex())

JOBS = {}
JOBS_LOCK = threading.Lock()
SEM = threading.Semaphore(MAX_JOBS)
PREVIEW_LOCKS = {}
PREVIEW_LOCKS_GUARD = threading.Lock()


# ---------------------------------------------------------------- 账号 / 鉴权

def load_users():
    if USERS_FILE.exists():
        try:
            data = json.loads(USERS_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception as exc:  # noqa: BLE001
            print(f"users.json unreadable: {exc}", flush=True)
    return {}


def save_users(users):
    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = USERS_FILE.with_suffix(".part")
    tmp.write_text(json.dumps(users, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, USERS_FILE)
    try:
        os.chmod(USERS_FILE, 0o600)
    except OSError:
        pass
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        try:
            shutil.chown(USERS_FILE, "www-data", "www-data")
        except Exception:  # noqa: BLE001
            pass


def auth_enabled():
    return bool(load_users()) or bool(AUTH_USER and AUTH_PASS) or ALLOW_REGISTER


def check_credentials(user, pwd):
    if not user or not pwd:
        return False
    users = load_users()
    if user in users and check_password_hash(users[user], pwd):
        return True
    if AUTH_USER and AUTH_PASS and user == AUTH_USER and pwd == AUTH_PASS:
        return True
    return False


def _goto(path):
    """带公共挂载前缀的站内跳转（反代下 Flask 不知道 /jm2pdf 前缀）。"""
    return redirect(PUBLIC_PREFIX + path)


def _clean_next(nxt):
    nxt = nxt or "/"
    if not nxt.startswith("/") or nxt.startswith("//"):
        return "/"
    return nxt


@app.before_request
def _auth_guard():
    if request.path in PUBLIC_PATHS:
        return None
    if not auth_enabled():
        return None
    header = request.headers.get("Authorization", "")
    if header.startswith("Basic "):
        try:
            user, _, pwd = base64.b64decode(header[6:]).decode("utf-8").partition(":")
            if check_credentials(user, pwd):
                return None
        except Exception:  # noqa: BLE001
            pass
    user = session.get("user")
    if user and (user in load_users() or (AUTH_USER and user == AUTH_USER)):
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "未登录"}), 401
    nxt = request.path if not request.query_string else request.path + "?" + request.query_string.decode("utf-8", "replace")
    return _goto("/login?next=" + quote(nxt))


@app.route("/login", methods=["GET", "POST"])
def login():
    if not auth_enabled():
        return _goto("/")
    nxt = _clean_next(request.values.get("next"))
    username = ""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        pwd = request.form.get("password", "")
        if check_credentials(username, pwd):
            session["user"] = username
            return _goto(nxt)
        return (
            render_template("login.html", mode="login", error="用户名或密码不对", next=nxt,
                            allow_register=ALLOW_REGISTER, username=username, code_required=False),
            401,
        )
    return render_template("login.html", mode="login", next=nxt, allow_register=ALLOW_REGISTER,
                           username=username, code_required=False)


@app.route("/register", methods=["GET", "POST"])
def register():
    if not ALLOW_REGISTER:
        return Response("未开放注册\n", 404, mimetype="text/plain; charset=utf-8")
    error = ""
    username = ""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        pwd = request.form.get("password", "")
        pwd2 = request.form.get("password2", "")
        code = request.form.get("code", "").strip()
        users = load_users()
        if not USERNAME_RE.match(username):
            error = "用户名需为 2~24 位字母、数字或下划线"
        elif len(pwd) < 6:
            error = "密码至少 6 位"
        elif pwd != pwd2:
            error = "两次输入的密码不一致"
        elif REGISTER_CODE and code != REGISTER_CODE:
            error = "邀请码不对"
        elif username in users or username == AUTH_USER:
            error = "用户名已存在"
        else:
            users[username] = generate_password_hash(pwd)
            save_users(users)
            session["user"] = username
            return _goto("/")
        return (render_template("login.html", mode="register", error=error, username=username,
                                allow_register=True, next="/", code_required=bool(REGISTER_CODE)), 400)
    return render_template("login.html", mode="register", error=error, username=username,
                           allow_register=True, next="/", code_required=bool(REGISTER_CODE))


@app.get("/logout")
def logout():
    session.clear()
    return _goto("/login")


# ---------------------------------------------------------------- 路径与图片

def _out_paths(jm_id):
    d = OUT_DIR / jm_id
    return d, d / f"JM{jm_id}.pdf", d / f"JM{jm_id}.zip", d / "meta.json"


def _cover_path(jm_id):
    return OUT_DIR / jm_id / "cover.jpg"


def _load_meta(jm_id):
    _, _, _, meta = _out_paths(jm_id)
    if meta.exists():
        try:
            return json.loads(meta.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None
    return None


def _merge_meta(jm_id, info):
    _, _, _, meta_path = _out_paths(jm_id)
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    old = _load_meta(jm_id) or {}
    old.update(info)
    tmp = meta_path.with_suffix(".part")
    tmp.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(meta_path)
    return old


def _flatten(im):
    """把任意模式图片转成白底 RGB（GIF 取第一帧）。"""
    im.seek(0)
    if im.mode in ("RGBA", "LA", "P"):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return im.convert("RGB")


def save_cover(source, out_path):
    """source 可以是路径或二进制流；缩成小封面存入 out_path。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as im:
        rgb = _flatten(im)
    rgb.thumbnail((360, 520), Image.Resampling.LANCZOS)
    tmp = out_path.with_suffix(".part")
    rgb.save(tmp, "JPEG", quality=80, optimize=True)
    tmp.replace(out_path)


def _jpg_bytes(path):
    with Image.open(path) as im:
        out = _flatten(im)
        buf = io.BytesIO()
        out.save(buf, "JPEG", quality=90, optimize=True)
        return buf.getvalue()


def _count_images(work):
    if not work.exists():
        return 0
    return sum(1 for p in work.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTS)


def _collect_images(work):
    files = [p for p in work.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTS]
    return sorted(files, key=lambda p: str(p).lower())


def build_pdf(images, pdf_path):
    pages = [_jpg_bytes(p) for p in images]
    pdf_bytes = img2pdf.convert(pages)
    tmp = pdf_path.with_suffix(".part")
    tmp.write_bytes(pdf_bytes)
    tmp.replace(pdf_path)


def build_zip(images, zip_path):
    tmp = zip_path.with_suffix(".part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
        for p in images:
            z.write(p, p.name)
    tmp.replace(zip_path)


# ---------------------------------------------------------------- 解析（只抓封面）

_CLIENT = None
_CLIENT_LOCK = threading.Lock()


def _get_client():
    global _CLIENT
    if _CLIENT is None:
        with _CLIENT_LOCK:
            if _CLIENT is None:
                _CLIENT = jmcomic.JmOption.default().new_jm_client()
    return _CLIENT


def _preview_lock(jm_id):
    with PREVIEW_LOCKS_GUARD:
        return PREVIEW_LOCKS.setdefault(jm_id, threading.Lock())


def fetch_preview(jm_id):
    """解析作品信息并只下载第一页作为封面。"""
    client = _get_client()
    album = client.get_album_detail(jm_id)
    info = {
        "jm_id": jm_id,
        "title": getattr(album, "name", "") or "",
        "pages": int(getattr(album, "page_count", 0) or 0),
        "tags": list(getattr(album, "tags", []) or []),
    }
    _merge_meta(jm_id, info)
    try:
        photo = album[0]
        if getattr(photo, "page_arr", None) is None:
            photo = client.get_photo_detail(photo.photo_id)
        img = photo[0]
        tmp = WORK_DIR / (jm_id + ".cover.webp")
        if tmp.exists():
            tmp.unlink()
        try:
            client.download_image(img.download_url, str(tmp), scramble_id=img.scramble_id)
            save_cover(tmp, _cover_path(jm_id))
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
    except Exception as exc:  # noqa: BLE001
        print(f"[{jm_id}] cover fetch failed: {exc}", flush=True)
    _merge_meta(jm_id, {"fetched_at": time.time()})
    return _load_meta(jm_id) or info


def _preview_payload(jm_id, meta, cached=False):
    cover = _cover_path(jm_id)
    ver = int(meta.get("fetched_at") or meta.get("finished_at") or 0)
    return {
        "jm_id": jm_id,
        "title": meta.get("title", ""),
        "pages": meta.get("pages", 0),
        "tags": meta.get("tags", []),
        "has_cover": cover.exists(),
        "cover_url": f"api/cover/{jm_id}?v={ver}",
        "cached": cached,
    }


# ---------------------------------------------------------------- 任务（整本下载 + 打包）

def run_job(jm_id):
    job = JOBS[jm_id]
    work = WORK_DIR / jm_id
    try:
        with SEM:
            job["status"] = "fetching"
            job["message"] = "解析作品信息…"
            if work.exists():
                shutil.rmtree(work, ignore_errors=True)
            work.mkdir(parents=True, exist_ok=True)

            opt = jmcomic.JmOption.default()
            opt.dir_rule.base_dir = str(work)
            client = opt.new_jm_client()
            album = client.get_album_detail(jm_id)
            job["title"] = getattr(album, "name", "") or ""
            job["pages"] = int(getattr(album, "page_count", 0) or 0)
            job["tags"] = list(getattr(album, "tags", []) or [])
            job["status"] = "downloading"
            job["message"] = "下载图片中…"

            jmcomic.download_album(jm_id, option=opt)

            images = _collect_images(work)
            if not images:
                raise RuntimeError("没有下载到任何图片（JM 号可能无效，或站点暂时不可用）")

            job["status"] = "packing"
            job["message"] = "打包 PDF / ZIP…"
            out_dir, pdf_path, zip_path, meta_path = _out_paths(jm_id)
            out_dir.mkdir(parents=True, exist_ok=True)
            job["pages"] = max(job["pages"], len(images))

            build_pdf(images, pdf_path)
            build_zip(images, zip_path)
            try:
                save_cover(images[0], _cover_path(jm_id))
            except Exception as exc:  # noqa: BLE001
                print(f"[{jm_id}] cover failed: {exc}", flush=True)

            _merge_meta(jm_id, {
                "jm_id": jm_id,
                "title": job["title"],
                "pages": job["pages"],
                "tags": job.get("tags", []),
                "pdf_bytes": pdf_path.stat().st_size,
                "zip_bytes": zip_path.stat().st_size,
                "finished_at": time.time(),
            })

            job["status"] = "done"
            job["message"] = "完成"
            job["has_pdf"] = True
            job["has_zip"] = True
            job["has_cover"] = _cover_path(jm_id).exists()
            job["finished"] = time.time()
            shutil.rmtree(work, ignore_errors=True)
    except Exception as exc:  # noqa: BLE001
        job["status"] = "error"
        job["error"] = f"{type(exc).__name__}: {exc}"[:600]
        job["message"] = "下载失败"
        job["finished"] = time.time()
        print(f"[{jm_id}] FAILED: {job['error']}", flush=True)


def _job_payload(jm_id, job=None):
    if job is None:
        job = JOBS.get(jm_id)
    if job is None:
        meta = _load_meta(jm_id)
        if meta:
            _, pdf_path, zip_path, _ = _out_paths(jm_id)
            if not pdf_path.exists():
                return None  # 只有预览缓存，不算任务
            return {
                "jm_id": jm_id,
                "status": "done",
                "title": meta.get("title", ""),
                "tags": meta.get("tags", []),
                "pages": meta.get("pages", 0),
                "done_pages": meta.get("pages", 0),
                "has_pdf": True,
                "has_zip": zip_path.exists(),
                "has_cover": _cover_path(jm_id).exists(),
                "message": "完成",
                "error": "",
                "created": meta.get("finished_at", 0),
                "finished": meta.get("finished_at"),
            }
        return None
    data = dict(job)
    if data["status"] == "downloading":
        data["done_pages"] = _count_images(WORK_DIR / jm_id)
    else:
        data["done_pages"] = data.get("done_pages", 0)
        if data["status"] == "done":
            data["done_pages"] = data.get("pages", 0)
            data["has_cover"] = _cover_path(jm_id).exists()
    return data


def _job_from_meta(jm_id, meta):
    return {
        "jm_id": jm_id,
        "status": "done",
        "title": meta.get("title", ""),
        "tags": meta.get("tags", []),
        "pages": meta.get("pages", 0),
        "done_pages": meta.get("pages", 0),
        "message": "完成",
        "error": "",
        "has_pdf": True,
        "has_zip": True,
        "has_cover": _cover_path(jm_id).exists(),
        "created": meta.get("finished_at", 0),
        "finished": meta.get("finished_at"),
    }


# ---------------------------------------------------------------- 路由

@app.route("/healthz", methods=["GET", "OPTIONS"])
def healthz():
    if request.method == "OPTIONS":
        return ("", 204)
    return Response("ok", mimetype="text/plain")


@app.after_request
def _health_cors(resp):
    if request.path == "/healthz":
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Private-Network"] = "true"
        resp.headers["Access-Control-Allow-Headers"] = "*"
    return resp


@app.get("/")
def index():
    return render_template(
        "index.html",
        current_user=session.get("user"),
        local_mode=not auth_enabled(),
        preview_only=PREVIEW_ONLY,
    )


@app.get("/api/preview/<jm_id>")
def api_preview(jm_id):
    if not JM_ID_RE.match(jm_id):
        return jsonify({"error": "JM 号必须是 4~12 位数字"}), 400
    meta = _load_meta(jm_id)
    if meta and _cover_path(jm_id).exists():
        return jsonify(_preview_payload(jm_id, meta, cached=True))
    lock = _preview_lock(jm_id)
    lock.acquire()
    try:
        meta = _load_meta(jm_id)
        if meta and _cover_path(jm_id).exists():
            return jsonify(_preview_payload(jm_id, meta, cached=True))
        try:
            meta = fetch_preview(jm_id)
        except Exception as exc:  # noqa: BLE001
            msg = f"{type(exc).__name__}: {exc}"[:300]
            return jsonify({"error": "解析失败：" + msg}), 502
    finally:
        lock.release()
    return jsonify(_preview_payload(jm_id, meta, cached=False))


@app.post("/api/jobs")
def create_job():
    if PREVIEW_ONLY:
        return jsonify({"error": "公网站点只做封面预览，整本下载请用本地下载器"}), 403
    body = request.get_json(silent=True) or {}
    jm_id = str(body.get("jm_id", "")).strip()
    if not JM_ID_RE.match(jm_id):
        return jsonify({"error": "JM 号必须是 4~12 位数字"}), 400

    with JOBS_LOCK:
        existing = JOBS.get(jm_id)
        if existing and existing["status"] in ("queued", "fetching", "downloading", "packing"):
            return jsonify(_job_payload(jm_id, existing)), 202

        _, pdf_path, _, _ = _out_paths(jm_id)
        if pdf_path.exists():
            meta = _load_meta(jm_id) or {}
            JOBS.setdefault(jm_id, _job_from_meta(jm_id, meta))
            return jsonify(_job_payload(jm_id, JOBS[jm_id])), 200

        job = {
            "jm_id": jm_id,
            "status": "queued",
            "title": "",
            "tags": [],
            "pages": 0,
            "done_pages": 0,
            "message": "排队中…",
            "error": "",
            "has_pdf": False,
            "has_zip": False,
            "created": time.time(),
            "finished": None,
        }
        JOBS[jm_id] = job

    threading.Thread(target=run_job, args=(jm_id,), daemon=True).start()
    return jsonify(_job_payload(jm_id, job)), 202


@app.get("/api/jobs/<jm_id>")
def get_job(jm_id):
    if PREVIEW_ONLY:
        return jsonify({"error": "公网站点只做封面预览"}), 404
    payload = _job_payload(jm_id)
    if payload is None:
        return jsonify({"error": "还没有这个任务"}), 404
    return jsonify(payload)


@app.get("/api/jobs")
def list_jobs():
    if PREVIEW_ONLY:
        return jsonify([])
    ids = set(JOBS.keys())
    if OUT_DIR.exists():
        for d in OUT_DIR.iterdir():
            if d.is_dir() and JM_ID_RE.match(d.name):
                ids.add(d.name)
    items = []
    for jm_id in ids:
        payload = _job_payload(jm_id)
        if payload:
            items.append(payload)
    items.sort(key=lambda x: x.get("created", 0) or 0, reverse=True)
    return jsonify(items)


@app.get("/api/cover/<jm_id>")
def cover(jm_id):
    if not JM_ID_RE.match(jm_id):
        return jsonify({"error": "bad request"}), 400
    path = _cover_path(jm_id)
    if not path.exists():
        # 旧产物（只有 PDF/ZIP）兜底：从 ZIP 里取第一张图做封面
        _, _, zip_path, _ = _out_paths(jm_id)
        if zip_path.exists():
            try:
                with zipfile.ZipFile(zip_path) as z:
                    names = sorted(
                        n for n in z.namelist() if os.path.splitext(n)[1].lower() in IMAGE_EXTS
                    )
                    if names:
                        with z.open(names[0]) as fh:
                            save_cover(fh, path)
            except Exception as exc:  # noqa: BLE001
                print(f"[{jm_id}] cover fallback failed: {exc}", flush=True)
    if not path.exists():
        return jsonify({"error": "还没有封面"}), 404
    return send_file(path, mimetype="image/jpeg", max_age=3600)


@app.get("/api/download/<jm_id>/<kind>")
def download(jm_id, kind):
    if PREVIEW_ONLY:
        return jsonify({"error": "公网站点不提供下载，请用本地下载器"}), 403
    if not JM_ID_RE.match(jm_id) or kind not in ("pdf", "zip"):
        return jsonify({"error": "bad request"}), 400
    _, pdf_path, zip_path, _ = _out_paths(jm_id)
    path = pdf_path if kind == "pdf" else zip_path
    if not path.exists():
        return jsonify({"error": "文件还没生成"}), 404
    return send_file(
        path,
        as_attachment=True,
        download_name=f"JM{jm_id}.{kind}",
        mimetype="application/pdf" if kind == "pdf" else "application/zip",
    )


# ---------------------------------------------------------------- 命令行

def _cli(argv):
    cmd = argv[1]
    users = load_users()
    if cmd == "adduser":
        if len(argv) < 3:
            print("usage: app.py adduser <username> [password]")
            return 2
        name = argv[2].strip()
        if not USERNAME_RE.match(name):
            print("bad username")
            return 2
        pwd = argv[3] if len(argv) > 3 else input("password: ").strip()
        if len(pwd) < 6:
            print("password too short (min 6)")
            return 2
        users[name] = generate_password_hash(pwd)
        save_users(users)
        print("user saved:", name)
        return 0
    if cmd == "deluser":
        if len(argv) < 3:
            print("usage: app.py deluser <username>")
            return 2
        if users.pop(argv[2].strip(), None) is None:
            print("no such user:", argv[2])
            return 1
        save_users(users)
        print("user deleted")
        return 0
    if cmd == "listusers":
        for name in sorted(users):
            print(name)
        return 0
    print("unknown command")
    return 2


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in ("adduser", "deluser", "listusers"):
        sys.exit(_cli(sys.argv))
    port = int(os.environ.get("PORT", "8765"))
    host = os.environ.get("HOST", "127.0.0.1")
    print(f"JM→PDF 站已启动: http://{host}:{port}/  base={BASE}  auth={auth_enabled()}", flush=True)
    app.run(host=host, port=port, threaded=True, debug=False, use_reloader=False)

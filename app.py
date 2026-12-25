#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""JM -> PDF：输入 JM 号，一键下载整本 PDF（附原图 ZIP）。

用法：
  python app.py                         启动网站（默认 http://127.0.0.1:8765/）
  python app.py adduser <用户> [密码]    新建登录账号
  python app.py deluser <用户>
  python app.py listusers

环境变量：
  PORT / HOST / BASE_DIR / MAX_JOBS
  URL_PREFIX      反向代理挂载路径（如 /jm2pdf；本机留空）
  SECRET_KEY      会话签名密钥
  AUTH_USER / AUTH_PASS   兼容旧版单账号 Basic 认证（可选）
  ALLOW_REGISTER  =1 时开放注册；REGISTER_CODE 为注册邀请码
  KEEP_DAYS       生成的文件保留天数（默认 14；<=0 表示不清理）
  GO_WAIT         /go 等待下载完成的最长秒数（默认 280）

打包成 exe 时自动把数据目录放在 exe 同目录（不可写则用 %LOCALAPPDATA%\\jm2pdf）。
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
from datetime import timedelta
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

FROZEN = getattr(sys, "frozen", False)
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
EXE_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent


def _pick_base_dir():
    env = os.environ.get("BASE_DIR")
    if env:
        return Path(env).resolve()
    try:
        (EXE_DIR / "output").mkdir(parents=True, exist_ok=True)
        (EXE_DIR / "work").mkdir(parents=True, exist_ok=True)
        return EXE_DIR
    except OSError:
        fallback = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "jm2pdf"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


BASE = _pick_base_dir()
OUT_DIR = BASE / "output"
WORK_DIR = BASE / "work"
OUT_DIR.mkdir(parents=True, exist_ok=True)
WORK_DIR.mkdir(parents=True, exist_ok=True)

IMAGE_EXTS = {".webp", ".jpg", ".jpeg", ".png", ".gif", ".bmp"}
JM_ID_RE = re.compile(r"^\d{4,12}$")
MAX_JOBS = int(os.environ.get("MAX_JOBS", "1"))
KEEP_DAYS = float(os.environ.get("KEEP_DAYS", "14"))
# 下载完成后立刻删除服务器上的产物（服务器部署设 DELETE_AFTER_DOWNLOAD=1；本机默认保留）
DELETE_AFTER_DOWNLOAD = os.environ.get("DELETE_AFTER_DOWNLOAD", "0") in ("1", "true", "yes", "on")
# 兜底清理：已生成但 N 分钟内没被下载的产物（<=0 关闭）
PURGE_MINUTES = float(os.environ.get("PURGE_MINUTES", "30"))

AUTH_USER = os.environ.get("AUTH_USER", "")
AUTH_PASS = os.environ.get("AUTH_PASS", "")
ALLOW_REGISTER = os.environ.get("ALLOW_REGISTER", "") in ("1", "true", "yes", "on")
REGISTER_CODE = os.environ.get("REGISTER_CODE", "")
AUTH_TOGGLE = os.environ.get("AUTH", "").strip().lower()
SECRET_KEY = os.environ.get("SECRET_KEY", "")
PUBLIC_PREFIX = os.environ.get("URL_PREFIX", "").rstrip("/")
USERS_FILE = BASE / "users.json"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{2,24}$")
PUBLIC_PATHS = ("/healthz", "/login", "/register", "/logout", "/favicon.ico")

app = Flask(__name__, template_folder=str(RESOURCE_DIR / "templates"), static_folder=None)
app.config["JSON_AS_ASCII"] = False
app.config["SESSION_COOKIE_NAME"] = "jm2pdf_session"
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.secret_key = SECRET_KEY or ("jm2pdf-dev-" + os.urandom(16).hex())
app.permanent_session_lifetime = timedelta(days=30)

JOBS = {}
JOBS_LOCK = threading.Lock()
SEM = threading.Semaphore(MAX_JOBS)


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
    """AUTH=off 时强制关闭登录（公网开放使用）；默认按账号配置判断。"""
    if AUTH_TOGGLE in ("off", "0", "false", "no"):
        return False
    if AUTH_TOGGLE in ("on", "1", "true", "yes"):
        return True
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
            session.permanent = True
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
    if not auth_enabled():
        return _goto("/")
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
            session.permanent = True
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


# ---------------------------------------------------------------- 下载任务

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
                return None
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


def _ensure_job(jm_id):
    """返回 (job, created_new_thread)。已有结果或进行中的任务直接复用。"""
    with JOBS_LOCK:
        existing = JOBS.get(jm_id)
        if existing and existing["status"] in ("queued", "fetching", "downloading", "packing"):
            return existing, False
        _, pdf_path, _, _ = _out_paths(jm_id)
        if pdf_path.exists():
            meta = _load_meta(jm_id) or {}
            JOBS.setdefault(jm_id, _job_from_meta(jm_id, meta))
            return JOBS[jm_id], False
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
    return job, True


@app.get("/go/<jm_id>")
def go_download(jm_id):
    """一键下载入口：等任务完成后直接 302 到 PDF（手机浏览器点了就收文件）。"""
    if not JM_ID_RE.match(jm_id):
        return Response("JM 号必须是 4~12 位数字\n", 400, mimetype="text/plain; charset=utf-8")
    _ensure_job(jm_id)
    deadline = time.time() + float(os.environ.get("GO_WAIT", "280"))
    while time.time() < deadline:
        payload = _job_payload(jm_id)
        if payload and payload["status"] == "done":
            return redirect(PUBLIC_PREFIX + f"/api/download/{jm_id}/pdf")
        if payload and payload["status"] == "error":
            return Response("下载失败：" + payload.get("error", "未知错误") + "\n", 502,
                            mimetype="text/plain; charset=utf-8")
        time.sleep(1.0)
    return Response("还在下载中，请稍后刷新本页。\n", 202, mimetype="text/plain; charset=utf-8")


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
        resp.headers["Access-Control-Allow-Headers"] = "*"
    return resp


@app.get("/")
def index():
    return render_template("index.html", current_user=session.get("user"))


@app.post("/api/jobs")
def create_job():
    body = request.get_json(silent=True) or {}
    jm_id = str(body.get("jm_id", "")).strip()
    if not JM_ID_RE.match(jm_id):
        return jsonify({"error": "JM 号必须是 4~12 位数字"}), 400
    job, _ = _ensure_job(jm_id)
    return jsonify(_job_payload(jm_id, job)), 202


@app.get("/api/jobs/<jm_id>")
def get_job(jm_id):
    payload = _job_payload(jm_id)
    if payload is None:
        return jsonify({"error": "还没有这个任务"}), 404
    return jsonify(payload)


@app.get("/api/jobs")
def list_jobs():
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
    if not JM_ID_RE.match(jm_id) or kind not in ("pdf", "zip"):
        return jsonify({"error": "bad request"}), 400
    _, pdf_path, zip_path, _ = _out_paths(jm_id)
    path = pdf_path if kind == "pdf" else zip_path
    if not path.exists():
        return jsonify({"error": "文件还没生成"}), 404
    resp = send_file(
        path,
        as_attachment=True,
        download_name=f"JM{jm_id}.{kind}",
        mimetype="application/pdf" if kind == "pdf" else "application/zip",
    )
    if DELETE_AFTER_DOWNLOAD:
        # 发完文件立即删除产物，不占服务器空间。
        # 用后台线程重试：Linux 下可直接 unlink（已打开的句柄继续把数据发完），
        # Windows 下要等文件句柄释放后才能删掉。
        _schedule_purge(jm_id)
    return resp


def _purge_output(jm_id):
    """删除某个 JM 号的全部产物（PDF/ZIP/封面/meta）并从内存任务表移除。"""
    d = OUT_DIR / jm_id
    shutil.rmtree(d, ignore_errors=True)
    with JOBS_LOCK:
        JOBS.pop(jm_id, None)


def _schedule_purge(jm_id):
    """后台重试删除：Linux 下发送中也能 unlink；Windows 下等句柄释放后再删。"""
    def work():
        for _ in range(120):
            _purge_output(jm_id)
            if not (OUT_DIR / jm_id).exists():
                return
            time.sleep(0.5)
    threading.Thread(target=work, daemon=True).start()


def _purge_later(jm_id):
    _schedule_purge(jm_id)


# ---------------------------------------------------------------- 自动清理

def _sweeper():
    """兜底清理：删掉已经生成、但 PURGE_MINUTES 分钟没被下载的产物，以及残留临时目录。"""
    interval = 60
    while True:
        time.sleep(interval)
        try:
            now = time.time()
            # 1) 残留临时目录（任务已不在进行）
            for w in WORK_DIR.iterdir():
                if w.is_dir() and w.name not in JOBS:
                    if w.stat().st_mtime < now - 3600:
                        shutil.rmtree(w, ignore_errors=True)
            # 2) 已生成未被取走的产物
            if DELETE_AFTER_DOWNLOAD and PURGE_MINUTES > 0:
                cutoff = now - PURGE_MINUTES * 60
                for d in OUT_DIR.iterdir():
                    if not (d.is_dir() and JM_ID_RE.match(d.name)):
                        continue
                    job = JOBS.get(d.name)
                    if job and job.get("status") in ("queued", "fetching", "downloading", "packing"):
                        continue
                    try:
                        meta = _load_meta(d.name) or {}
                        stamp = meta.get("finished_at") or d.stat().st_mtime
                        if stamp < cutoff:
                            _purge_output(d.name)
                    except Exception:  # noqa: BLE001
                        pass
            # 3) 本机模式（保留产物）仍按 KEEP_DAYS 清理旧文件
            if not DELETE_AFTER_DOWNLOAD and KEEP_DAYS > 0:
                cutoff = now - KEEP_DAYS * 86400
                for d in OUT_DIR.iterdir():
                    if not (d.is_dir() and JM_ID_RE.match(d.name)):
                        continue
                    job = JOBS.get(d.name)
                    if job and job.get("status") in ("queued", "fetching", "downloading", "packing"):
                        continue
                    try:
                        meta = _load_meta(d.name) or {}
                        stamp = meta.get("finished_at") or d.stat().st_mtime
                        if stamp < cutoff:
                            _purge_output(d.name)
                    except Exception:  # noqa: BLE001
                        pass
        except Exception as exc:  # noqa: BLE001
            print("sweeper:", exc, flush=True)


def _start_janitor():
    threading.Thread(target=_sweeper, daemon=True).start()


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


def _main():
    port = int(os.environ.get("PORT", "8765"))
    host = os.environ.get("HOST", "127.0.0.1")
    print(f"JM→PDF 站已启动: http://{host}:{port}/  base={BASE}", flush=True)
    if FROZEN:
        try:
            import webbrowser
            threading.Timer(1.5, lambda: webbrowser.open(f"http://127.0.0.1:{port}/")).start()
        except Exception:  # noqa: BLE001
            pass
    app.run(host=host, port=port, threaded=True, debug=False, use_reloader=False)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in ("adduser", "deluser", "listusers"):
        sys.exit(_cli(sys.argv))
    _start_janitor()
    _main()

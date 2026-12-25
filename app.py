#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""JM -> PDF 本地下载站（生产版）。

用法：python app.py
环境变量：
  PORT     监听端口（默认 8765）
  HOST     监听地址（默认 127.0.0.1）
  BASE_DIR 数据目录（默认脚本所在目录；output/ work/ 在其下）
  AUTH_USER / AUTH_PASS  若设置，则全站启用 HTTP Basic 认证
"""
import base64
import io
import json
import os
import re
import shutil
import threading
import time
import zipfile
from pathlib import Path

import img2pdf
import jmcomic
from flask import Flask, Response, jsonify, render_template, request, send_file
from PIL import Image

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

app = Flask(__name__)
app.config["JSON_AS_ASCII"] = False

JOBS = {}
JOBS_LOCK = threading.Lock()
SEM = threading.Semaphore(MAX_JOBS)


def _out_paths(jm_id):
    d = OUT_DIR / jm_id
    return d, d / f"JM{jm_id}.pdf", d / f"JM{jm_id}.zip", d / "meta.json"


def _cover_path(jm_id):
    return OUT_DIR / jm_id / "cover.jpg"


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


def _load_meta(jm_id):
    _, _, _, meta = _out_paths(jm_id)
    if meta.exists():
        try:
            return json.loads(meta.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def _count_images(work):
    if not work.exists():
        return 0
    return sum(
        1 for p in work.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    )


def _collect_images(work):
    files = [
        p for p in work.rglob("*")
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    ]
    return sorted(files, key=lambda p: str(p).lower())


def _jpg_bytes(path):
    with Image.open(path) as im:
        out = _flatten(im)
        buf = io.BytesIO()
        out.save(buf, "JPEG", quality=90, optimize=True)
        return buf.getvalue()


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
            except Exception as exc:  # 封面失败不影响下载
                print(f"[{jm_id}] cover failed: {exc}", flush=True)

            meta = {
                "jm_id": jm_id,
                "title": job["title"],
                "pages": job["pages"],
                "tags": job.get("tags", []),
                "pdf_bytes": pdf_path.stat().st_size,
                "zip_bytes": zip_path.stat().st_size,
                "finished_at": time.time(),
            }
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

            job["status"] = "done"
            job["message"] = "完成"
            job["has_pdf"] = True
            job["has_zip"] = True
            job["has_cover"] = _cover_path(jm_id).exists()
            job["finished"] = time.time()
            # 清理原始图，省磁盘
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
            return {
                "jm_id": jm_id,
                "status": "done",
                "title": meta.get("title", ""),
                "tags": meta.get("tags", []),
                "pages": meta.get("pages", 0),
                "done_pages": meta.get("pages", 0),
                "has_pdf": pdf_path.exists(),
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


@app.before_request
def _auth_guard():
    if not (AUTH_USER and AUTH_PASS):
        return None
    header = request.headers.get("Authorization", "")
    if header.startswith("Basic "):
        try:
            decoded = base64.b64decode(header[6:]).decode("utf-8")
            user, _, pwd = decoded.partition(":")
            if user == AUTH_USER and pwd == AUTH_PASS:
                return None
        except Exception:
            pass
    return Response(
        "需要登录\n", 401,
        {"WWW-Authenticate": 'Basic realm="jm2pdf"', "Content-Type": "text/plain; charset=utf-8"},
    )


@app.get("/")
def index():
    return render_template("index.html")


@app.post("/api/jobs")
def create_job():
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
    for jm_id in sorted(ids, key=lambda x: (_job_payload(x) or {}).get("created", 0) or 0, reverse=True):
        payload = _job_payload(jm_id)
        if payload:
            items.append(payload)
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


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    host = os.environ.get("HOST", "127.0.0.1")
    print(f"JM→PDF 站已启动: http://{host}:{port}/  base={BASE}", flush=True)
    app.run(host=host, port=port, threaded=True, debug=False, use_reloader=False)

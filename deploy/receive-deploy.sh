#!/bin/bash
# GitHub Actions 部署接收脚本。
# 由 SSH authorized_keys 的 command= 强制调用，从标准输入读取 tar.gz，解包后只更新源码文件。
set -euo pipefail

APP_DIR=/opt/jm2pdf
VENV=/opt/jm2pdf-venv
SERVICE=jm2pdf
BASE_URL=http://127.0.0.1:8765/

stage=$(mktemp -d /tmp/jm2pdf-deploy.XXXXXX)
archive=$(mktemp /tmp/jm2pdf-deploy.XXXXXX.tar.gz)
cleanup() { rm -rf "$stage" "$archive"; }
trap cleanup EXIT

cat > "$archive"

echo "received $(stat -c '%s' "$archive") bytes"

if ! tar -tzf "$archive" >/dev/null 2>&1; then
  echo "deploy archive is not a valid tar.gz" >&2
  exit 1
fi

# 只允许白名单内的文件，防止上传奇怪路径
bad=$(tar -tzf "$archive" | grep -Ev '^(app\.py|requirements\.txt|templates(/.*)?)$' || true)
if [ -n "$bad" ]; then
  echo "unexpected files in deploy archive:" >&2
  echo "$bad" >&2
  exit 1
fi
for needed in app.py requirements.txt templates/index.html; do
  if ! tar -tzf "$archive" | grep -qx "$needed"; then
    echo "deploy archive missing required file: $needed" >&2
    exit 1
  fi
done

tar -xzf "$archive" -C "$stage" --no-same-owner

# 依赖：绕过服务器上失效的百度镜像，直接走 PyPI
PIP_CONFIG_FILE=/dev/null "$VENV/bin/pip" install -q --no-cache-dir --disable-pip-version-check \
  -i https://pypi.org/simple --default-timeout=60 -r "$stage/requirements.txt"

# 原子上线源码（先写 .new 再 mv）
install -m 644 "$stage/app.py" "$APP_DIR/app.py.new"
mv -f "$APP_DIR/app.py.new" "$APP_DIR/app.py"
install -m 644 "$stage/requirements.txt" "$APP_DIR/requirements.txt.new"
mv -f "$APP_DIR/requirements.txt.new" "$APP_DIR/requirements.txt"
mkdir -p "$APP_DIR/templates"
for f in "$stage"/templates/*; do
  [ -f "$f" ] || continue
  name=$(basename "$f")
  install -m 644 "$f" "$APP_DIR/templates/$name.new"
  mv -f "$APP_DIR/templates/$name.new" "$APP_DIR/templates/$name"
done
chown -R www-data:www-data "$APP_DIR"

systemctl restart "$SERVICE"

# 启动后 Flask 需要一点时间监听端口：重试 HTTP 健康检查
# /healthz 永不需要登录，返回 200；/ 可能 200（本地模式）、401（Basic）或 302（跳登录页）
code=000
for i in $(seq 1 20); do
  if systemctl is-active --quiet "$SERVICE"; then
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "${BASE_URL}healthz" || true)
    if [ "$code" = 200 ]; then break; fi
  fi
  sleep 1
done
case "$code" in
  200)
    root=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "$BASE_URL" || true)
    echo "deployed OK: $SERVICE active, /healthz 200, / -> $root"
    ;;
  *)
    echo "health check failed (/healthz http $code)" >&2
    journalctl -u "$SERVICE" -n 40 --no-pager >&2 || true
    exit 1
    ;;
esac

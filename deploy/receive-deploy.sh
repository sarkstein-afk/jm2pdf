#!/bin/bash
# GitHub Actions 部署接收脚本：通过 SSH 强制命令调用，从标准输入读入 tar.gz。
set -euo pipefail

stage=$(mktemp -d /tmp/jm2pdf-deploy.XXXXXX)
archive="$stage.tar.gz"
cleanup() { rm -rf "$stage" "$archive"; }
trap cleanup EXIT

cat > "$archive"

if ! tar -tzf "$archive" | grep -Eq '^(app\.py|requirements\.txt|templates(/.*)?)$' -v -q 2>/dev/null; then :; fi
bad=$(tar -tzf "$archive" | grep -Ev '^(app\.py|requirements\.txt|templates(/.*)?)$' || true)
if [ -n "$bad" ]; then
  echo "unexpected files in deploy archive: $bad" >&2
  exit 1
fi
if ! tar -tzf "$archive" | grep -q '^app\.py$' || ! tar -tzf "$archive" | grep -q '^templates/index\.html$'; then
  echo "deploy archive missing required files" >&2
  exit 1
fi

tar -xzf "$archive" -C "$stage" --no-same-owner

# 安装/校验依赖（绕过服务器上已失效的百度镜像，直接走 PyPI）
PIP_CONFIG_FILE=/dev/null /opt/jm2pdf-venv/bin/pip install -q --no-cache-dir --disable-pip-version-check \
  -i https://pypi.org/simple --default-timeout=60 -r "$stage/requirements.txt"

install -m 644 "$stage/app.py" /opt/jm2pdf/app.py.new
mv /opt/jm2pdf/app.py.new /opt/jm2pdf/app.py
mkdir -p /opt/jm2pdf/templates
find "$stage/templates" -maxdepth 1 -type f | while read -r f; do
  install -m 644 "$f" "/opt/jm2pdf/templates/$(basename "$f").new"
  mv "/opt/jm2pdf/templates/$(basename "$f").new" "/opt/jm2pdf/templates/$(basename "$f")"
done
install -m 644 "$stage/requirements.txt" /opt/jm2pdf/requirements.txt.new
mv /opt/jm2pdf/requirements.txt.new /opt/jm2pdf/requirements.txt
chown -R www-data:www-data /opt/jm2pdf

systemctl restart jm2pdf
ok=0
for i in 1 2 3 4 5 6 7 8 9 10; do
  if systemctl is-active --quiet jm2pdf; then ok=1; break; fi
  sleep 1
done
if [ "$ok" != 1 ]; then
  echo "jm2pdf service failed to start" >&2
  journalctl -u jm2pdf -n 30 --no-pager >&2 || true
  exit 1
fi
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:8765/ || true)
if [ "$code" != 200 ] && [ "$code" != 401 ]; then
  echo "health check failed: http $code" >&2
  exit 1
fi
echo "jm2pdf deployed: service active, health $code"

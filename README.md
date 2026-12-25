# JM → PDF

输入 JM 号，点一下，自动下载整本 PDF（附原图 ZIP 和封面）。两种用法：

- **公网站点（公开、免登录）**：打开页面输入 JM 号 → 点「下载 PDF」→ 服务器拉图打包 → 浏览器自动下载；**文件发完立即从服务器删除**，不占空间。
- **本机/手机本机跑**：Windows 双击 `start.bat` 或运行 `install-windows.bat`，手机用 Termux（见 [README-MOBILE.md](README-MOBILE.md)）；同样点一下自动下载，本机默认可保留历史。

不用 Python 环境也行：直接下载 [Release 里的 jm2pdf.exe](https://github.com/sarkstein-afk/jm2pdf/releases/latest)，双击运行，浏览器自动打开。

## 功能

- 手机/电脑通用页面：输入 JM 号点一次 → 自动创建任务、轮询进度、完成后自动触发 PDF 下载（不用再点“下载”）
- **快速管线**：API 用 curl_cffi session 复用连接（单次解析 ~0.3s，旧实现每次新建 TLS 要 5~6s）；图片按图床并行抓取（默认 16 线程，可调 `DL_WORKERS`）；解码/转码并行；PDF 页宽压到 900px、JPEG 质量 68（`IMG_PAGE_WIDTH` / `IMG_JPEG_QUALITY`），整本体积比原来小约一半、出站更快
- 实测（服务器 8 Mbps 带宽）：79 页整本 冷启动构建 ~30s，暖会话 ~12~16s；50 页 ~12~14s
- 下载记录：封面缩略图、标题、标签、页数、进度条；可再次下载 PDF / 原图 ZIP
- 同一 JM 号已下载过的直接复用结果
- **用完即删**：服务器设 `DELETE_AFTER_DOWNLOAD=1` 后，文件发送完成立即删除该号的全部产物（PDF/ZIP/封面/meta），超过 `PURGE_MINUTES`（默认 30）分钟没被取走的也自动清掉
- 账号系统可选（`AUTH=off` 时完全关闭登录，打开即用；也可用 `users.json` 账号登录 / `ALLOW_REGISTER=1` 开放注册）
- 兼容旧版单账号 HTTP Basic（`AUTH_USER` / `AUTH_PASS`）

## 快速开始

### Windows（不用 Python）

1. 到 [Releases](https://github.com/sarkstein-afk/jm2pdf/releases/latest) 下载 `jm2pdf.exe`
2. 双击运行，浏览器自动打开 `http://127.0.0.1:8765/`
3. 输入 JM 号点「下载 PDF」

### Windows（有 Python，自动装环境）

双击 `install-windows.bat`：找不到 Python 时会自动下载安装官方 Python 3.12，再创建 venv、装依赖、启动并打开浏览器。首次约 1~3 分钟。

### macOS / Linux

```bash
bash install-mac-linux.sh
```

### 手动

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python app.py
# 打开 http://127.0.0.1:8765/
```

## 账号管理

```bash
python app.py adduser alice 密码至少6位     # 新建账号（users.json 在 BASE_DIR 下）
python app.py listusers                     # 列出账号
python app.py deluser alice                 # 删除账号
```

本机模式（没有 users.json、也没设 AUTH_* / ALLOW_REGISTER）不要求登录，打开就能用。

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `PORT` | `8765` | 监听端口 |
| `HOST` | `127.0.0.1` | 监听地址（局域网共享设 `0.0.0.0`） |
| `BASE_DIR` | 脚本/exe 同目录 | 数据目录，`output/`、`work/`、`users.json` 在其下 |
| `URL_PREFIX` | 空 | 反向代理挂载路径（如 `/jm2pdf`），用于登录跳转 |
| `SECRET_KEY` | 随机 | 会话签名密钥；正式部署务必固定 |
| `AUTH` | 空 | `off` = 关闭登录，打开即用；`on` = 强制登录；空 = 按账号配置判断 |
| `DELETE_AFTER_DOWNLOAD` | `0`（本机） | `1` = 下载完成即删除服务器产物（公网部署设 1） |
| `PURGE_MINUTES` | `30` | 兜底清理：生成后 N 分钟未被下载就删 |
| `AUTH_USER` / `AUTH_PASS` | 空 | 单账号登录（兼容旧版） |
| `ALLOW_REGISTER` | 空 | `1` = 开放 `/register` 注册 |
| `REGISTER_CODE` | 空 | 注册邀请码（设了就必须填对才能注册） |
| `MAX_JOBS` | `1` | 同时下载任务数（服务器内存小就保持 1） |
| `KEEP_DAYS` | `14` | 本机保留产物时的过期天数 |
| `GO_WAIT` | `280` | `/go/<号>` 等待下载完成的秒数 |

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/healthz` | 健康检查（免登录） |
| GET | `/go/<jm_id>` | **一键下载**：创建/复用了任务，等完成（最长 GO_WAIT 秒）后 302 到 PDF；浏览器一点就收文件 |
| GET/POST | `/login` `/register` `/logout` | 账号登录 / 注册（`ALLOW_REGISTER=1` 时）/ 退出 |
| POST | `/api/jobs` | 创建整本下载任务，body `{"jm_id":"1480947"}` |
| GET | `/api/jobs` `/api/jobs/<jm_id>` | 任务列表 / 单个任务状态 |
| GET | `/api/cover/<jm_id>` | 封面 JPEG |
| GET | `/api/download/<jm_id>/pdf` `/zip` | 下载 PDF / 原图 ZIP |
| GET | `/` | 页面；`?jm=<号>&auto=1` 自动开始并自动下载 |

## 目录结构

```
app.py                     Flask 后端（账号/任务/封面/下载/自动清理）
templates/index.html       页面（下载记录 + 自动下载）
templates/login.html       登录 / 注册
requirements.txt
start.bat                  Windows 一键启动（用系统 python 或 venv）
install-windows.bat        Windows 免 Python 自动安装并启动
install-mac-linux.sh       macOS/Linux 自动安装并启动
README-MOBILE.md           手机端（Termux / iPhone）用法
deploy/receive-deploy.sh   服务器 SSH 强制命令部署脚本
deploy/add_nginx.py        Nginx 加 /jm2pdf/ 反代的一次性脚本
.github/workflows/deploy.yml   push 到 master 自动部署到服务器
build-exe.ps1              用 PyInstaller 打 Windows exe
output/<JM号>/             产物：JM<号>.pdf、JM<号>.zip、cover.jpg、meta.json
```

## 自动部署（GitHub Actions → SSH）

push 到 `master` 或手动触发 `Deploy to server`：打包 `app.py`、`requirements.txt`、`templates/` → SSH 用仓库 Secrets 里的私钥连接 → 服务器 `authorized_keys` 里该公钥绑定了 `command="/usr/local/sbin/jm2pdf-deploy"` 强制命令 → 校验白名单、装依赖、替换 `/opt/jm2pdf/`、重启 `jm2pdf.service`、健康检查 `/healthz`。

仓库 Secrets：`DEPLOY_SSH_KEY`、`DEPLOY_KNOWN_HOSTS`、`DEPLOY_HOST`、`DEPLOY_USER`。

## 注意

- 默认只监听 `127.0.0.1`；公网部署要配反代和登录。
- 部署/使用时请自行确认尊重目标站点的服务条款与当地法律，不要公开分享下载到的内容。
- 依赖：`jmcomic`、`flask`、`img2pdf`、`Pillow`；`jmcomic` 需要能访问其镜像域名，网络需代理时先设好代理环境。

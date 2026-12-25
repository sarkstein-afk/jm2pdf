# JM → PDF 下载站

输入 JM 号，服务端自动通过 jmcomic 拉取图集，打包成 PDF（同时提供原始图片 ZIP），并提供封面缩略图。

## 功能

- 输入 JM 号（4~12 位数字）创建下载任务，最多同时 2 个任务，其余排队
- 任务卡片显示封面缩略图、标题、标签、页数、实时进度条
- 完成后可下载 **PDF** 与 **原图 ZIP**
- 同一 JM 号已下载过会直接复用 `output/<JM号>/` 里的结果，不重复下载
- 可选 HTTP Basic 认证（设置 `AUTH_USER` / `AUTH_PASS` 后全站启用）

## 快速开始

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python app.py
# 打开 http://127.0.0.1:8765/
```

Windows 也可以直接双击 `start.bat`（使用系统 PATH 里的 `python`）。

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `PORT` | `8765` | 监听端口 |
| `HOST` | `127.0.0.1` | 监听地址 |
| `BASE_DIR` | 脚本目录 | 数据目录，`output/`、`work/` 在其下 |
| `AUTH_USER` / `AUTH_PASS` | 空 | 都设置后启用 HTTP Basic 认证 |
| `MAX_JOBS` | `2` | 并发下载任务数 |

## 目录结构

```
app.py                 Flask 后端（任务、封面、下载）
templates/index.html   前端单页
requirements.txt
start.bat              Windows 一键启动示例
deploy/receive-deploy.sh   服务器端 SSH 强制命令部署脚本（见下文）
deploy/add_nginx.py    给 Nginx 加 /jm2pdf/ 反向代理的一次性脚本
.github/workflows/deploy.yml   push 到 master 自动部署
output/<JM号>/         产物：JM<号>.pdf、JM<号>.zip、cover.jpg、meta.json
work/<JM号>/           下载临时目录（任务完成后自动清理）
```

## 自动部署（GitHub Actions → SSH）

`push` 到 `master` 或在 Actions 页面手动触发 `Deploy to server` 时，`.github/workflows/deploy.yml` 会：

1. 打包 `app.py`、`requirements.txt`、`templates/` 为 tar.gz；
2. 用仓库 Secrets 里的 SSH 私钥连到服务器；
3. 服务器端 `authorized_keys` 对该公钥设了 `command="/usr/local/sbin/jm2pdf-deploy"`，把 stdin 的 tar.gz 解包并校验白名单；
4. 安装依赖、原子替换 `/opt/jm2pdf/` 下的源码、重启 `jm2pdf.service`，最后做 HTTP 健康检查。

需要在仓库 Settings → Secrets 里配置：

| Secret | 值 |
| --- | --- |
| `DEPLOY_SSH_KEY` | 专用部署私钥（ed25519，无口令；服务器上只授予部署命令） |
| `DEPLOY_KNOWN_HOSTS` | 服务器 `ed25519` 主机公钥行（固定主机身份，防中间人） |
| `DEPLOY_HOST` | 服务器 IP |
| `DEPLOY_USER` | SSH 用户（`root`） |

服务器端需要预先放好 `/usr/local/sbin/jm2pdf-deploy`（来自 `deploy/receive-deploy.sh`）和 systemd 服务 `jm2pdf.service`。
部署脚本会绕过服务器上失效的 pip 镜像，用 `-i https://pypi.org/simple` 安装 `requirements.txt`。

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 前端页面 |
| POST | `/api/jobs` | 创建任务，body: `{"jm_id":"1480947"}` |
| GET | `/api/jobs` | 任务列表 |
| GET | `/api/jobs/<jm_id>` | 单个任务状态 |
| GET | `/api/cover/<jm_id>` | 封面 JPEG（旧产物会从 ZIP 里补做） |
| GET | `/api/download/<jm_id>/pdf` | 下载 PDF |
| GET | `/api/download/<jm_id>/zip` | 下载原图 ZIP |

## 注意

- 只监听 `127.0.0.1`，默认不对外网开放；要局域网访问改 `HOST=0.0.0.0`。
- 部署到服务器时，请先自行确认尊重目标站点的服务条款与当地法律，不要公开分享下载到的内容。
- 依赖：`jmcomic`、`flask`、`img2pdf`、`Pillow`；`jmcomic` 走其自身的镜像/解析接口，如所在网络需要代理，先配置好代理环境。

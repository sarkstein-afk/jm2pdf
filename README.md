# JM → PDF 下载站

输入 JM 号，服务端解析作品信息并抓取封面（只抓第一页，不占带宽），真正的整本下载交给**用户本机**运行的下载器完成——一台跑 Flask 的小脚本，两种用法共用同一份代码：

- **公网站点**（`PREVIEW_ONLY=1`）：只做「输入 JM 号 → 显示封面/标题/页数」，不提供整本下载；页面上有「本机一键下载」按钮，点开就是本机下载器并自动开始。
- **本地下载器**（默认）：监听 `127.0.0.1:8765`，输入 JM 号后拉整本图、打包成 PDF + 原图 ZIP，支持 `?jm=<号>&auto=1` 一键触发。

## 功能

- 输入 JM 号（4~12 位数字）：公网站点只解析 + 抓封面；本地下载器排队下载整本（默认同时 2 个任务）
- 任务卡片显示封面缩略图、标题、标签、页数、实时进度条
- 完成后可下载 **PDF** 与 **原图 ZIP**；同一 JM 号已下载过会直接复用 `output/<JM号>/`，不重复下载
- 账号系统：用户名 + 密码登录（`users.json`，密码哈希存储）；可开放注册（`ALLOW_REGISTER=1`，配合邀请码 `REGISTER_CODE` 更稳妥）
- 兼容旧版单账号 HTTP Basic（`AUTH_USER` / `AUTH_PASS`）
- 封面缓存：同一 JM 号第二次查询直接命中缓存，不重复抓取

## 快速开始

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python app.py
# 打开 http://127.0.0.1:8765/
```

Windows 也可以直接双击 `start.bat`（使用系统 PATH 里的 `python`）。

### 账号管理（命令行）

```bash
python app.py adduser alice 密码至少6位     # 新建账号（users.json 在 BASE_DIR 下）
python app.py listusers                     # 列出账号
python app.py deluser alice                 # 删除账号
```

若服务器上不能进终端，也可以临时设 `ALLOW_REGISTER=1`，在网页 `/register` 自己注册后再关掉。

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `PORT` | `8765` | 监听端口 |
| `HOST` | `127.0.0.1` | 监听地址 |
| `BASE_DIR` | 脚本目录 | 数据目录，`output/`、`work/`、`users.json` 在其下 |
| `PREVIEW_ONLY` | 空 | `1` = 公网模式：只解析 + 封面，禁用整本下载接口 |
| `URL_PREFIX` | 空 | 反向代理挂载路径（如 `/jm2pdf`），用于登录跳转 |
| `SECRET_KEY` | 随机 | 会话签名密钥；正式部署务必固定 |
| `AUTH_USER` / `AUTH_PASS` | 空 | 单账号登录（兼容旧版） |
| `ALLOW_REGISTER` | 空 | `1` = 开放 `/register` 注册 |
| `REGISTER_CODE` | 空 | 注册邀请码（设了就必须填对才能注册） |
| `MAX_JOBS` | `2` | 同时下载任务数（仅本地模式有效） |

## 目录结构

```
app.py                 Flask 后端（账号/解析/任务/封面/下载）
templates/index.html   主页面（自动区分公网预览模式与本地下载模式）
templates/login.html   登录 / 注册页
requirements.txt
start.bat              Windows 一键启动示例
deploy/receive-deploy.sh   服务器端 SSH 强制命令部署脚本（见下文）
deploy/add_nginx.py    给 Nginx 加 /jm2pdf/ 反向代理的一次性脚本
.github/workflows/deploy.yml   push 到 master 自动部署
output/<JM号>/         产物：JM<号>.pdf、JM<号>.zip、cover.jpg、meta.json
work/<JM号>/           下载临时目录（任务完成后自动清理）
```

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/healthz` | 健康检查（也用于本地下载器探测） |
| GET | `/` | 页面；本地模式支持 `?jm=<号>&auto=1` 一键下载 |
| GET/POST | `/login` `/register` `/logout` | 账号登录 / 注册 / 退出 |
| GET | `/api/preview/<jm_id>` | 解析作品信息 + 抓封面并缓存（公网模式的主接口） |
| POST | `/api/jobs` | 创建整本下载任务（公网模式 403） |
| GET | `/api/jobs` `/api/jobs/<jm_id>` | 任务列表 / 单个任务状态 |
| GET | `/api/cover/<jm_id>` | 封面 JPEG（旧产物会从 ZIP 里补做） |
| GET | `/api/download/<jm_id>/pdf` | 下载 PDF（公网模式 403） |
| GET | `/api/download/<jm_id>/zip` | 下载原图 ZIP（公网模式 403） |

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

## 注意

- 默认只监听 `127.0.0.1`，不对外网开放；本地下载器就是起在本机 8765 端口。
- 公网部署时设 `PREVIEW_ONLY=1`、`SECRET_KEY`（固定随机串），并酌情设置 `ALLOW_REGISTER` / `REGISTER_CODE`。
- 部署到服务器时，请先自行确认尊重目标站点的服务条款与当地法律，不要公开分享下载到的内容。
- 依赖：`jmcomic`、`flask`、`img2pdf`、`Pillow`；`jmcomic` 走其自身的镜像/解析接口，如所在网络需要代理，先配置好代理环境。

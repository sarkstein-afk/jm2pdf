# 手机上一键下载（Android，Termux）

手机要“按了就能用”，最省事的是用 Termux 在本机跑同一份 `app.py`：手机自己下载、自己生成 PDF，不经过公网服务器。

1. 安装 Termux（F-Droid 或 GitHub 版，别用 Play 商店的旧版）：<https://f-droid.org/packages/com.termux/>
2. 打开 Termux，粘贴执行（复制整行）：

```bash
pkg update -y && pkg install -y python git && git clone https://github.com/sarkstein-afk/jm2pdf.git ~/jm2pdf && cd ~/jm2pdf && python -m venv .venv && .venv/bin/pip install -q -r requirements.txt
```

3. 启动：

```bash
cd ~/jm2pdf && .venv/bin/python app.py
```

4. 手机浏览器打开 <http://127.0.0.1:8765/>，输入 JM 号点「下载 PDF」，完成后浏览器自动弹出下载（PDF 在手机的“下载”目录）。
5. 可选：在页面里用「添加到主屏幕」，以后像 App 一样点开。
6. 下次使用只需要第 3 步；想后台常驻可执行：
   `nohup .venv/bin/python app.py > jm.log 2>&1 &`

> iOS 没法在本机跑 Python 服务：iPhone 上只能用公网站点（登录 → 输 JM 号 → 等它返回 PDF 自动下载）。

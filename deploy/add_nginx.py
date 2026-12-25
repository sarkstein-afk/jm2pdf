from pathlib import Path
import shutil
import subprocess

cfg = Path('/etc/nginx/sites-available/sarkstein')
bak = cfg.with_name('sarkstein.bak-jm2pdf-20261225')
if not bak.exists():
    shutil.copy2(cfg, bak)
text = cfg.read_text(encoding='utf-8')
if '/jm2pdf/' in text:
    print('already configured')
else:
    block = (
        "    location = /jm2pdf { return 308 /jm2pdf/; }\n\n"
        "    location ^~ /jm2pdf/ {\n"
        "        proxy_pass http://127.0.0.1:8765/;\n"
        "        proxy_http_version 1.1;\n"
        "        proxy_set_header Host $host;\n"
        "        proxy_set_header X-Real-IP $remote_addr;\n"
        "        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
        "        proxy_set_header X-Forwarded-Proto $scheme;\n"
        "        proxy_buffering off;\n"
        "        proxy_read_timeout 300s;\n"
        "        proxy_send_timeout 300s;\n"
        "        send_timeout 300s;\n"
        "    }\n\n"
    )
    marker = "    location / {\n        proxy_pass http://127.0.0.1:4174;"
    assert marker in text, 'marker not found'
    text = text.replace(marker, block + marker, 1)
    cfg.write_text(text, encoding='utf-8')
    print('config updated')
subprocess.run(['nginx', '-t'], check=True)
subprocess.run(['systemctl', 'reload', 'nginx'], check=True)
print('nginx reloaded')

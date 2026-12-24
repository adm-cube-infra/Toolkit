#!/bin/bash
set -euo pipefail
trap 'echo CUBE_LINE=$LINENO >&2' ERR
umask 077
cd /root/lab
source ./site
install -m600 posix config guard/
install -m600 portal.secret guard/portal
install -m600 reader.secret reader
install -m600 cube-portal/credentials/smtp guard/smtp
mkdir -p inventory
cut -d: -f1,3 /etc/passwd /etc/group >inventory/m
python3 - <<'PY'
from pathlib import Path
import json
names=set("admin administrator akadmin cubeadmin CUBE_LDAP_READER overleaf-local root user sudo system guest support anonymous".split())
numbers=set()
for f in Path("inventory").glob("*"):
    for row in f.read_text().splitlines():
        name,num=row.split(":")
        names.add(name.lower())
        if 22000<=int(num)<30000: numbers.add(int(num))
Path("reserved.json").write_text(json.dumps(dict(names=sorted(names),numbers=sorted(numbers))))
PY
install -m644 cube-portal/push/events.conf /etc/nginx/conf.d/00-events.conf

usermod -aG cube-policy www-data
nginx -t
systemctl restart nginx
cp -rT cube-portal/edge edge
bash edge/install
install -m644 cube-portal/push/relay.py /usr/local/lib/cube-relay.py
install -d -m755 /etc/cube-policy /usr/local/lib/cube-links
install -m644 native-group /etc/cube-policy/native-group
install -m600 reserved.json /etc/cube-policy/
install -m644 cube-portal/bindings/bridge.py /usr/local/lib/cube-links/
install -m700 cube-portal/bindings/node.py /usr/local/sbin/cube-links-node
install -m644 cube-portal/bindings/cube-links{.socket,@.service,-cleanup.service,-cleanup.timer} cube-portal/policy/cube-directory* /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now cube-directory.socket cube-links.socket
install -d -m755 /etc/cube-policy /etc/cube-links /usr/local/lib/cube-policy /usr/local/share/cube-sessions /usr/local/share/cube-brand
test -e /etc/cube-links/node || ssh-keygen -q -N "" -f /etc/cube-links/node -t ed25519
test -e /etc/cube-links/web || ssh-keygen -q -N "" -f /etc/cube-links/web -t ed25519
test -e /etc/cube-links/toolkit-web || ssh-keygen -q -N "" -f /etc/cube-links/toolkit-web -t ed25519
for file in guard/mail-key guard/slo-console;do test -s "$file" || openssl rand -hex 32 >"$file";done
install -m644 guard/owner /etc/cube-policy/owner
install -m644 cube-portal/domains.env /etc/cube-policy/domains.env
install -m644 cube-portal/policy/*.py cube-portal/policy/applications.json /usr/local/lib/cube-policy/
install -m644 cube-portal/policy/{*.js,*.css,index.html} /usr/local/share/cube-sessions/
cp -r cube-sso/brand/assets/. /usr/local/share/cube-brand/
chmod -R a+rX /usr/local/share/cube-brand
install -m644 cube-portal/enforce/posix.py /usr/local/lib/cube-roles.py
install -m600 cube-portal/web-trust.json /etc/cube-policy/
install -m644 cube-portal/policy/jwks.nginx /etc/nginx/cube-jwks.inc
install -m644 cube-portal/policy/cube-cert* /etc/systemd/system/
install -m644 cube-portal/{policy/cube-policy.service,enforce/cube-roles.service,push/cube-roles.timer} /etc/systemd/system/
install -m644 guard/internal.conf /etc/nginx/conf.d/internal.conf
nginx -t
systemctl reload nginx
sleep 1
curl -fsS https://$M/-/health/ready/ -o /dev/null
python3 - <<'PY'
import json,secrets,sys
from pathlib import Path
sys.path.insert(0,'/usr/local/lib/cube-policy')
import engine as e
p=Path('/etc/cube-policy/nodes.json')
if not p.exists():p.write_text(json.dumps({key:secrets.token_hex(32) for key in e.NODES}))
approved = Path('/etc/cube-policy/approved.json')
if not approved.exists(): approved.write_text(json.dumps({e.OWNER:Path('/root/lab/owner-email').read_text().strip()}))
cfg=dict(revision=1,actor="initial configuration",defaults=e.DEFAULTS,modes=e.DEFAULT_MODES,force={},roles={},users={})
Path('/root/lab/initial.json').write_text(json.dumps(cfg))
PY
chgrp cube-policy /etc/cube-policy/approved.json
chmod 640 /etc/cube-policy/approved.json
cd /usr/local/lib/cube-policy
runuser -u cube-policy -- python3 -c 'import sys,storage,engine;storage.scalar("INSERT INTO revisions VALUES(1,%s) ON CONFLICT DO NOTHING RETURNING revision",(sys.stdin.read(),)) if not storage.scalar("SELECT count(*) FROM revisions") else None;print(engine.read()["revision"])' </root/lab/initial.json
systemctl daemon-reload
systemctl enable --now cube-policy.service cube-links-cleanup.timer cube-cert.socket cube-cert.timer
systemctl start cube-roles.service
systemctl enable --now cube-roles.timer
set -euo pipefail
cd /root/lab
umask 077
python3 - <<'PY'
import secrets,json
from pathlib import Path
p=Path('guard/slo-clients')
if not p.exists():
 tokens={n:secrets.token_hex(32) for n in ['overleaf','cluster','ai']}
 tokens['console']=Path('guard/slo-console').read_text().strip()
 p.write_text(json.dumps(tokens))
PY
install -m644 cube-sso/slo/server.py /usr/local/lib/cube-slo.py
install -m644 cube-portal/enforce/status.py /usr/local/lib/cube-check.py
install -m644 cube-portal/push/hub.py /usr/local/lib/cube-hub.py
install -m644 cube-sso/slo/cube-slo.service cube-portal/enforce/cube-check.service cube-portal/push/cube-push.{socket,service} /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now cube-check cube-slo cube-push.socket cube-push.service
grep -q 'cube-jwks.inc' /etc/nginx/conf.d/cube.conf || sed -i '0,/^ location \/ {/s@^ location / {@ include /etc/nginx/cube-jwks.inc;\n location / {@' /etc/nginx/conf.d/cube.conf
sed -i 's@^ access_log off;@ access_log syslog:server=unix:/run/cube-notify.sock,tag=cube cube_session_marker if=$cube_session_change;@' /etc/nginx/conf.d/cube.conf
nginx -t
systemctl reload nginx
cd /root/lab
cat >/etc/systemd/system/cube-enroll.service <<'UNIT'
[Unit]
Description=Reconcile Cube enrollment
After=postgresql.service
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I /usr/local/lib/cube-policy/provision.py
TimeoutStartSec=300
UMask=0077
UNIT
cat >/etc/systemd/system/cube-enroll.timer <<'UNIT'
[Timer]
OnBootSec=15
OnUnitInactiveSec=4
AccuracySec=1
[Install]
WantedBy=timers.target
UNIT
chmod 644 /etc/systemd/system/cube-enroll.{timer,service}
systemctl daemon-reload
systemctl enable --now cube-enroll.timer
systemctl start cube-enroll.service
systemctl restart cube-push
endpoint=$MGMT
if grep -q '^TRANSPORT = "ip"' cube-portal/policy/engine.py; then endpoint=$M; fi
bash edge/install-addresses controller "$endpoint" "$M" "$ID"

"""Re-pin recovered machines using out-of-band Ed25519 public keys, never network discovery."""
import argparse
from ipaddress import IPv4Address
import json
from pathlib import Path
import subprocess

from host_identity import fingerprint


def parse(lines):
    hosts = {}
    for line in lines:
        ip, typ, data = line.split()
        public = typ + " " + data
        fingerprint(public)
        if ip != str(IPv4Address(ip)) or ip in hosts or public in hosts.values():
            raise ValueError("重复或非法主机")
        hosts[ip] = public
    if not hosts:
        raise ValueError("未指定主机")
    return hosts


RUNNER = """
import json, sys, psycopg
hosts, expected = json.load(sys.stdin)
with psycopg.connect(dbname='cube_portal',host=sys.argv[2],port=sys.argv[1]) as db:
    db.execute("SELECT pg_advisory_xact_lock(71932,11)")
    nodes = db.execute("SELECT id,app->>'instance',host(ip),public_keys->>'host' FROM enrolled WHERE phase IN ('active','maintenance','disabled') ORDER BY id FOR UPDATE").fetchall()
    sites = db.execute("SELECT instance::text,instance::text,host(host),host_key FROM toolkit_admission WHERE phase='linked' ORDER BY instance FOR UPDATE").fetchall()
    rows = [ [kind,*r] for kind,group in [('compute',nodes),('web',sites)] for r in group if r[2] in hosts ]
    if {r[3] for r in rows} != set(hosts):
        raise ValueError('未找到对应的在册实例')
    if expected is not None:
        if rows != expected:
            raise ValueError('登记信息已改变，请重新核对')
        for kind,ref,uid,ip,old in rows:
            if kind=='compute':
                db.execute("UPDATE enrolled SET public_keys=jsonb_set(public_keys,'{host}',to_jsonb(%s::text)) WHERE id=%s",(hosts[ip],ref))
            else:
                db.execute('UPDATE toolkit_admission SET host_key=%s WHERE instance=%s',(hosts[ip],uid))
    print(json.dumps(rows))
"""


def run(ctx, args):
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("file", type=Path)
    opts = parser.parse_args(args)
    if ctx.kind != "management" or ctx.state.get("status") != "running":
        raise ValueError("请先启动管理端")
    ctx.module.verify(ctx)
    hosts = parse(opts.file.read_text().splitlines())

    def query(expected):
        raw = subprocess.check_output(["runuser", "-u", "postgres", "--", "python3", "-I",
                                       "-c", RUNNER, ctx.module.PORT,
                                       "/var/lib/cube-portal-socket" if ctx.state.get("pg_container") else "/run/postgresql"],
                                      input=json.dumps([hosts, expected]), cwd="/", text=True)
        return json.loads(raw)

    rows = query(None)
    for kind, ref, uid, ip, old in rows:
        print(kind, uid, ip, fingerprint(old), "→", fingerprint(hosts[ip]))
    if opts.check:
        return
    if input("已通过控制台逐项核对新指纹，输入管理端 UUID 确认：").strip() != ctx.instance:
        raise ValueError("已取消")
    query(rows)
    try:
        subprocess.run(["python3", "-I", "/usr/local/lib/cube-policy/provision.py",
                        "--refresh-host-keys"], check=True, cwd="/")
    except subprocess.CalledProcessError as e:
        raise RuntimeError("登记已更新，SSH 信任表刷新失败，请排除未完成接入并再次执行") from e
    print("已更新", len(rows), "个实例的 SSH 主机身份")

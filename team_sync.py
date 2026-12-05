#!/usr/bin/env python3
"""
team_sync.py  —  Calitoy single-team inventory & reconciliation.

Goal: make the SuperComputer and the OVH VPS (core8) run as ONE team.
Each run:
  1. Inventories THIS SuperComputer (services, domains, projects, repos, ports, deployed apps).
  2. Writes a manifest the OVH team can read.
  3. Pushes our manifest to core8 and pulls core8's manifest back (two-way exchange).
  4. Builds a combined "single-team board" (JSON + Markdown) listing what each
     machine runs and — crucially — what one side has that the other doesn't know about.
  5. Publishes the board to GitHub so nothing is ever lost.

Pure stdlib. Degrades gracefully: if core8 is unreachable, it still produces the
SuperComputer side and records the exchange status so the gap is visible, never silent.
"""
import json, os, re, subprocess, sys, datetime, glob, socket

ROOT = os.path.dirname(os.path.abspath(__file__))
MAN = os.path.join(ROOT, "manifests")
LOGS = os.path.join(ROOT, "logs")
for d in (MAN, LOGS):
    os.makedirs(d, exist_ok=True)

NOW = datetime.datetime.now(datetime.timezone.utc)
STAMP = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
LOG = os.path.join(LOGS, "team_sync.log")


def log(msg):
    line = f"[{STAMP}] {msg}"
    print(line)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except Exception as e:
        return 1, "", str(e)


def load_config():
    cfg = {}
    path = os.path.join(ROOT, "config.env")
    if os.path.exists(path):
        for ln in open(path):
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                cfg[k.strip()] = v.strip()
    return cfg


# ---------------------------------------------------------------- inventory
def inv_services():
    """User-facing systemd services (app deployments)."""
    rc, out, _ = run("systemctl list-units --type=service --state=running --no-legend --no-pager")
    svcs = []
    for ln in out.splitlines():
        name = ln.split()[0] if ln.split() else ""
        if not name.endswith(".service"):
            continue
        # keep app-ish units, skip core OS ones
        if re.search(r"(calitoy|kurced|rallypoint|kaicred|mvapp|stem|veil|cine|stamp|orgchart|video|music|haveyour|team-sync)", name, re.I):
            svcs.append(name)
    return sorted(set(svcs))


def inv_nginx_domains():
    domains = set()
    valid = re.compile(r"^(?:\*\.)?(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$", re.I)
    for conf in glob.glob("/etc/nginx/conf.d/*.conf"):
        try:
            txt = open(conf).read()
        except Exception:
            continue
        # Strip comments line-by-line so documentation text is never parsed.
        lines = []
        for line in txt.splitlines():
            line = re.sub(r"#.*$", "", line)
            lines.append(line)
        clean = "\n".join(lines)
        for m in re.findall(r"\bserver_name\s+([^;{}]+);", clean):
            for d in m.split():
                d = d.strip().lower()
                if d in ("_", "localhost") or d.endswith(".vm.internal"):
                    continue
                if valid.match(d):
                    domains.add(d)
    return sorted(domains)


def inv_projects():
    projs = []
    for p in sorted(glob.glob("/home/ubuntu/*")):
        if not os.path.isdir(p):
            continue
        name = os.path.basename(p)
        if (name.startswith(".") or name.startswith("$") or
                name in ("screenshots", "Uploads", "skills", "conversation_skills",
                         "__pycache__", "public", "inbox", "comms", "shared",
                         "Downloads", "Downloads-2", "diag", "pm_runs", "mini_tasks")):
            continue
        entry = {"name": name, "path": p, "git_remote": None, "branch": None}
        gitdir = os.path.join(p, ".git")
        if os.path.isdir(gitdir):
            rc, out, _ = run(f"git -C '{p}' config --get remote.origin.url")
            if out:
                entry["git_remote"] = re.sub(r"//[^@]*@", "//", out)  # strip creds
            rc, br, _ = run(f"git -C '{p}' rev-parse --abbrev-ref HEAD")
            entry["branch"] = br or None
        projs.append(entry)
    return projs


def inv_ports():
    rc, out, _ = run("ss -ltnH 2>/dev/null")
    ports = set()
    for ln in out.splitlines():
        m = re.search(r":(\d+)\s", ln)
        if m:
            ports.add(int(m.group(1)))
    return sorted(ports)


def inv_hostnames():
    """Public hostnames routed to this VM, via the metadata service."""
    try:
        tok = run('curl -s -X PUT "http://169.254.169.254/latest/api/token" -H "X-abacus-vm-metadata-token-ttl-seconds: 600"')[1]
        ud = run(f'curl -s -H "X-abacus-vm-metadata-token: {tok}" http://169.254.169.254/latest/user-data')[1]
        data = json.loads(ud)
        return data.get("http_ingress_settings", {}).get("hostnames", [])
    except Exception as e:
        log(f"hostnames lookup failed: {e}")
        return []


def build_local_manifest():
    return {
        "machine": "supercomputer",
        "role": "Abacus.AI SuperComputer (agent build/host VM)",
        "hostname": socket.gethostname(),
        "generated_at": STAMP,
        "services": inv_services(),
        "public_hostnames": inv_hostnames(),
        "nginx_domains": inv_nginx_domains(),
        "projects": inv_projects(),
        "listening_ports": inv_ports(),
    }


# ---------------------------------------------------------------- core8 exchange
def core8_exchange(cfg, local_path):
    host = cfg.get("CORE8_HOST"); user = cfg.get("CORE8_USER", "root")
    port = cfg.get("CORE8_SSH_PORT", "22"); key = cfg.get("CORE8_KEY")
    rdir = cfg.get("CORE8_REMOTE_DIR", "/root/team-sync")
    status = {"attempted": True, "reachable": False, "pushed": False,
              "pulled": False, "remote_manifest": None, "error": None}
    if not (host and key and os.path.exists(key)):
        status.update(attempted=False, error="core8 host/key not configured or key missing")
        log(f"core8: skipped — {status['error']}")
        return status
    base = (f"ssh -n -i {key} -p {port} -o BatchMode=yes "
            f"-o StrictHostKeyChecking=no -o ConnectTimeout=15")
    rc, out, err = run(f"{base} {user}@{host} 'echo OK; mkdir -p {rdir}/incoming {rdir}/outgoing'", timeout=30)
    if rc != 0 or "OK" not in out:
        status["error"] = f"ssh auth/connect failed: {err or out or rc}"
        log(f"core8: unreachable — {status['error']}")
        return status
    status["reachable"] = True
    # push our manifest
    scp = (f"scp -i {key} -P {port} -o BatchMode=yes -o StrictHostKeyChecking=no "
           f"-o ConnectTimeout=15 '{local_path}' {user}@{host}:{rdir}/incoming/supercomputer.json")
    rc, _, err = run(scp, timeout=30)
    status["pushed"] = (rc == 0)
    if rc != 0:
        log(f"core8: push failed — {err}")
    # ask core8 for its manifest: prefer its own generator, else any manifest it has
    gen = (f"{base} {user}@{host} 'if [ -x {rdir}/core8_inventory.sh ]; then "
           f"{rdir}/core8_inventory.sh > {rdir}/outgoing/core8.json 2>/dev/null; fi; "
           f"cat {rdir}/outgoing/core8.json 2>/dev/null || cat {rdir}/core8.json 2>/dev/null'")
    rc, out, err = run(gen, timeout=45)
    if rc == 0 and out.strip():
        try:
            status["remote_manifest"] = json.loads(out)
            status["pulled"] = True
            with open(os.path.join(MAN, "core8_inventory.json"), "w") as f:
                json.dump(status["remote_manifest"], f, indent=2)
        except Exception as e:
            status["error"] = f"core8 manifest not valid JSON ({e})"
            log(f"core8: {status['error']}")
    else:
        status["error"] = "core8 has no inventory yet (deploy core8_inventory.sh there)"
        log(f"core8: {status['error']}")
    return status


# ---------------------------------------------------------------- combined board
def build_board(local, core8_status):
    remote = core8_status.get("remote_manifest")
    local_domains = set(local["nginx_domains"]) | set(local["public_hostnames"])
    board = {
        "generated_at": STAMP,
        "team": "Calitoy — single team",
        "exchange": {k: core8_status[k] for k in
                     ("attempted", "reachable", "pushed", "pulled", "error")},
        "supercomputer": local,
        "core8": remote,
        "gaps": {},
    }
    if remote:
        remote_domains = set(remote.get("nginx_domains", [])) | set(remote.get("public_hostnames", []))
        board["gaps"] = {
            "supercomputer_has_core8_missing": sorted(local_domains - remote_domains),
            "core8_has_supercomputer_missing": sorted(remote_domains - local_domains),
        }
    else:
        board["gaps"] = {
            "supercomputer_has_core8_missing": "unknown — core8 inventory not received",
            "core8_has_supercomputer_missing": "unknown — core8 inventory not received",
        }
    return board


def render_md(board):
    sc = board["supercomputer"]; c8 = board["core8"]; ex = board["exchange"]
    L = []
    L.append("# Calitoy — Single Team Board")
    L.append(f"\n_Last sync: {board['generated_at']}_\n")
    L.append("## Exchange status")
    rs = "✅ reachable" if ex["reachable"] else "❌ NOT reachable"
    L.append(f"- SuperComputer ⇄ core8 (OVH): **{rs}**")
    L.append(f"- Pushed our manifest to core8: {'yes' if ex['pushed'] else 'no'}")
    L.append(f"- Received core8 manifest: {'yes' if ex['pulled'] else 'no'}")
    if ex.get("error"):
        L.append(f"- Note: {ex['error']}")
    L.append("\n## What each machine runs")
    L.append("\n### SuperComputer")
    L.append(f"- Services: {len(sc['services'])} — {', '.join(sc['services']) or 'none detected'}")
    L.append(f"- Domains: {', '.join(sorted(set(sc['nginx_domains']) | set(sc['public_hostnames']))) or 'none'}")
    L.append(f"- Projects: {', '.join(p['name'] for p in sc['projects']) or 'none'}")
    if c8:
        L.append("\n### core8 (OVH VPS)")
        L.append(f"- Services: {', '.join(c8.get('services', [])) or 'none reported'}")
        L.append(f"- Domains: {', '.join(sorted(set(c8.get('nginx_domains', [])) | set(c8.get('public_hostnames', [])))) or 'none reported'}")
        L.append(f"- Projects: {', '.join(p.get('name','?') for p in c8.get('projects', [])) or 'none reported'}")
    else:
        L.append("\n### core8 (OVH VPS)")
        L.append("- _No inventory received yet. Deploy `core8_inventory.sh` on core8 and authorize the SSH key so the OVH team's machine reports back._")
    L.append("\n## Gaps — what one side doesn't know about")
    g = board["gaps"]
    L.append(f"- On SuperComputer but not on core8: {g['supercomputer_has_core8_missing']}")
    L.append(f"- On core8 but not on SuperComputer: {g['core8_has_supercomputer_missing']}")
    L.append("\n---\n_Generated by team-sync. Edit `config.env` to change core8/GitHub settings._")
    return "\n".join(L)


def publish_git(cfg):
    if cfg.get("GIT_PUBLISH") != "1":
        return
    repo = cfg.get("TEAM_REPO")
    if not repo:
        return
    # read PAT from secrets (never print it)
    try:
        d = json.load(open("/home/ubuntu/.config/abacusai_auth_secrets.json"))
        s = (d.get("github pat") or d.get("github"))["secrets"]
        pat = s.get("token", {}).get("value", "")
    except Exception as e:
        log(f"git publish: cannot read PAT ({e})"); return
    if not pat:
        log("git publish: no PAT"); return
    pub = os.path.join(ROOT, "publish")
    os.makedirs(pub, exist_ok=True)
    url = f"https://{cfg.get('GIT_NAME','JoS727')}:{pat}@github.com/{repo}.git"
    if not os.path.isdir(os.path.join(pub, ".git")):
        run(f"git -C '{pub}' init -q")
        run(f"git -C '{pub}' remote add origin '{url}'")
        run(f"git -C '{pub}' fetch -q origin main && git -C '{pub}' checkout -q -B main origin/main", timeout=40)
    else:
        run(f"git -C '{pub}' remote set-url origin '{url}'")
    # Always make sure the working branch is main (git init may default to master).
    run(f"git -C '{pub}' checkout -q -B main")
    for fn in ("combined_board.json", "SINGLE_TEAM_BOARD.md",
               "supercomputer_inventory.json"):
        src = os.path.join(MAN, fn)
        if os.path.exists(src):
            run(f"cp '{src}' '{os.path.join(pub, fn)}'")
    c8 = os.path.join(MAN, "core8_inventory.json")
    if os.path.exists(c8):
        run(f"cp '{c8}' '{os.path.join(pub, 'core8_inventory.json')}'")
    run(f"git -C '{pub}' add -A")
    rc, out, _ = run(f"git -C '{pub}' -c user.email='{cfg.get('GIT_EMAIL')}' "
                     f"-c user.name='{cfg.get('GIT_NAME')}' commit -q -m 'team-sync board {STAMP}'")
    rc, out, err = run(f"git -C '{pub}' push -u origin main", timeout=60)
    # scrub token from remote on disk
    run(f"git -C '{pub}' remote set-url origin 'https://github.com/{repo}.git'")
    log("git publish: pushed board" if rc == 0 else f"git publish: push note — {err or out}")


def main():
    cfg = load_config()
    log("=== team-sync run start ===")
    local = build_local_manifest()
    local_path = os.path.join(MAN, "supercomputer_inventory.json")
    with open(local_path, "w") as f:
        json.dump(local, f, indent=2)
    log(f"local manifest: {len(local['services'])} services, "
        f"{len(local['nginx_domains'])} domains, {len(local['projects'])} projects")
    core8_status = core8_exchange(cfg, local_path)
    board = build_board(local, core8_status)
    with open(os.path.join(MAN, "combined_board.json"), "w") as f:
        json.dump(board, f, indent=2)
    md = render_md(board)
    with open(os.path.join(MAN, "SINGLE_TEAM_BOARD.md"), "w") as f:
        f.write(md)
    publish_git(cfg)
    log("=== team-sync run done ===")


if __name__ == "__main__":
    main()

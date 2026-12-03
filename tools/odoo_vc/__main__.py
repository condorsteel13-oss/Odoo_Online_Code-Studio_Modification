"""odoo-vc: version Odoo Online customizations (Studio + custom code) in git.

    odoo-vc check   [--db NAME]...            auth + access probe, no git
    odoo-vc sync    [--db NAME]... [--dry-run] [--push] [--allow-public]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tomllib
import urllib.request
from pathlib import Path

from .client import OdooClient
from .sync import DbSync

DEFAULTS = {
    "custom_modules": ["studio_customization", "__export__", "__custom__"],
    "include_modified_standard": True,
    "redact": True,
    "author_email": "noreply",   # "login" = use the Odoo login as git email
}


def repo_root() -> Path:
    out = subprocess.run(["git", "rev-parse", "--show-toplevel"], text=True, capture_output=True)
    if out.returncode != 0:
        sys.exit("odoo-vc must run inside the git repository")
    return Path(out.stdout.strip())


def load_config(path: Path) -> dict:
    if not path.exists():
        sys.exit(f"config not found: {path} (copy odoo_vc.example.toml to odoo_vc.toml)")
    with path.open("rb") as f:
        cfg = tomllib.load(f)
    if not cfg.get("databases"):
        sys.exit("config has no [[databases]] entries")
    names = [d.get("name") for d in cfg["databases"]]
    if len(set(names)) != len(names) or not all(names):
        sys.exit("every [[databases]] entry needs a unique 'name'")
    return cfg


def api_key(db: dict) -> str:
    """Env var first, then macOS Keychain. Never from the config file."""
    if "api_key" in db:
        sys.exit(f"[{db['name']}] remove 'api_key' from the config: keys must not live in files")
    env = db.get("api_key_env") or f"ODOO_KEY_{db['name'].upper().replace('-', '_')}"
    if os.environ.get(env):
        return os.environ[env]
    service = db.get("keychain_service", "odoo-vc")
    r = subprocess.run(["security", "find-generic-password", "-s", service, "-a", db["db"], "-w"],
                       text=True, capture_output=True) if sys.platform == "darwin" else None
    if r is not None and r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip()
    sys.exit(f"[{db['name']}] no API key: set ${env} or add a Keychain item "
             f"(security add-generic-password -s {service} -a {db['db']} -w)")


def remote_is_public(root: Path) -> bool | None:
    url = subprocess.run(["git", "remote", "get-url", "origin"], cwd=root, text=True,
                         capture_output=True).stdout.strip()
    if "github.com" not in url:
        return None
    slug = url.split("github.com")[-1].lstrip(":/").removesuffix(".git")
    try:
        req = urllib.request.Request(f"https://api.github.com/repos/{slug}",
                                     headers={"Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return not json.load(r).get("private", True)
    except Exception as e:
        # 404 unauthenticated = private repo; anything else = unknown
        return False if "404" in str(e) else None


def lock(root: Path):
    p = root / ".git" / "odoo_vc.lock"
    try:
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        sys.exit(f"another odoo-vc run holds {p} (delete it if stale)")
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    return p


def selected(cfg, names):
    dbs = cfg["databases"]
    if names:
        unknown = set(names) - {d["name"] for d in dbs}
        if unknown:
            sys.exit(f"unknown database(s): {', '.join(sorted(unknown))}")
        dbs = [d for d in dbs if d["name"] in names]
    return [d for d in dbs if d.get("enabled", True)]


def client_for(db) -> OdooClient:
    return OdooClient(db["url"], db["db"], db["login"], api_key(db))


def cmd_check(cfg, args):
    ok = True
    for db in selected(cfg, args.db):
        c = client_for(db)
        try:
            uid = c.authenticate()
            v = c.version().get("server_version")
            probes = {m: c.has_model(m) for m in (
                "ir.actions.server.history", "base.automation", "mail.template", "mail.tracking.value")}
            history = None
            if probes["ir.actions.server.history"]:
                try:
                    history = c.call("ir.actions.server.history", "search_count", [[]])
                except Exception:
                    history = None
            print(f"[{db['name']}] OK uid={uid} version={v} models={probes} "
                  f"code_history_entries={history}")
            if probes["ir.actions.server.history"] and history is None:
                print(f"[{db['name']}]   ! code history not readable: the API user needs "
                      "Settings / Administration rights")
        except Exception as e:
            ok = False
            print(f"[{db['name']}] FAILED: {e}")
    return 0 if ok else 1


def cmd_sync(cfg, args):
    root = repo_root()
    defaults = {**DEFAULTS, **cfg.get("defaults", {})}
    lk = None if args.dry_run else lock(root)
    try:
        results = []
        for db in selected(cfg, args.db):
            print(f"[{db['name']}] syncing {db['url']} ({db['db']}) ...")
            s = DbSync(client_for(db), db, defaults, root, dry_run=args.dry_run).run()
            results.append(s)
            print(f"[{db['name']}] {s['items']} records, {s['events']} events, "
                  f"{s['commits']} commits, {s['removed']} files removed, "
                  f"{s['redactions']} secrets redacted")
        if args.push and not args.dry_run:
            public = remote_is_public(root)
            if public is not False and not args.allow_public:
                why = "is PUBLIC" if public else "visibility could not be confirmed"
                sys.exit(f"refusing to push: origin {why}. Make it private, or pass --allow-public.")
            branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root,
                                    text=True, capture_output=True).stdout.strip()
            subprocess.run(["git", "push", "origin", branch], cwd=root, check=True)
        return 0
    finally:
        if lk and lk.exists():
            lk.unlink()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="odoo-vc", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None, help="path to odoo_vc.toml (default: repo root)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "sync"):
        p = sub.add_parser(name)
        p.add_argument("--db", action="append", help="database 'name' from the config (repeatable)")
        if name == "sync":
            p.add_argument("--dry-run", action="store_true", help="print the commits, change nothing")
            p.add_argument("--push", action="store_true", help="push after a successful sync")
            p.add_argument("--allow-public", action="store_true", help="allow pushing to a public repo")
    args = ap.parse_args(argv)
    cfg = load_config(Path(args.config) if args.config else repo_root() / "odoo_vc.toml")
    return {"check": cmd_check, "sync": cmd_sync}[args.cmd](cfg, args)


if __name__ == "__main__":
    sys.exit(main())

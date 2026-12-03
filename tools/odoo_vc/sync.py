"""Turn an Odoo database's customizations + change history into git commits.

History sources, most to least precise:
  1. ir.actions.server.history   every code version of server actions / crons,
                                 with date and user (Odoo keeps the last 100).
  2. mail.tracking.value         chatter-tracked changes on base.automation
                                 (name, model, trigger, domains, ...), dated.
                                 Recorded as empty commits: Odoo stores labels,
                                 not field values, so files are not rewritten.
  3. ir.ui.view.arch_prev        ONE previous arch per view, time unknown.
  4. write_date / write_uid      current state of every record.

Every event becomes one commit whose author is the Odoo user and whose author
date is the Odoo timestamp (UTC). The committer is whoever runs the sync.
A watermark file per database makes re-runs incremental and idempotent.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .collect import Collector, Item, KINDS
from .redact import redact

STATE_FILE = ".odoo_vc_state.json"
BOT = -1  # author_uid for commits made by the tool itself
INDEX_FILE = "README.md"


@dataclass
class Event:
    date: str                       # "YYYY-MM-DD HH:MM:SS" UTC
    prio: int                       # tie-break: history(0) < tracking(1) < current(2)
    seq: int
    author_uid: int | None
    subject: str
    files: dict = field(default_factory=dict)     # relpath -> text | None (delete)
    trailers: dict = field(default_factory=dict)
    body: list = field(default_factory=list)
    allow_empty: bool = False
    item: Item | None = None


class Git:
    def __init__(self, root: Path, dry_run: bool = False):
        self.root = root
        self.dry = dry_run

    def run(self, *args, env=None, check=True) -> str:
        e = dict(os.environ)
        e.update(env or {})
        r = subprocess.run(["git", *args], cwd=self.root, env=e, text=True,
                           capture_output=True)
        if check and r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
        return r.stdout

    def dirty(self, path: str) -> str:
        return self.run("status", "--porcelain", "--", path)

    def staged_changes(self) -> bool:
        return subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=self.root).returncode == 1

    def tracked(self, path: str) -> list[str]:
        return [p for p in self.run("ls-files", "--", path).splitlines() if p]

    def commit(self, message: str, author: tuple[str, str], date: str, allow_empty=False):
        env = {"GIT_AUTHOR_NAME": author[0], "GIT_AUTHOR_EMAIL": author[1],
               "GIT_AUTHOR_DATE": f"{date.replace(' ', 'T')}+0000"}
        args = ["commit", "--quiet", "-F", "-"]
        if allow_empty:
            args.insert(1, "--allow-empty")
        e = dict(os.environ)
        e.update(env)
        r = subprocess.run(["git", *args], cwd=self.root, env=e, text=True,
                           input=message, capture_output=True)
        if r.returncode != 0:
            raise RuntimeError(f"git commit failed: {r.stderr.strip() or r.stdout.strip()}")


class DbSync:
    def __init__(self, client, db_cfg: dict, defaults: dict, repo: Path,
                 dry_run=False, log=print):
        self.c = client
        self.folder = db_cfg["name"]
        self.cfg = {**defaults, **db_cfg}
        self.repo = repo
        self.git = Git(repo, dry_run)
        self.dry = dry_run
        self.log = log
        self.db_dir = f"databases/{self.folder}"
        self.email_mode = self.cfg.get("author_email", "noreply")
        self.users: dict[int, tuple[str, str]] = {}
        self._seq = 0
        self.history_redactions = 0

    # -- helpers ----------------------------------------------------------
    def _next(self) -> int:
        self._seq += 1
        return self._seq

    def _abs(self, rel: str) -> Path:
        return self.repo / rel

    def _read_tree(self, rel: str) -> str | None:
        p = self._abs(rel)
        return p.read_text(encoding="utf-8") if p.exists() else None

    def load_state(self) -> dict:
        txt = self._read_tree(f"{self.db_dir}/{STATE_FILE}")
        return json.loads(txt) if txt else {}

    def author(self, uid: int | None) -> tuple[str, str]:
        if uid == BOT:
            return ("odoo-vc", "odoo-vc@users.noreply.invalid")
        if not uid:
            return ("Odoo (unknown user)", f"unknown@{self.folder}.odoo.invalid")
        name, login = self.users.get(uid, (f"Odoo user {uid}", ""))
        if self.email_mode == "login" and "@" in login:
            return (name, login)
        return (name, f"uid{uid}@{self.folder}.odoo.invalid")

    def load_users(self, uids):
        uids = sorted({u for u in uids if u and u > 0})
        if not uids:
            return
        rows = self.c.call("res.users", "read", [uids], {"fields": ["name", "login"],
                                                          "context": {"active_test": False}})
        self.users = {r["id"]: (r["name"], r["login"]) for r in rows}

    def message(self, ev: Event) -> str:
        lines = [ev.subject, ""]
        if ev.body:
            lines += ev.body + [""]
        tr = {"Odoo-Database": self.folder, **ev.trailers}
        if ev.item:
            tr.setdefault("Odoo-Model", ev.item.odoo_model)
            tr.setdefault("Odoo-Record", str(ev.item.rec_id))
            if ev.item.xmlid:
                tr.setdefault("Odoo-Xmlid", ev.item.xmlid)
        lines += [f"{k}: {v}" for k, v in tr.items()]
        return "\n".join(lines) + "\n"

    def _subject(self, it: Item, what: str) -> str:
        return f"[{self.folder}] {it.model or '_global'}/{it.kind}: {it.name} ({it.rec_id}) - {what}"

    # -- event builders ---------------------------------------------------
    def history_events(self, col: Collector, state: dict) -> tuple[list[Event], int]:
        wm = int(state.get("sa_history_id", 0))
        if not col.sa_history_available:
            return [], wm
        by_sa = {it.extra["sa_id"]: it for it in col.items.values() if "sa_id" in it.extra}
        if not by_sa:
            return [], wm
        rows = self.c.search_read_all("ir.actions.server.history",
                                      [("id", ">", wm), ("action_id", "in", sorted(by_sa))],
                                      ["action_id", "code", "create_date", "create_uid"], order="id")
        events = []
        for r in rows:
            it = by_sa.get(r["action_id"][0])
            if not it or r.get("code") is None:
                continue
            code = r["code"] or ""
            if col.do_redact:
                code, n = redact(code)
                self.history_redactions += n
            path = it.stem(self.folder) + ".py"
            events.append(Event(
                date=r["create_date"], prio=0, seq=self._next(),
                author_uid=(r.get("create_uid") or [0])[0],
                subject=self._subject(it, "code revision"),
                files={path: code if code.endswith("\n") or not code else code + "\n"},
                trailers={"Odoo-Source": f"ir.actions.server.history#{r['id']}"}, item=it))
        top = self.c.call("ir.actions.server.history", "search", [[]], {"order": "id desc", "limit": 1})
        return events, max([wm] + top)

    def tracking_events(self, col: Collector, state: dict) -> tuple[list[Event], int]:
        wm = int(state.get("tracking_message_id", 0))
        autos = {it.rec_id: it for it in col.items.values() if it.kind == "automations"}
        if not autos or not self.c.has_model("mail.tracking.value"):
            return [], wm
        try:
            msgs = self.c.search_read_all(
                "mail.message",
                [("model", "=", "base.automation"), ("res_id", "in", sorted(autos)),
                 ("id", ">", wm), ("tracking_value_ids", "!=", False)],
                ["date", "create_uid", "res_id", "tracking_value_ids"], order="id")
            tv_ids = sorted({t for m in msgs for t in m["tracking_value_ids"]})
            tvs = {}
            if tv_ids:
                cols = self.c.existing("mail.tracking.value", [
                    "field_id", "old_value_char", "new_value_char", "old_value_text", "new_value_text",
                    "old_value_integer", "new_value_integer", "old_value_float", "new_value_float",
                    "old_value_datetime", "new_value_datetime"])
                for t in self.c.call("mail.tracking.value", "read", [tv_ids], {"fields": cols}):
                    tvs[t["id"]] = t
        except Exception as e:
            self.log(f"  ! automation tracking skipped ({e})")
            return [], wm
        events = []
        for m in msgs:
            it = autos[m["res_id"]]
            body = []
            for tid in m["tracking_value_ids"]:
                t = tvs.get(tid)
                if not t:
                    continue
                label = t["field_id"][1] if t.get("field_id") else "?"
                old = new = None
                for kind in ("char", "text", "integer", "float", "datetime"):
                    o, n = t.get(f"old_value_{kind}"), t.get(f"new_value_{kind}")
                    if o not in (None, False, "") or n not in (None, False, ""):
                        old, new = o, n
                        break
                o_txt, n_txt = str(old if old not in (None, False) else "∅"), str(new if new not in (None, False) else "∅")
                if col.do_redact:
                    o_txt, _ = redact(o_txt)
                    n_txt, _ = redact(n_txt)
                body.append(f"- {label}: {o_txt} -> {n_txt}")
            if not body:
                continue
            events.append(Event(
                date=m["date"], prio=1, seq=self._next(), author_uid=(m.get("create_uid") or [0])[0],
                subject=self._subject(it, "settings changed (chatter tracking)"), body=body,
                trailers={"Odoo-Source": f"mail.message#{m['id']}"}, allow_empty=True, item=it))
        return events, max([wm] + [m["id"] for m in msgs])

    def arch_prev_events(self, col: Collector, first_run: bool, seen: dict) -> list[Event]:
        events = []
        for it in col.items.values():
            prev = it.extra.get("arch_prev")
            if not prev:
                continue
            path = it.stem(self.folder) + ".xml"
            current = it.files.get(path)
            if prev == current:
                continue
            if first_run:
                date, what = it.create_date, "earlier arch (exact edit time unknown; dated at record creation)"
            else:
                # only if the view was written since the last sync, and that
                # previous arch is not what we already have in git
                if it.write_date <= seen.get(str(it.rec_id), "") or prev == self._read_tree(path):
                    continue
                date, what = it.write_date, "intermediate arch (exact edit time unknown)"
            events.append(Event(date=date, prio=0, seq=self._next(), author_uid=None,
                                subject=self._subject(it, what), files={path: prev},
                                trailers={"Odoo-Source": "ir.ui.view.arch_prev"}, item=it))
        return events

    def current_events(self, col: Collector) -> list[Event]:
        events = []
        for it in col.items.values():
            tr = {"Odoo-Source": "current state", "Odoo-Origin": it.origin,
                  "Odoo-Created": f"{it.create_date} UTC"}
            if it.redactions:
                tr["Odoo-Redactions"] = str(it.redactions)
            events.append(Event(date=it.write_date or it.create_date, prio=2, seq=self._next(),
                                author_uid=it.write_uid, subject=self._subject(it, "last modified"),
                                files=dict(it.files), trailers=tr, item=it))
        return events

    # -- apply ------------------------------------------------------------
    def _stale_siblings(self, it: Item) -> list[str]:
        """Files of the same record under an old name/model (renames)."""
        base = self._abs(self.db_dir)
        if not base.exists():
            return []
        out = []
        for p in base.glob(f"*/{it.kind}/{it.rec_id}__*"):
            rel = p.relative_to(self.repo).as_posix()
            if rel not in it.files:
                out.append(rel)
        return out

    def apply(self, ev: Event) -> bool:
        files = dict(ev.files)
        if ev.item and ev.prio == 2:
            for rel in self._stale_siblings(ev.item):
                files.setdefault(rel, None)
        for rel, content in files.items():
            p = self._abs(rel)
            if content is None:
                if p.exists():
                    p.unlink()
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
        self.git.run("add", "-A", "--", self.db_dir)
        if not self.git.staged_changes() and not ev.allow_empty:
            return False
        self.git.commit(self.message(ev), self.author(ev.author_uid), ev.date, ev.allow_empty)
        return True

    def run(self) -> dict:
        if not self.dry and self.git.dirty(self.db_dir):
            raise RuntimeError(f"{self.db_dir} has uncommitted changes; commit or stash them first")
        state = self.load_state()
        first_run = not state
        col = Collector(self.c, self.folder, self.cfg)
        items = col.run()
        for w in col.warnings:
            self.log(f"  ! {w}")

        hist, sa_wm = self.history_events(col, state)
        trk, msg_wm = self.tracking_events(col, state)
        current = self.current_events(col)
        # Fold "current state" into the newest code revision when it is the same
        # save (same timestamp + user): one commit per real change.
        last_rev = {}
        for e in hist:
            last_rev[e.item.key] = e
        kept = []
        for e in current:
            rev = last_rev.get(e.item.key)
            if rev and rev.date == e.date and rev.author_uid == e.author_uid:
                rev.files.update(e.files)
                rev.trailers = {**e.trailers, "Odoo-Source": rev.trailers["Odoo-Source"]}
                rev.prio = 2
                rev.subject = self._subject(e.item, "code revision")
            else:
                kept.append(e)
        events = hist + trk + self.arch_prev_events(col, first_run, state.get("view_write_dates", {})) + kept
        events.sort(key=lambda e: (e.date or "", e.prio, e.seq))
        self.load_users([e.author_uid for e in events])

        summary = {"db": self.folder, "items": len(items), "events": len(events), "commits": 0,
                   "removed": 0, "redactions": sum(i.redactions for i in items.values()) + self.history_redactions,
                   "by_kind": {k: sum(1 for i in items.values() if i.kind == k) for k in KINDS}}
        if self.dry:
            for e in events:
                self.log(f"  {e.date}  {self.author(e.author_uid)[0]:<24} {e.subject}")
            return summary

        for e in events:
            summary["commits"] += self.apply(e)

        # records deleted in Odoo
        produced = {rel for it in items.values() for rel in it.files}
        keep = {f"{self.db_dir}/{STATE_FILE}", f"{self.db_dir}/{INDEX_FILE}"}
        gone = [p for p in self.git.tracked(self.db_dir) if p not in produced and p not in keep]
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        if gone:
            body = [f"- {p}" for p in sorted(gone)]
            ev = Event(date=now, prio=3, seq=self._next(), author_uid=BOT,
                       subject=f"[{self.folder}] removed {len(gone)} file(s) no longer in Odoo",
                       files={p: None for p in gone}, body=body,
                       trailers={"Odoo-Source": "deletion detected at sync"})
            summary["commits"] += self.apply(ev)
            summary["removed"] = len(gone)

        version = ""
        try:
            version = str(self.c.version().get("server_version", ""))
        except Exception:
            pass
        new_state = {"sa_history_id": sa_wm, "tracking_message_id": msg_wm,
                     "odoo_version": version, "format": 1,
                     "view_write_dates": {str(i.rec_id): i.write_date for i in items.values()
                                          if i.kind in ("views", "templates")}}
        ev = Event(date=now, prio=4, seq=self._next(), author_uid=BOT,
                   subject=f"[{self.folder}] update index and sync watermark",
                   files={f"{self.db_dir}/{STATE_FILE}": json.dumps(new_state, indent=2, sort_keys=True) + "\n",
                          f"{self.db_dir}/{INDEX_FILE}": col.index_markdown(self.cfg.get("label", self.folder))},
                   trailers={"Odoo-Source": "odoo-vc"})
        summary["commits"] += self.apply(ev)
        return summary

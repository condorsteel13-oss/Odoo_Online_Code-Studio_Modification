"""Collect customizations from one Odoo database into in-memory Items.

Layout produced (relative to repo root):
    databases/<db>/<model>/<kind>/<id>__<slug>.<ext>

`kind` is one of KINDS. Big text fields (code, arch, html) go to their own
file so diffs stay readable; everything else goes to a sorted .json sidecar.
Volatile fields (write_date, write_uid, ...) are kept OUT of files: they become
git author/date instead, so an untouched record never produces a diff.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field

from .client import OdooClient
from .redact import redact

KINDS = (
    "views", "templates", "server_actions", "automations", "crons", "fields",
    "reports", "mail_templates", "window_actions", "menus", "record_rules",
)

SYSTEM_UIDS = {1}  # __system__ / OdooBot: installs, upgrades, autovacuum

_VOLATILE = {"id", "create_date", "create_uid", "write_date", "write_uid",
             "display_name", "__last_update"}
_SKIP_PREFIX = ("message_", "activity_", "website_message", "rating_")


def slugify(text: str, maxlen: int = 60) -> str:
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    text = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return (text[:maxlen].rstrip("-")) or "unnamed"


def model_dir(model: str | None) -> str:
    return model if model else "_global"


@dataclass
class Item:
    kind: str
    rec_id: int
    name: str
    model: str            # folder name
    odoo_model: str       # technical model of the record (ir.ui.view, ...)
    files: dict = field(default_factory=dict)   # relpath -> text
    create_date: str = ""
    create_uid: int = 0
    write_date: str = ""
    write_uid: int = 0
    xmlid: str = ""
    origin: str = "custom"  # custom | studio | standard-modified
    redactions: int = 0
    extra: dict = field(default_factory=dict)   # kind-specific data for history

    @property
    def key(self):
        return (self.kind, self.rec_id)

    def stem(self, db_folder: str) -> str:
        return (f"databases/{db_folder}/{model_dir(self.model)}/{self.kind}/"
                f"{self.rec_id}__{slugify(self.name)}")


def dump_json(data) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n"


def _text(s) -> str:
    if not s:
        return ""
    return s if s.endswith("\n") else s + "\n"


class Collector:
    def __init__(self, client: OdooClient, db_folder: str, cfg: dict):
        self.c = client
        self.db_folder = db_folder
        self.custom_modules = set(cfg.get("custom_modules",
                                          ["studio_customization", "__export__", "__custom__"]))
        self.include_modified_standard = cfg.get("include_modified_standard", True)
        self.do_redact = cfg.get("redact", True)
        self.kinds = [k for k in cfg.get("types", KINDS) if k in KINDS]
        self.items: dict[tuple, Item] = {}
        self.warnings: list[str] = []
        self._model_by_id: dict[int, str] | None = None
        self._app_by_model: dict[str, str] = {}
        self.sa_history_available = False
        self.modified_sa_ids: set[int] = set()

    # -- shared lookups ---------------------------------------------------
    def model_by_id(self) -> dict[int, str]:
        if self._model_by_id is None:
            rows = self.c.search_read_all("ir.model", [], ["model", "modules"])
            self._model_by_id = {r["id"]: r["model"] for r in rows}
            self._app_by_model = {r["model"]: (r.get("modules") or "") for r in rows}
        return self._model_by_id

    def app_of(self, model: str) -> str:
        self.model_by_id()
        return self._app_by_model.get(model, "")

    def _m2o_model(self, val) -> str:
        if not val:
            return ""
        return self.model_by_id().get(val[0], "")

    def xmlids(self, model: str, ids) -> dict[int, list[tuple[str, str]]]:
        out: dict[int, list] = {}
        ids = list(ids)
        for i in range(0, len(ids), 1000):
            rows = self.c.call("ir.model.data", "search_read",
                               [[("model", "=", model), ("res_id", "in", ids[i:i + 1000])]],
                               {"fields": ["module", "name", "res_id"]})
            for r in rows:
                out.setdefault(r["res_id"], []).append((r["module"], r["name"]))
        return out

    def classify(self, xml: list[tuple[str, str]]) -> str | None:
        """custom/studio/standard (None = standard)."""
        if not xml:
            return "custom"
        mods = {m for m, _ in xml}
        if mods <= self.custom_modules:
            return "studio" if "studio_customization" in mods else "custom"
        return None

    def stored_fields(self, model: str, exclude=()) -> list[str]:
        f = self.c.fields(model)
        keep = []
        for name, info in f.items():
            if name in _VOLATILE or name in exclude or name.startswith(_SKIP_PREFIX):
                continue
            if not info.get("store", True):
                continue
            if info["type"] in ("binary", "one2many", "properties", "properties_definition"):
                continue
            keep.append(name)
        return sorted(keep)

    def meta(self, model: str, rec: dict, exclude=()) -> dict:
        f = self.c.fields(model)
        out = {}
        for k in sorted(rec):
            if k in _VOLATILE or k in exclude or k not in f:
                continue
            t, v = f[k]["type"], rec[k]
            if t == "many2one":
                v = {"id": v[0], "name": v[1]} if v else None
            elif t in ("many2many", "one2many"):
                v = sorted(v or [])
            out[k] = v
        return out

    def _red(self, item: Item, text: str) -> str:
        if not self.do_redact:
            return text
        text, n = redact(text)
        item.redactions += n
        return text

    def _base_item(self, kind, odoo_model, rec, name, model, xml, origin) -> Item:
        return Item(
            kind=kind, rec_id=rec["id"], name=name or f"{kind}-{rec['id']}", model=model,
            odoo_model=odoo_model,
            create_date=rec.get("create_date") or "", write_date=rec.get("write_date") or "",
            create_uid=(rec.get("create_uid") or [0])[0], write_uid=(rec.get("write_uid") or [0])[0],
            xmlid=",".join(f"{m}.{n}" for m, n in xml), origin=origin)

    def _select(self, odoo_model, domain, extra_standard_ids=()):
        """Return ids of custom records + standard records known to be modified."""
        ids = self.c.call(odoo_model, "search", [domain], {"context": {"active_test": False}})
        xml = self.xmlids(odoo_model, ids)
        chosen = {}
        for i in ids:
            origin = self.classify(xml.get(i, []))
            if origin:
                chosen[i] = origin
            elif self.include_modified_standard and i in extra_standard_ids:
                chosen[i] = "standard-modified"
        return chosen, xml

    def _read(self, odoo_model, ids, fields):
        meta = ["create_date", "create_uid", "write_date", "write_uid"]
        return self.c.search_read_all(odoo_model, [("id", "in", list(ids))],
                                      sorted(set(fields) | set(meta)))

    def add(self, item: Item):
        self.items[item.key] = item

    # -- collectors -------------------------------------------------------
    def run(self) -> dict[tuple, Item]:
        self.model_by_id()
        self.sa_history_available = self.c.has_model("ir.actions.server.history")
        if self.sa_history_available:
            try:
                rows = self.c.call("ir.actions.server.history", "search_read",
                                   [[("create_uid", "not in", list(SYSTEM_UIDS))]],
                                   {"fields": ["action_id"]})
                self.modified_sa_ids = {r["action_id"][0] for r in rows if r.get("action_id")}
            except Exception as e:  # access rights: needs Settings/Administration
                self.sa_history_available = False
                self.warnings.append(f"ir.actions.server.history not readable ({e}); "
                                     "code history skipped. Use an admin API user.")
        for kind in self.kinds:
            getattr(self, f"collect_{kind}")()
        return self.items

    def collect_views(self, qweb=False):
        modified = set(self.c.call("ir.ui.view", "search",
                                   [[("arch_updated", "=", True)]], {"context": {"active_test": False}}))
        dom = [("type", "=" if qweb else "!=", "qweb")]
        chosen, xml = self._select("ir.ui.view", dom, modified)
        if not chosen:
            return
        fields = self.stored_fields("ir.ui.view", exclude={"arch_prev", "arch_db"}) + ["arch_db", "arch_prev"]
        report_model = {}
        if qweb:
            for r in self.c.search_read_all("ir.actions.report", [], ["report_name", "model"]):
                report_model.setdefault(r["report_name"], r["model"])
        for rec in self._read("ir.ui.view", chosen, fields):
            kind = "templates" if qweb else "views"
            folder = rec.get("model") or ""
            if qweb:
                folder = self._report_model_for(self._root_key(rec), report_model) or "_qweb"
            it = self._base_item(kind, "ir.ui.view", rec, rec.get("key") or rec.get("name"),
                                 folder, xml.get(rec["id"], []), chosen[rec["id"]])
            stem = it.stem(self.db_folder)
            it.files[stem + ".xml"] = self._red(it, _text(rec.get("arch_db")))
            it.files[stem + ".json"] = dump_json(dict(self.meta("ir.ui.view", rec, exclude={"arch_db", "arch_prev"}),
                                                      _xmlid=it.xmlid, _origin=it.origin))
            if rec.get("arch_prev"):
                it.extra["arch_prev"] = self._red(it, _text(rec["arch_prev"]))
            self.add(it)

    @staticmethod
    def _report_model_for(key: str, report_model: dict) -> str:
        """Template key -> report model. Report actions point at the wrapper
        (sale.report_saleorder); bodies are <wrapper>_document etc."""
        if not key:
            return ""
        if key in report_model:
            return report_model[key]
        best = max((rn for rn in report_model if key.startswith(rn + "_")), key=len, default="")
        return report_model.get(best, "")

    def _root_key(self, rec) -> str:
        seen = 0
        cur = rec
        while cur.get("inherit_id") and seen < 20:
            seen += 1
            cur = self.c.call("ir.ui.view", "read", [[cur["inherit_id"][0]]],
                              {"fields": ["key", "inherit_id"]})[0]
        return cur.get("key") or ""

    def collect_templates(self):
        self.collect_views(qweb=True)

    def _collect_actions(self, kind, odoo_model, domain, name_field="name",
                         model_of=None, code_field=None, extra_fields=(), extra_standard=()):
        if not self.c.has_model(odoo_model):
            return []
        chosen, xml = self._select(odoo_model, domain, extra_standard)
        if not chosen:
            return []
        fields = self.stored_fields(odoo_model) + list(self.c.existing(odoo_model, extra_fields))
        rows = self._read(odoo_model, chosen, fields)
        items = []
        for rec in rows:
            folder = model_of(rec) if model_of else ""
            it = self._base_item(kind, odoo_model, rec, rec.get(name_field), folder,
                                 xml.get(rec["id"], []), chosen[rec["id"]])
            stem = it.stem(self.db_folder)
            exclude = {code_field} if code_field else set()
            if code_field and rec.get(code_field):
                it.files[stem + ".py"] = self._red(it, _text(rec[code_field]))
            it.files[stem + ".json"] = self._red(it, dump_json(dict(self.meta(odoo_model, rec, exclude=exclude),
                                                                    _xmlid=it.xmlid, _origin=it.origin)))
            self.add(it)
            items.append((it, rec))
        return items

    def collect_server_actions(self):
        dom = [("usage", "!=", "ir_cron")] if "usage" in self.c.fields("ir.actions.server") else []
        for it, rec in self._collect_actions(
                "server_actions", "ir.actions.server", dom,
                model_of=lambda r: self._m2o_model(r.get("model_id")), code_field="code",
                extra_standard=self.modified_sa_ids):
            it.extra["sa_id"] = it.rec_id

    def collect_crons(self):
        for it, rec in self._collect_actions(
                "crons", "ir.cron", [], model_of=lambda r: self._m2o_model(r.get("model_id")),
                code_field="code", extra_fields=("code", "model_id", "state", "name")):
            if rec.get("ir_actions_server_id"):
                it.extra["sa_id"] = rec["ir_actions_server_id"][0]

    def collect_automations(self):
        self._collect_actions("automations", "base.automation", [],
                              model_of=lambda r: self._m2o_model(r.get("model_id")),
                              extra_fields=("action_server_ids",))

    def collect_fields(self):
        if not self.c.has_model("ir.model.fields"):
            return
        fields = self.stored_fields("ir.model.fields")
        rows = self.c.search_read_all("ir.model.fields", [("state", "=", "manual")],
                                      sorted(set(fields) | {"create_date", "create_uid", "write_date", "write_uid"}))
        xml = self.xmlids("ir.model.fields", [r["id"] for r in rows])
        for rec in rows:
            x = xml.get(rec["id"], [])
            it = self._base_item("fields", "ir.model.fields", rec, rec["name"], rec.get("model") or "",
                                 x, "studio" if any(m == "studio_customization" for m, _ in x) else "custom")
            stem = it.stem(self.db_folder)
            if rec.get("compute"):
                it.files[stem + ".compute.py"] = self._red(it, _text(rec["compute"]))
            it.files[stem + ".json"] = self._red(it, dump_json(dict(self.meta("ir.model.fields", rec, exclude={"compute"}),
                                                                    _xmlid=it.xmlid, _origin=it.origin)))
            self.add(it)

    def collect_reports(self):
        self._collect_actions("reports", "ir.actions.report", [], model_of=lambda r: r.get("model") or "")

    def collect_mail_templates(self):
        if not self.c.has_model("mail.template"):
            return
        for it, rec in self._collect_actions("mail_templates", "mail.template", [],
                                             model_of=lambda r: r.get("model") or "", code_field=None):
            stem = it.stem(self.db_folder)
            meta = json.loads(it.files[stem + ".json"])
            body = meta.pop("body_html", None)
            if body:
                it.files[stem + ".body.html"] = self._red(it, _text(body))
            it.files[stem + ".json"] = dump_json(meta)

    def collect_window_actions(self):
        self._collect_actions("window_actions", "ir.actions.act_window", [],
                              model_of=lambda r: r.get("res_model") or "")

    def collect_menus(self):
        self._collect_actions("menus", "ir.ui.menu", [], model_of=lambda r: "_menus")

    def collect_record_rules(self):
        self._collect_actions("record_rules", "ir.rule", [],
                              model_of=lambda r: self._m2o_model(r.get("model_id")))

    # -- index ------------------------------------------------------------
    def index_markdown(self, db_label: str) -> str:
        counts: dict[str, dict[str, int]] = {}
        for it in self.items.values():
            counts.setdefault(model_dir(it.model), {}).setdefault(it.kind, 0)
            counts[model_dir(it.model)][it.kind] += 1
        kinds = [k for k in KINDS if any(k in v for v in counts.values())]
        lines = [f"# {db_label}", "",
                 "Generated by `odoo-vc`. Do not edit by hand: the next sync overwrites it.", "",
                 "| Model | App (modules) | " + " | ".join(kinds) + " |",
                 "|---|---|" + "---|" * len(kinds)]
        for m in sorted(counts):
            row = [f"`{m}`", self.app_of(m) or ""] + [str(counts[m].get(k, "")) for k in kinds]
            lines.append("| " + " | ".join(row) + " |")
        return "\n".join(lines) + "\n"

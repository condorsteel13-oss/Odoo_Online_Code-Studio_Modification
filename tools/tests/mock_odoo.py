"""In-memory Odoo XML-RPC stand-in for offline tests.

Implements authenticate/version and execute_kw(search, search_read, read,
search_count, fields_get) over plain dicts, with Odoo-like many2one reads.
Any write method raises, which also proves the exporter is read-only.
"""
from __future__ import annotations

import copy
import threading
from xmlrpc.server import SimpleXMLRPCRequestHandler, SimpleXMLRPCServer

KEY = "testkey"

# field specs: name -> (type, store, relation)
S = lambda t, store=True, rel=None: {"type": t, "store": store, "relation": rel, "string": ""}
META = {"create_date": S("datetime"), "write_date": S("datetime"),
        "create_uid": S("many2one", rel="res.users"), "write_uid": S("many2one", rel="res.users"),
        "display_name": S("char", False)}

FIELDS = {
    "res.users": {"name": S("char"), "login": S("char"), "group_ids": S("many2many", rel="res.groups")},
    "ir.model": {"model": S("char"), "name": S("char"), "modules": S("char", False)},
    "ir.model.data": {"module": S("char"), "name": S("char"), "model": S("char"), "res_id": S("integer")},
    "ir.ui.view": {"name": S("char"), "model": S("char"), "type": S("selection"), "key": S("char"),
                   "inherit_id": S("many2one", rel="ir.ui.view"), "mode": S("selection"),
                   "priority": S("integer"), "active": S("boolean"), "arch_db": S("text"),
                   "arch_prev": S("text"), "arch_updated": S("boolean"), "arch": S("text", False),
                   "inherit_children_ids": S("one2many", rel="ir.ui.view")},
    "ir.actions.report": {"name": S("char"), "model": S("char"), "report_name": S("char"),
                          "report_type": S("selection")},
    "ir.actions.server": {"name": S("char"), "model_id": S("many2one", rel="ir.model"),
                          "state": S("selection"), "code": S("text"), "usage": S("selection"),
                          "base_automation_id": S("many2one", rel="base.automation"),
                          "child_ids": S("many2many", rel="ir.actions.server")},
    "ir.actions.server.history": {"action_id": S("many2one", rel="ir.actions.server"), "code": S("text")},
    "base.automation": {"name": S("char"), "model_id": S("many2one", rel="ir.model"),
                        "trigger": S("selection"), "filter_domain": S("char"), "active": S("boolean"),
                        "action_server_ids": S("one2many", False, "ir.actions.server"),
                        "message_ids": S("one2many", rel="mail.message")},
    "ir.cron": {"ir_actions_server_id": S("many2one", rel="ir.actions.server"),
                "interval_number": S("integer"), "interval_type": S("selection"), "active": S("boolean"),
                "name": S("char", False), "code": S("text", False), "model_id": S("many2one", False, "ir.model"),
                "state": S("selection", False)},
    "ir.model.fields": {"name": S("char"), "model": S("char"), "ttype": S("selection"), "state": S("selection"),
                        "compute": S("text"), "relation": S("char"), "field_description": S("char")},
    "mail.template": {"name": S("char"), "model": S("char"), "subject": S("char"), "body_html": S("html")},
    "ir.actions.act_window": {"name": S("char"), "res_model": S("char"), "domain": S("char")},
    "ir.ui.menu": {"name": S("char"), "parent_id": S("many2one", rel="ir.ui.menu"), "web_icon_data": S("binary")},
    "ir.rule": {"name": S("char"), "model_id": S("many2one", rel="ir.model"), "domain_force": S("text")},
    "mail.message": {"model": S("char"), "res_id": S("integer"), "date": S("datetime"),
                     "tracking_value_ids": S("one2many", rel="mail.tracking.value")},
    "mail.tracking.value": {"field_id": S("many2one", rel="ir.model.fields"),
                            "old_value_char": S("char"), "new_value_char": S("char"),
                            "old_value_text": S("text"), "new_value_text": S("text"),
                            "mail_message_id": S("many2one", rel="mail.message")},
}


def _r(**kw):
    base = {"create_date": "2025-11-01 09:00:00", "write_date": "2025-11-01 09:00:00",
            "create_uid": 1, "write_uid": 1}
    base.update(kw)
    return base


def dataset() -> dict:
    D = {m: {} for m in FIELDS}

    def add(_model, id_, **kw):
        D[_model][id_] = _r(id=id_, **kw)

    add("res.users", 1, name="OdooBot", login="__system__")
    add("res.users", 2, name="Eric", login="eric@example.com")
    add("res.users", 6, name="Anmar", login="anmar@example.com")
    business = [("sale.order", "sale"), ("product.template", "product"),
                ("res.partner", "base"), ("helpdesk.ticket", "helpdesk")]
    technical = [(m, "base") for m in FIELDS if m not in ("ir.model",)] + [("ir.model", "base")]
    for i, (m, mods) in enumerate(business + technical, start=1):
        add("ir.model", i, model=m, name=m, modules=mods)

    # views ------------------------------------------------------------------
    add("ir.ui.view", 100, name="sale.order.form", model="sale.order", type="form", key=False, inherit_id=False,
        mode="primary", priority=16, active=True, arch_db="<form/>", arch_prev="<form/>", arch_updated=False)
    add("ir.ui.view", 101, name="sale.order.list", model="sale.order", type="list", key=False, inherit_id=False,
        mode="primary", priority=16, active=True, arch_db="<list><field name='name'/><field name='x'/></list>",
        arch_prev="<list><field name='name'/></list>", arch_updated=True,
        create_date="2025-01-01 00:00:00", write_date="2026-02-02 10:00:00", write_uid=2)
    add("ir.ui.view", 200, name="Odoo Studio: sale.order.form customization", model="sale.order", type="form",
        key=False, inherit_id=100, mode="extension", priority=99, active=True,
        arch_db="<data><xpath expr=\"//field[@name='partner_id']\" position=\"after\"><field name=\"x_studio_po\"/></xpath></data>",
        arch_prev="<data><xpath expr=\"//field[@name='partner_id']\" position=\"after\"/></data>",
        arch_updated=True, create_date="2026-01-05 14:00:00", create_uid=2,
        write_date="2026-04-20 16:30:00", write_uid=6)
    add("ir.ui.view", 300, name="report_saleorder_document", model=False, type="qweb",
        key="sale.report_saleorder_document", inherit_id=False, mode="primary", priority=16, active=True,
        arch_db="<t t-name='sale.report_saleorder_document'/>", arch_prev=False, arch_updated=False)
    add("ir.ui.view", 201, name="SO doc - client sku", model=False, type="qweb", key="gen_key.abc123",
        inherit_id=300, mode="extension", priority=50, active=True,
        arch_db="<data><xpath expr='//table' position='before'><span>SKU</span></xpath></data>",
        arch_prev=False, arch_updated=True, create_date="2026-03-01 08:00:00", create_uid=2,
        write_date="2026-03-01 08:00:00", write_uid=2)
    add("ir.ui.view", 202, name="custom mail layout", model=False, type="qweb", key="custom.mail_layout",
        inherit_id=False, mode="primary", priority=16, active=True, arch_db="<t t-name='custom.mail_layout'/>",
        arch_prev=False, arch_updated=True, create_date="2026-02-10 12:00:00", create_uid=6,
        write_date="2026-02-10 12:00:00", write_uid=6)

    add("ir.actions.report", 400, name="Quotation / Order", model="sale.order",
        report_name="sale.report_saleorder", report_type="qweb-pdf")
    add("ir.actions.report", 401, name="Quotation Without Tax", model="sale.order",
        report_name="studio_customization.studio_report_q", report_type="qweb-pdf",
        create_date="2026-03-02 09:00:00", create_uid=2, write_date="2026-05-01 09:00:00", write_uid=2)

    # server actions + history -----------------------------------------------
    add("ir.actions.server", 500, name="SO: Set Approval", model_id=1, state="code", usage="ir_actions_server",
        base_automation_id=False, child_ids=[],
        code="records.write({'x_studio_approval_status': 'Pending'})\n",
        create_date="2026-01-10 10:00:00", create_uid=2, write_date="2026-06-01 15:00:00", write_uid=2)
    add("ir.actions.server", 501, name="Standard untouched", model_id=1, state="code", usage="ir_actions_server",
        base_automation_id=False, child_ids=[], code="pass\n")
    add("ir.actions.server", 502, name="Standard edited", model_id=3, state="code", usage="ir_actions_server",
        base_automation_id=False, child_ids=[], code="records._edited()\n", write_date="2026-05-05 05:05:05",
        write_uid=6)
    add("ir.actions.server", 503, name="Auto: notify", model_id=1, state="code", usage="base_automation",
        base_automation_id=600, child_ids=[], code="log('x')\n",
        create_date="2026-02-01 10:00:00", create_uid=2, write_date="2026-02-01 10:00:00", write_uid=2)
    add("ir.actions.server", 504, name="Nightly B/O", model_id=1, state="code", usage="ir_cron",
        base_automation_id=False, child_ids=[], code="model._bo()\n",
        create_date="2026-02-15 01:00:00", create_uid=2, write_date="2026-02-16 01:00:00", write_uid=2)

    hist = [
        (1, 501, "pass\n", 1, "2025-11-01 09:00:00"),
        (2, 500, "records.write({'x_studio_approval_status': 'pending'})\n", 2, "2026-01-10 10:00:00"),
        (3, 500, "API_KEY = 'sk-proj-abcdefghijklmnopqrstuvwxyz123456'\nrecords.write({'x_studio_approval_status': 'pending'})\n",
         6, "2026-03-05 11:20:00"),
        (4, 500, "records.write({'x_studio_approval_status': 'Pending'})\n", 2, "2026-06-01 15:00:00"),
        (5, 502, "pass\n", 1, "2025-11-01 09:00:00"),
        (6, 502, "records._edited()\n", 6, "2026-05-05 05:05:05"),
        (7, 503, "log('x')\n", 2, "2026-02-01 10:00:00"),
        (8, 504, "model._bo_old()\n", 2, "2026-02-15 01:00:00"),
        (9, 504, "model._bo()\n", 2, "2026-02-16 01:00:00"),
    ]
    for hid, aid, code, uid, date in hist:
        add("ir.actions.server.history", hid, action_id=aid, code=code, create_uid=uid, write_uid=uid,
            create_date=date, write_date=date)

    add("base.automation", 600, name="SO: notify on confirm", model_id=1, trigger="on_create_or_write",
        filter_domain="[('state','=','sale')]", active=True, message_ids=[1000, 1001],
        create_date="2026-02-01 10:00:00", create_uid=2, write_date="2026-02-20 10:00:00", write_uid=6)
    add("mail.message", 1000, model="base.automation", res_id=600, date="2026-02-01 10:00:00",
        tracking_value_ids=[], create_uid=2)
    add("mail.message", 1001, model="base.automation", res_id=600, date="2026-02-20 10:00:00",
        tracking_value_ids=[2000], create_uid=6)
    add("mail.tracking.value", 2000, field_id=9001, old_value_char="On save", new_value_char="On creation & update",
        mail_message_id=1001)

    add("ir.cron", 700, ir_actions_server_id=504, interval_number=1, interval_type="days", active=True,
        create_date="2026-02-15 01:00:00", create_uid=2, write_date="2026-02-16 01:00:00", write_uid=2)

    add("ir.model.fields", 800, name="x_studio_default_vendor", model="product.template", ttype="many2one",
        state="manual", compute=False, relation="res.partner", field_description="Default Vendor",
        create_date="2025-12-01 10:00:00", create_uid=2, write_date="2025-12-01 10:00:00", write_uid=2)
    add("ir.model.fields", 801, name="x_margin_pct", model="sale.order", ttype="float", state="manual",
        compute="for r in self:\n    r['x_margin_pct'] = 0.0\n", relation=False, field_description="Margin %",
        create_date="2026-01-20 10:00:00", create_uid=6, write_date="2026-01-21 10:00:00", write_uid=6)
    add("ir.model.fields", 9001, name="trigger", model="base.automation", ttype="selection", state="base",
        compute=False, relation=False, field_description="Trigger")

    add("mail.template", 900, name="SO custom confirmation", model="sale.order", subject="Order {{ object.name }}",
        body_html="<p>Hello</p>", create_date="2026-02-02 10:00:00", create_uid=2,
        write_date="2026-02-03 10:00:00", write_uid=2)
    add("ir.actions.act_window", 950, name="My open SOs", res_model="sale.order", domain="[]",
        create_date="2026-02-04 10:00:00", create_uid=2, write_date="2026-02-04 10:00:00", write_uid=2)
    add("ir.ui.menu", 960, name="My open SOs", parent_id=False, web_icon_data=False,
        create_date="2026-02-04 10:00:00", create_uid=2, write_date="2026-02-04 10:00:00", write_uid=2)
    add("ir.rule", 970, name="Own SOs only", model_id=1, domain_force="[('user_id','=',user.id)]",
        create_date="2026-02-05 10:00:00", create_uid=2, write_date="2026-02-05 10:00:00", write_uid=2)

    imd = [("sale", "view_order_form", "ir.ui.view", 100), ("sale", "view_order_tree", "ir.ui.view", 101),
           ("studio_customization", "odoo_studio_so_form", "ir.ui.view", 200),
           ("sale", "report_saleorder_document", "ir.ui.view", 300),
           ("sale", "action_report_saleorder", "ir.actions.report", 400),
           ("studio_customization", "studio_report_q", "ir.actions.report", 401),
           ("sale", "action_untouched", "ir.actions.server", 501),
           ("base", "action_edited", "ir.actions.server", 502),
           ("studio_customization", "x_default_vendor", "ir.model.fields", 800),
           ("base_automation", "field_trigger", "ir.model.fields", 9001)]
    for n, (mod, name, model, rid) in enumerate(imd, start=1):
        add("ir.model.data", n, module=mod, name=name, model=model, res_id=rid)
    return D


class MockOdoo:
    def __init__(self, data=None):
        self.data = data or dataset()
        self.calls = []

    # -- ORM ---------------------------------------------------------------
    def _fields(self, model):
        return {**FIELDS[model], **META}

    def _value(self, model, rec, f):
        if model == "ir.cron" and f in ("name", "code", "model_id", "state"):
            return rec_get(self.data, "ir.actions.server", rec["ir_actions_server_id"]).get(f)
        if model == "ir.model" and f == "modules":
            return rec.get("modules", "")
        if model == "base.automation" and f == "action_server_ids":
            return sorted(i for i, r in self.data["ir.actions.server"].items() if r.get("base_automation_id") == rec["id"])
        return rec.get(f, False)

    def _match(self, model, rec, domain):
        for leaf in domain:
            if leaf in ("&",):
                continue
            f, op, val = leaf
            v = rec["id"] if f == "id" else self._value(model, rec, f)
            if op == "=" and not (v == val or (val is False and not v)):
                return False
            if op == "!=" and (v == val or (val is False and not v)):
                return False
            if op == "in" and v not in val:
                return False
            if op == "not in" and v in val:
                return False
            if op == ">" and not (v > val):
                return False
        return True

    def _search(self, model, domain, order="id", limit=None):
        recs = [r for r in self.data[model].values() if self._match(model, r, domain)]
        if model in ("ir.ui.view",):  # active_test=False used by exporter
            pass
        desc = "desc" in (order or "")
        key = "create_date" if (order or "").startswith("create_date") else "id"
        recs.sort(key=lambda r: (r.get(key) or "", r["id"]), reverse=desc)
        ids = [r["id"] for r in recs]
        return ids[:limit] if limit else ids

    def _read(self, model, ids, fields):
        f = self._fields(model)
        out = []
        for i in ids:
            rec = self.data[model][i]
            row = {"id": i}
            for name in (fields or list(f)):
                if name not in f:
                    raise ValueError(f"Invalid field {name!r} on {model}")
                v = self._value(model, rec, name)
                if f[name]["type"] == "many2one":
                    v = [v, display(self.data, f[name]["relation"], v)] if v else False
                row[name] = v
            out.append(row)
        return out

    # -- RPC ---------------------------------------------------------------
    def authenticate(self, db, login, key, _ctx):
        return 2 if key == KEY else False

    def version(self):
        return {"server_version": "saas~19.2", "server_serie": "saas~19.2"}

    def execute_kw(self, db, uid, key, model, method, args, kwargs):
        if key != KEY:
            raise PermissionError("bad key")
        self.calls.append((model, method))
        if model not in self.data:
            raise KeyError(f"no model {model}")
        kwargs = kwargs or {}
        if method == "search":
            return self._search(model, args[0], kwargs.get("order", "id"), kwargs.get("limit"))
        if method == "search_count":
            return len(self._search(model, args[0]))
        if method == "search_read":
            ids = self._search(model, args[0], kwargs.get("order", "id"), kwargs.get("limit"))
            return self._read(model, ids, kwargs.get("fields"))
        if method == "read":
            return self._read(model, args[0], kwargs.get("fields"))
        if method == "fields_get":
            return copy.deepcopy(self._fields(model))
        raise PermissionError(f"mock refuses {model}.{method}")


def rec_get(data, model, id_):
    return data[model].get(id_, {})


def display(data, model, id_):
    r = data.get(model, {}).get(id_, {})
    return r.get("name") or r.get("model") or f"{model},{id_}"


class _Handler(SimpleXMLRPCRequestHandler):
    rpc_paths = ("/xmlrpc/2/common", "/xmlrpc/2/object")

    def log_message(self, *a):
        pass


def serve(mock: MockOdoo):
    srv = SimpleXMLRPCServer(("127.0.0.1", 0), requestHandler=_Handler, allow_none=True, logRequests=False)
    srv.register_function(mock.authenticate, "authenticate")
    srv.register_function(mock.version, "version")
    srv.register_function(mock.execute_kw, "execute_kw")
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"

"""End-to-end tests against the in-memory Odoo mock. Run:

    python3 -m unittest discover -s tools/tests -t tools
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from odoo_vc.__main__ import main  # noqa: E402
from odoo_vc.redact import MASK, redact  # noqa: E402
from tests.mock_odoo import MockOdoo, serve  # noqa: E402

DB = "databases/testdb"


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, text=True, capture_output=True, check=True).stdout


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.name", "Runner")
        git(self.repo, "config", "user.email", "runner@example.com")
        (self.repo / "README.md").write_text("x\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "init")
        self.mock = MockOdoo()
        self.srv, url = serve(self.mock)
        (self.repo / "odoo_vc.toml").write_text(
            f'[[databases]]\nname = "testdb"\nurl = "{url}"\ndb = "testdb"\n'
            f'login = "it@example.com"\napi_key_env = "ODOO_VC_TEST_KEY"\n')
        os.environ["ODOO_VC_TEST_KEY"] = "testkey"
        self.cwd = os.getcwd()
        os.chdir(self.repo)

    def tearDown(self):
        os.chdir(self.cwd)
        self.srv.shutdown()
        self.tmp.cleanup()

    def sync(self, *extra):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["--config", str(self.repo / "odoo_vc.toml"), "sync", *extra])
        self.assertEqual(rc, 0, buf.getvalue())
        return buf.getvalue()

    def log(self, *paths):
        return git(self.repo, "log", "--format=%an|%aI|%s", "--", *paths).splitlines()

    def files(self):
        return sorted(git(self.repo, "ls-files", DB).splitlines())

    # ------------------------------------------------------------------
    def test_layout_and_selection(self):
        self.sync()
        f = self.files()
        expect = [
            f"{DB}/sale.order/server_actions/500__so-set-approval.py",
            f"{DB}/sale.order/server_actions/500__so-set-approval.json",
            f"{DB}/sale.order/server_actions/503__auto-notify.py",
            f"{DB}/res.partner/server_actions/502__standard-edited.py",
            f"{DB}/sale.order/views/200__odoo-studio-sale-order-form-customization.xml",
            f"{DB}/sale.order/views/101__sale-order-list.xml",
            f"{DB}/sale.order/templates/201__gen-key-abc123.xml",
            f"{DB}/_qweb/templates/202__custom-mail-layout.xml",
            f"{DB}/sale.order/automations/600__so-notify-on-confirm.json",
            f"{DB}/sale.order/crons/700__nightly-b-o.py",
            f"{DB}/sale.order/fields/801__x-margin-pct.compute.py",
            f"{DB}/product.template/fields/800__x-studio-default-vendor.json",
            f"{DB}/sale.order/reports/401__quotation-without-tax.json",
            f"{DB}/sale.order/mail_templates/900__so-custom-confirmation.body.html",
            f"{DB}/sale.order/window_actions/950__my-open-sos.json",
            f"{DB}/_menus/menus/960__my-open-sos.json",
            f"{DB}/sale.order/record_rules/970__own-sos-only.json",
            f"{DB}/README.md", f"{DB}/.odoo_vc_state.json",
        ]
        for p in expect:
            self.assertIn(p, f)
        joined = "\n".join(f)
        for excluded in ("/100__", "/300__", "/400__", "/501__", "/504__", "9001__"):
            self.assertNotIn(excluded, joined, f"standard/untouched record {excluded} exported")
        meta = json.loads((self.repo / f"{DB}/res.partner/server_actions/502__standard-edited.json").read_text())
        self.assertEqual(meta["_origin"], "standard-modified")
        self.assertNotIn("write_date", meta)
        self.assertNotIn("code", meta)
        tpl = json.loads((self.repo / f"{DB}/sale.order/mail_templates/900__so-custom-confirmation.json").read_text())
        self.assertNotIn("body_html", tpl)

    def test_history_commits(self):
        self.sync()
        sa = self.log(f"{DB}/sale.order/server_actions/500__so-set-approval.py")
        # oldest last; 3 code revisions (rev 4 = current, so no extra snapshot commit)
        self.assertEqual(len(sa), 3, sa)
        self.assertTrue(sa[-1].startswith("Eric|2026-01-10T10:00:00"), sa[-1])
        self.assertTrue(sa[-2].startswith("Anmar|2026-03-05T11:20:00"), sa[-2])
        self.assertTrue(sa[0].startswith("Eric|2026-06-01T15:00:00"), sa[0])
        cron = self.log(f"{DB}/sale.order/crons/700__nightly-b-o.py")
        self.assertEqual(len(cron), 2, cron)
        # the newest revision and the .json metadata land in ONE commit
        top = git(self.repo, "log", "--format=%s", "--", f"{DB}/sale.order/server_actions/500__so-set-approval.json")
        self.assertEqual(top.splitlines(), ["[testdb] sale.order/server_actions: SO: Set Approval (500) - code revision"])
        view = self.log(f"{DB}/sale.order/views/200__odoo-studio-sale-order-form-customization.xml")
        self.assertEqual(len(view), 2, view)
        self.assertIn("exact edit time unknown", view[1])
        self.assertTrue(view[0].startswith("Anmar|2026-04-20T16:30:00"), view[0])
        empty = git(self.repo, "log", "--format=%an|%s%n%b", "--grep", "chatter tracking")
        self.assertIn("Anmar|", empty)
        self.assertIn("On save -> On creation & update", empty)
        # author dates must be chronological for Odoo events
        dates = [l.split("|")[1] for l in self.log(DB) if not l.startswith("odoo-vc|")]
        self.assertEqual(dates, sorted(dates, reverse=True))

    def test_secrets_never_committed(self):
        self.sync()
        everything = git(self.repo, "log", "-p", "--all")
        self.assertNotIn("sk-proj-abcdefghijklmnop", everything)
        self.assertIn(MASK, everything)

    def test_incremental_rename_delete_idempotent(self):
        self.sync()
        head1 = git(self.repo, "rev-parse", "HEAD").strip()
        out = self.sync()
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").strip(), head1, "no-op sync made commits:\n" + out)

        d = self.mock.data
        d["ir.actions.server.history"][10] = {"id": 10, "action_id": 500, "code": "records.approve()\n",
                                              "create_uid": 6, "write_uid": 6,
                                              "create_date": "2026-07-01 08:00:00", "write_date": "2026-07-01 08:00:00"}
        d["ir.actions.server"][500].update(code="records.approve()\n", write_date="2026-07-01 08:00:00", write_uid=6)
        d["ir.actions.server"][503].update(name="Auto: notify customer", write_date="2026-07-02 09:00:00", write_uid=2)
        del d["ir.rule"][970]
        self.sync()
        new = git(self.repo, "log", f"{head1}..HEAD", "--format=%an|%s").splitlines()
        subjects = "\n".join(new)
        self.assertIn("Anmar|[testdb] sale.order/server_actions: SO: Set Approval (500) - code revision", subjects)
        self.assertIn("Auto: notify customer (503) - last modified", subjects)
        self.assertIn("removed", subjects)
        f = self.files()
        self.assertIn(f"{DB}/sale.order/server_actions/503__auto-notify-customer.py", f)
        self.assertNotIn(f"{DB}/sale.order/server_actions/503__auto-notify.py", f)
        self.assertFalse(any("/970__" in p for p in f))
        state = json.loads((self.repo / f"{DB}/.odoo_vc_state.json").read_text())
        self.assertEqual(state["sa_history_id"], 10)
        sha = git(self.repo, "log", "-1", "--format=%H", "--",
                  f"{DB}/sale.order/server_actions/503__auto-notify-customer.py").strip()
        renamed = git(self.repo, "show", "-M", "--name-status", "--format=", sha)
        self.assertIn("R100\t" + f"{DB}/sale.order/server_actions/503__auto-notify.py", renamed)

    def test_dry_run_and_read_only(self):
        head = git(self.repo, "rev-parse", "HEAD").strip()
        out = self.sync("--dry-run")
        self.assertIn("code revision", out)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").strip(), head)
        self.assertFalse((self.repo / DB).exists())
        methods = {m for _, m in self.mock.calls}
        self.assertTrue(methods <= {"search", "search_read", "read", "search_count", "fields_get"}, methods)

    def test_refuses_dirty_tree(self):
        self.sync()
        p = self.repo / f"{DB}/sale.order/server_actions/500__so-set-approval.py"
        p.write_text("hand edit\n")
        with self.assertRaises(RuntimeError):
            main(["--config", str(self.repo / "odoo_vc.toml"), "sync"])


class RedactTest(unittest.TestCase):
    def test_patterns(self):
        cases = {
            "key = 'sk-proj-abcdefghijklmnopqrstuvwxyz1234'": "sk-proj",
            "headers = {'Authorization': 'Bearer abcdefghijklmnopqrstuvwxyz'}": "abcdefghijklmnop",
            "password = \"hunter2hunter2\"": "hunter2",
            "url = 'https://user:s3cr3tpass@api.example.com/x'": "s3cr3tpass",
            "tok = 'ghp_" + "a" * 36 + "'": "ghp_",
            "AKIAABCDEFGHIJKLMNOP": "AKIAABCD",
        }
        for src, secret in cases.items():
            out, n = redact(src)
            self.assertNotIn(secret, out, src)
            self.assertGreaterEqual(n, 1, src)

    def test_no_false_positive(self):
        src = "token = record.x_studio_token\npassword_field = 'x_pwd'\nrecords.write({'state': 'sale'})\n"
        out, n = redact(src)
        self.assertEqual(out, src)
        self.assertEqual(n, 0)


if __name__ == "__main__":
    unittest.main()

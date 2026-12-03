# Odoo Online Code & Studio Modifications

Git history of every Odoo Online customization (Studio and developer-mode
changes and custom code), exported read-only over XML-RPC by **`odoo-vc`**.

## Layout

```
databases/<db>/                       one folder per Odoo database
  README.md                           generated index: model -> app -> counts per type
  .odoo_vc_state.json                 sync watermarks (do not edit)
  <model>/                            technical model, e.g. sale.order
    views/        <id>__<slug>.xml + .json      form/list/kanban/search... (incl. Studio inherits)
    templates/    <id>__<slug>.xml + .json      QWeb (report bodies under the report's model, others in _qweb/)
    server_actions/ <id>__<slug>.py + .json     code in .py, settings in .json
    automations/  <id>__<slug>.json             base.automation (actions live in server_actions/)
    crons/        <id>__<slug>.py + .json
    fields/       <id>__<slug>.json (+ .compute.py)   x_ / x_studio_ fields
    reports/      <id>__<slug>.json             ir.actions.report
    mail_templates/ <id>__<slug>.json + .body.html
    window_actions/, record_rules/, ...
  _menus/menus/                       custom menus
  _qweb/templates/                    QWeb not tied to a report (mail layouts, ...)
```

File names start with the record id, so a renamed record shows as a git rename.
Volatile fields (`write_date`, `write_uid`, ...) are not stored in files. They
become the commit author and date, so a record nobody touched never shows a diff.

## What counts as a customization

* Records whose xmlid module is `studio_customization`, `__export__` or `__custom__`,
  or that have **no xmlid** (created in the UI).
* Standard records you edited: views with `arch_updated = True`, and server
  actions whose code history has a non-system author (`origin: standard-modified`).
* Custom fields: `ir.model.fields` with `state = manual`.

## History: where it comes from

Each Odoo change becomes one commit: **author = Odoo user, author date = Odoo
timestamp (UTC)**. The committer is whoever ran the sync.

| Source | What it gives | Precision |
|---|---|---|
| `ir.actions.server.history` | every code version of server actions and crons (Odoo keeps the last 100 each) | exact date and user |
| chatter tracking on `base.automation` | name, model, trigger and domain changes | exact; recorded as empty commits listing old -> new |
| `ir.ui.view.arch_prev` | the one version before the last arch edit | content exact, **date unknown** (flagged in the commit subject) |
| `write_date` / `write_uid` | the current state of every record | last change only, earlier edits are lost |

Odoo keeps no history for views (beyond `arch_prev`), reports, fields or
templates. Running `sync` on a schedule is what builds their history from now on.

## Setup (Mac Mini or any machine with git + Python 3.11+, stdlib only)

```sh
cp odoo_vc.example.toml odoo_vc.toml        # git-ignored; fill in url/db/login
security add-generic-password -s odoo-vc -a <db> -w   # paste the API key (or export ODOO_KEY_<NAME>)
./odoo-vc check                             # auth, version, can we read code history?
./odoo-vc sync --dry-run                    # print the commits it would make
./odoo-vc sync                              # commit locally
./odoo-vc sync --push                       # commit and push
```

Use an API user with **Settings / Administration** rights; otherwise code history
is not readable and only current states are exported. Schedule it hourly with
`scripts/com.example.odoo-vc.plist` (launchd).

## Safety rules built in

* **Read-only:** the client refuses any Odoo method other than search,
  search_read, read, search_count and fields_get.
* **Secrets:** API keys, tokens, passwords and `user:pass@` URLs in code are
  replaced with `***REDACTED***` before anything is written (current state *and*
  every historical version). The commit trailer `Odoo-Redactions` counts them.
* **Public repos:** `--push` refuses when the GitHub remote is public or its
  visibility can't be confirmed. Override with `--allow-public`.
* **No secrets in config:** an `api_key` entry in `odoo_vc.toml` is rejected.
* **Clean tree:** sync refuses to run if `databases/<db>/` has uncommitted edits
  (Odoo is the source of truth, so don't hand-edit exports).
* **One run at a time:** lock file `.git/odoo_vc.lock`.
* **Incremental:** watermarks make re-runs idempotent: no Odoo change, no commit.

## Reading the history

```sh
git log --format='%ad %an  %s' --date=iso -- databases/prod/sale.order/server_actions/
git log -p --follow -- databases/prod/sale.order/server_actions/2730__*.py
git log --grep 'chatter tracking' -- databases/prod
git log --author='Anmar' --since=2026-01-01
```

## Tests

```sh
python3 -m unittest discover -s tools/tests -t tools
```

The tests run against an in-memory Odoo XML-RPC mock (`tools/tests/mock_odoo.py`).
They cover selection, layout, history replay, secret redaction, renames,
deletions, idempotency, dry-run and read-only calls.

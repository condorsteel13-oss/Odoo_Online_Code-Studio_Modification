"""Read-only XML-RPC client for Odoo Online (SaaS).

Only read methods are allowed: the exporter must never mutate the database.
"""
from __future__ import annotations

import ssl
import time
import xmlrpc.client

READ_METHODS = frozenset({"search", "search_read", "search_count", "read", "fields_get"})


class OdooError(RuntimeError):
    pass


class OdooClient:
    def __init__(self, url: str, db: str, login: str, api_key: str,
                 timeout: int = 120, retries: int = 3):
        self.url = url.rstrip("/")
        self.db = db
        self.login = login
        self._key = api_key
        self.retries = retries
        ctx = ssl.create_default_context() if self.url.startswith("https") else None
        kw = {"allow_none": True, "use_datetime": False}
        if ctx:
            kw["context"] = ctx
        self._common = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/common", **kw)
        self._object = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/object", **kw)
        self.uid = None
        self._fields_cache: dict[str, dict] = {}
        self._model_cache: dict[str, bool] = {}

    # -- plumbing ---------------------------------------------------------
    def _retry(self, fn, *args):
        delay = 2
        for attempt in range(self.retries):
            try:
                return fn(*args)
            except xmlrpc.client.Fault:
                raise
            except (OSError, xmlrpc.client.ProtocolError):
                if attempt == self.retries - 1:
                    raise
                time.sleep(delay)
                delay *= 2

    def authenticate(self) -> int:
        uid = self._retry(self._common.authenticate, self.db, self.login, self._key, {})
        if not uid:
            raise OdooError(f"Authentication failed for {self.login}@{self.db}")
        self.uid = uid
        return uid

    def version(self) -> dict:
        return self._retry(self._common.version)

    def call(self, model: str, method: str, args=None, kwargs=None):
        if method not in READ_METHODS:
            raise OdooError(f"Refusing non-read method {model}.{method}")
        if self.uid is None:
            self.authenticate()
        return self._retry(self._object.execute_kw, self.db, self.uid, self._key,
                           model, method, args or [], kwargs or {})

    # -- helpers ----------------------------------------------------------
    def has_model(self, model: str) -> bool:
        if model not in self._model_cache:
            self._model_cache[model] = bool(
                self.call("ir.model", "search_count", [[("model", "=", model)]]))
        return self._model_cache[model]

    def fields(self, model: str) -> dict:
        if model not in self._fields_cache:
            self._fields_cache[model] = self.call(
                model, "fields_get", [], {"attributes": ["type", "store", "relation", "string"]})
        return self._fields_cache[model]

    def existing(self, model: str, names) -> list[str]:
        f = self.fields(model)
        return [n for n in names if n in f]

    def search_read_all(self, model: str, domain, fields, order="id",
                        batch: int = 500, context=None) -> list[dict]:
        """Search ids once, then read in batches (stable, avoids offset drift)."""
        ctx = {"active_test": False, "lang": "en_US"}
        ctx.update(context or {})
        ids = self.call(model, "search", [domain], {"order": order, "context": ctx})
        out: list[dict] = []
        for i in range(0, len(ids), batch):
            out.extend(self.call(model, "read", [ids[i:i + batch]],
                                 {"fields": fields, "context": ctx}))
        return out

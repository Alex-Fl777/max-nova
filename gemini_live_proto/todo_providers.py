#!/usr/bin/env python3
"""Universal shopping / to-do list plugin adapter for open-source users.

Select backend via environment variable `TODO_PROVIDER`:
  - `ha_todo`  : Home Assistant To-Do (uses HA_URL, HA_TOKEN, HA_TODO_ENTITY)
  - `todoist`  : Todoist REST API v2 (uses TODOIST_TOKEN, optional TODOIST_PROJECT_ID)
  - `vikunja`  : Vikunja REST API (uses VIKUNJA_URL, VIKUNJA_TOKEN, VIKUNJA_PROJECT_ID)
  - `do_api`   : Optional custom REST API (DO_API_BASE, HUB_API_TOKEN)

If `TODO_PROVIDER` is unset, it auto-selects `do_api` when `DO_API_BASE` is set,
otherwise `todoist` / `vikunja` if their token is set, else `ha_todo`.
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from typing import Any


def _http_json(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | list[Any] | None = None,
    timeout: float = 8.0,
) -> Any:
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace").strip()
        return json.loads(raw) if raw else {}


def detect_provider() -> str:
    p = os.environ.get("TODO_PROVIDER", "").strip().lower()
    if p in ("ha_todo", "todoist", "vikunja", "do_api"):
        return p
    if os.environ.get("DO_API_BASE", "").strip():
        return "do_api"
    if os.environ.get("TODOIST_TOKEN", "").strip():
        return "todoist"
    if os.environ.get("VIKUNJA_TOKEN", "").strip() and os.environ.get("VIKUNJA_URL", "").strip():
        return "vikunja"
    return "ha_todo"


class BaseTodoProvider:
    name: str = "base"

    def list_items(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def add_item(self, name: str, quantity: str = "") -> dict[str, Any]:
        raise NotImplementedError

    def complete_item(self, query: str) -> dict[str, Any]:
        raise NotImplementedError

    def remove_item(self, query: str) -> dict[str, Any]:
        raise NotImplementedError


class HaTodoProvider(BaseTodoProvider):
    name = "ha_todo"

    def __init__(self) -> None:
        self.base = os.environ.get("HA_URL", "").rstrip("/")
        self.token = os.environ.get("HA_TOKEN", "")
        self.entity = os.environ.get("HA_TODO_ENTITY", "todo.shopping_list")

    def _hdr(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def list_items(self) -> list[dict[str, Any]]:
        data = _http_json(
            "POST",
            f"{self.base}/api/services/todo/get_items?return_response=true",
            headers=self._hdr(),
            body={"entity_id": self.entity, "status": ["needs_action"]},
        )
        items = (((data or {}).get("service_response") or {}).get(self.entity) or {}).get("items") or []
        return [
            {"id": it.get("uid", ""), "name": it.get("summary", ""), "done": it.get("status") == "completed"}
            for it in items
        ]

    def add_item(self, name: str, quantity: str = "") -> dict[str, Any]:
        label = f"{name} ({quantity})" if quantity else name
        _http_json(
            "POST",
            f"{self.base}/api/services/todo/add_item",
            headers=self._hdr(),
            body={"entity_id": self.entity, "item": label},
        )
        return {"ok": True, "provider": self.name, "added": label}

    def complete_item(self, query: str) -> dict[str, Any]:
        _http_json(
            "POST",
            f"{self.base}/api/services/todo/update_item",
            headers=self._hdr(),
            body={"entity_id": self.entity, "item": query, "status": "completed"},
        )
        return {"ok": True, "provider": self.name, "completed": query}

    def remove_item(self, query: str) -> dict[str, Any]:
        _http_json(
            "POST",
            f"{self.base}/api/services/todo/remove_item",
            headers=self._hdr(),
            body={"entity_id": self.entity, "item": query},
        )
        return {"ok": True, "provider": self.name, "removed": query}


class TodoistProvider(BaseTodoProvider):
    name = "todoist"
    API = "https://api.todoist.com/rest/v2"

    def __init__(self) -> None:
        self.token = os.environ.get("TODOIST_TOKEN", "")
        self.project_id = os.environ.get("TODOIST_PROJECT_ID", "").strip()

    def _hdr(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def list_items(self) -> list[dict[str, Any]]:
        url = f"{self.API}/tasks"
        if self.project_id:
            url += "?" + urllib.parse.urlencode({"project_id": self.project_id})
        tasks = _http_json("GET", url, headers=self._hdr()) or []
        return [{"id": str(t.get("id", "")), "name": t.get("content", ""), "done": bool(t.get("is_completed"))} for t in tasks]

    def add_item(self, name: str, quantity: str = "") -> dict[str, Any]:
        label = f"{name}: {quantity}" if quantity else name
        body: dict[str, Any] = {"content": label}
        if self.project_id:
            body["project_id"] = self.project_id
        t = _http_json("POST", f"{self.API}/tasks", headers=self._hdr(), body=body)
        return {"ok": True, "provider": self.name, "id": str(t.get("id", "")), "added": label}

    def _find_id(self, query: str) -> str:
        q = query.strip().lower()
        for it in self.list_items():
            if it["id"] == query or q in it["name"].lower():
                return it["id"]
        return query

    def complete_item(self, query: str) -> dict[str, Any]:
        tid = self._find_id(query)
        _http_json("POST", f"{self.API}/tasks/{tid}/close", headers=self._hdr())
        return {"ok": True, "provider": self.name, "completed": tid}

    def remove_item(self, query: str) -> dict[str, Any]:
        tid = self._find_id(query)
        _http_json("DELETE", f"{self.API}/tasks/{tid}", headers=self._hdr())
        return {"ok": True, "provider": self.name, "removed": tid}


class VikunjaProvider(BaseTodoProvider):
    name = "vikunja"

    def __init__(self) -> None:
        self.base = os.environ.get("VIKUNJA_URL", "").rstrip("/")
        self.token = os.environ.get("VIKUNJA_TOKEN", "")
        self.project_id = os.environ.get("VIKUNJA_PROJECT_ID", "1").strip()

    def _hdr(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def list_items(self) -> list[dict[str, Any]]:
        tasks = _http_json("GET", f"{self.base}/api/v1/projects/{self.project_id}/tasks", headers=self._hdr()) or []
        return [{"id": str(t.get("id", "")), "name": t.get("title", ""), "done": bool(t.get("done"))} for t in tasks if not t.get("done")]

    def add_item(self, name: str, quantity: str = "") -> dict[str, Any]:
        label = f"{name}: {quantity}" if quantity else name
        t = _http_json(
            "PUT",
            f"{self.base}/api/v1/projects/{self.project_id}/tasks",
            headers=self._hdr(),
            body={"title": label},
        )
        return {"ok": True, "provider": self.name, "id": str(t.get("id", "")), "added": label}

    def _find_id(self, query: str) -> str:
        q = query.strip().lower()
        for it in self.list_items():
            if it["id"] == query or q in it["name"].lower():
                return it["id"]
        return query

    def complete_item(self, query: str) -> dict[str, Any]:
        tid = self._find_id(query)
        _http_json("POST", f"{self.base}/api/v1/tasks/{tid}", headers=self._hdr(), body={"done": True})
        return {"ok": True, "provider": self.name, "completed": tid}

    def remove_item(self, query: str) -> dict[str, Any]:
        tid = self._find_id(query)
        _http_json("DELETE", f"{self.base}/api/v1/tasks/{tid}", headers=self._hdr())
        return {"ok": True, "provider": self.name, "removed": tid}


def get_todo_provider() -> BaseTodoProvider:
    p = detect_provider()
    if p == "todoist":
        return TodoistProvider()
    if p == "vikunja":
        return VikunjaProvider()
    return HaTodoProvider()

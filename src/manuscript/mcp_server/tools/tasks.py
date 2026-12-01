"""Task queue between roles: the orchestrator and agents open tasks, a role's session claims and completes them."""

from __future__ import annotations

from typing import Any

from manuscript.mcp_server.services import compact_json
from manuscript.mcp_server.tools.context import ADMIN, ToolGroup


class TaskTools(ToolGroup):
    def create_task(self, role: str, kind: str, payload: str = "") -> str:
        """Open a task for a role (e.g. role='researcher', kind='research', payload: list of DOIs or a search topic).
        Open 'researcher' tasks are handed to the researcher in the next 'run research' stage."""
        allowed = self.ctx.assignable_roles
        if role == ADMIN or (allowed is not None and role not in allowed):
            options = ", ".join(r for r in allowed or () if r != ADMIN)
            raise ValueError(f"Unknown role: {role}." + (f" Options: {options}" if options else ""))
        if not kind.strip():
            raise ValueError("kind cannot be empty.")
        with self.db.transaction():
            cur = self.db.execute("INSERT INTO tasks(role, kind, payload) VALUES(?,?,?)", (role, kind, payload))
        return f"task {cur.lastrowid}"

    def claim_task(self, kind: str | None = None) -> str:
        """Take the next open task of your own role (atomic; two agents cannot take the same task)."""
        with self.db.transaction():
            q = "SELECT * FROM tasks WHERE status='open' AND role=?"
            args: list[Any] = [self.ctx.role]
            if kind:
                q += " AND kind=?"
                args.append(kind)
            row = self.db.execute(q + " ORDER BY id LIMIT 1", args).fetchone()
            if not row:
                return "(no tasks)"
            self.db.execute("UPDATE tasks SET status='claimed', claimed_by=?, updated=datetime('now') WHERE id=?",
                            (self.ctx.role, row["id"]))
        return compact_json({"task_id": row["id"], "kind": row["kind"], "payload": row["payload"]})

    def submit_result(self, task_id: int, result: str) -> str:
        """Complete a task. result: a 1-3 sentence summary (long content goes into the database, not here)."""
        with self.db.transaction():
            row = self.db.execute("SELECT status, role FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not row or row["status"] != "claimed":
                raise ValueError("The task is not in the claimed state.")
            if row["role"] != self.ctx.role and not self.ctx.is_admin:
                raise ValueError(f"Task {task_id} belongs to the '{row['role']}' role.")
            self.db.execute("UPDATE tasks SET status='done', result=?, updated=datetime('now') WHERE id=?",
                            (result, task_id))
        return "ok"

    def list_tasks(self, status: str | None = None) -> str:
        """Tasks (id | role | kind | status | payload/result)."""
        q, args = "SELECT * FROM tasks", []
        if status:
            q += " WHERE status=?"
            args.append(status)
        rows = self.db.execute(q + " ORDER BY id", args).fetchall()
        return "\n".join(f"{r['id']} | {r['role']} | {r['kind']} | {r['status']} | "
                         f"{(r['result'] or r['payload'])[:80]}" for r in rows) or "(no tasks)"

"""Exercise the example guard with invented SQLite rows and WebUI API doubles."""

import importlib.util
import json
import os
import secrets
import sys
import tempfile
import threading
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

try:
    import sqlalchemy as sa
except ImportError:
    sa = None


SOURCE = Path(__file__).resolve().parents[1] / "examples" / "openwebui_tool.py"


@unittest.skipUnless(sa, "Requires SQLAlchemy for the optional WebUI example")
class GuardTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        spec = importlib.util.spec_from_file_location("weave_tool", SOURCE)
        self.adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.adapter)
        self.guard = self.adapter._permitted
        self.user = SimpleNamespace(id="reader", role="user")
        self.verify = AsyncMock(return_value=self.user)
        self.socket_user = AsyncMock(return_value=self.user.id)
        self.meta = {
            "user_id": "reader",
            "chat_id": "saved",
            "session_id": "socket",
            "model_id": "preset",
            "tool_ids": ["lookup"],
            "params": {"function_calling": "native"},
            "automation_id": None,
            "internal": False,
            "subagent": False,
        }
        self.state = SimpleNamespace(
            user=self.user,
            auth_type="jwt",
            claims={"typ": "session", "id": "reader"},
            metadata=self.meta.copy(),
        )
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        self.conn = self.enterContext(engine.connect())

        @asynccontextmanager
        async def session():
            yield SimpleNamespace(scalar=AsyncMock(side_effect=self.conn.scalar))

        modules = {
            "open_webui.internal.db": SimpleNamespace(get_async_db_context=session),
            "open_webui.utils.auth": SimpleNamespace(
                get_optional_verified_user_from_request=self.verify
            ),
            "open_webui.socket.main": SimpleNamespace(
                get_user_id_from_session_pool=self.socket_user
            ),
            "open_webui.utils.chat_id": SimpleNamespace(
                is_saved_chat_id=lambda cid: cid == "saved"
            ),
        }
        schema = sa.MetaData()

        def table(module, name, fields):
            types = {"meta": sa.JSON, "active": sa.Boolean, "is_active": sa.Boolean}
            tbl = sa.Table(
                name, schema, *(sa.Column(k, types.get(k, sa.Text)) for k in fields.split())
            )
            modules["open_webui.models." + module] = SimpleNamespace(**{name: tbl.c})
            return tbl

        self.auth = table("auths", "Auth", "id active")
        self.account = table("users", "User", "id role")
        self.chat = table("chats", "Chat", "id user_id share_id folder_id task_id meta")
        self.share = table("shared_chats", "SharedChat", "chat_id")
        self.tool = table("tools", "Tool", "id is_active")
        self.model = table("models", "Model", "id is_active meta")
        self.grant = table(
            "access_grants",
            "AccessGrant",
            "resource_type resource_id principal_type principal_id permission",
        )
        self.groups = table("groups", "Group", "id")
        self.member = sa.Table(
            "membership", schema, sa.Column("user_id", sa.Text), sa.Column("group_id", sa.Text)
        )
        modules["open_webui.models.groups"].user_group_memberships = lambda ids, include_inherited: (
            sa.select(self.member).where(self.member.c.user_id.in_(ids)).subquery()
        )
        # Restore only the simulated host modules. Native encoder modules may
        # be imported lazily while a test runs and cannot safely be reloaded.
        for name, replacement in modules.items():
            if name in sys.modules:
                self.addCleanup(sys.modules.__setitem__, name, sys.modules[name])
            else:
                self.addCleanup(sys.modules.pop, name, None)
            sys.modules[name] = replacement
        with self.conn.begin():
            schema.create_all(self.conn)
            for tbl, row in [
                (self.auth, ("reader", True)),
                (self.account, ("reader", "user")),
                (self.chat, ("saved", "reader", None, None, None, {})),
                (
                    self.model,
                    (
                        "preset",
                        True,
                        {
                            "toolIds": ["lookup"],
                            "capabilities": {"builtin_tools": False},
                        },
                    ),
                ),
                (self.tool, ("lookup", True)),
                (self.grant, ("tool", "lookup", "user", "reader", "read")),
                (self.grant, ("model", "preset", "group", "staff", "read")),
                (self.groups, ("staff",)),
                (self.member, ("reader", "staff")),
            ]:
                self.conn.execute(tbl.insert().values(row))

    async def allowed(self, tool="lookup"):
        return await self.guard(
            vars(self.user), SimpleNamespace(state=self.state), self.meta, tool, "preset", "lookup"
        )

    @unittest.skipUnless(
        os.environ.get("DISCOVERY_WEAVE_MODEL_DIR"), "Requires the verified local encoder"
    )
    async def test_fictional_assistant_with_real_encoder_and_revocation(self):
        from discovery_weave.demo import generate
        from discovery_weave.http import make_server
        from discovery_weave.intake import iter_documents
        from discovery_weave.semantic import LocalEncoder
        from discovery_weave.store import CaseIndex

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        generate(root / "input")
        db = root / "new.sqlite3"
        encoder = LocalEncoder(os.environ["DISCOVERY_WEAVE_MODEL_DIR"])
        with CaseIndex(db) as index:
            for label, mode in (("first", None), ("supplement", "path")):
                docs = iter_documents(root / "input" / label, label, text_mode=mode)
                index.ingest(label, docs, encoder=encoder)
        key = root / "key"
        key.write_text(secrets.token_urlsafe(), encoding="ascii")
        key.chmod(0o600)
        server = self.enterContext(
            make_server(
                None,
                key,
                encoder=encoder,
                store_factory=lambda: CaseIndex(db, readonly=True),
            )
        )
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.adapter._PORT = server.server_port
        self.adapter._TOKEN = key
        self.adapter._MODEL = "preset"
        self.adapter._TOOL = "lookup"
        tool = self.adapter.Tools()
        emit = AsyncMock()
        context = {
            "__user__": vars(self.user),
            "__request__": SimpleNamespace(state=self.state),
            "__metadata__": self.meta,
            "__id__": "lookup",
            "__event_emitter__": emit,
        }
        overview = json.loads(await tool.weave_overview(**context))
        self.assertEqual(overview["productions"], 2)
        self.assertEqual(overview["coverage"]["missing_passages"], 0)
        for label, expected in (("first", "Tuesday"), ("supplement", "Friday")):
            answer = json.loads(
                await tool.weave_search("When is the shuttle leaving?", label, **context)
            )
            hit = next(s for s in answer["sources"] if expected in s["text"])
            self.assertEqual(hit["production"], label)
            opened = json.loads(await tool.weave_read(hit["passage_id"], **context))
            self.assertIn(hit, opened["sources"])
            self.assertTrue(
                any(e.args[0]["data"]["document"] == [hit["text"]] for e in emit.await_args_list)
            )
        self.conn.execute(self.grant.delete().where(self.grant.c.resource_type == "tool"))
        before = emit.await_count
        with patch.object(self.adapter, "_post") as network:
            self.assertIn("error", json.loads(await tool.weave_read(hit["passage_id"], **context)))
            network.assert_not_called()
        self.assertEqual(before, emit.await_count)

    async def test_direct_and_group_access_then_revocation(self):
        self.assertTrue(await self.allowed())
        self.conn.execute(self.member.delete())
        self.assertFalse(await self.allowed())

    async def test_admin_also_needs_both_read_grants(self):
        self.user.role = "admin"
        self.conn.execute(self.account.update().values(role="admin"))
        self.assertTrue(await self.allowed())
        self.conn.execute(
            self.grant.update()
            .where(self.grant.c.resource_type == "tool")
            .values(permission="write")
        )
        self.assertFalse(await self.allowed())

    async def test_request_binding_and_revoked_session(self):
        self.assertFalse(await self.allowed("other"))
        for claim in ({"id": "other"}, {"typ": "automation"}, {"typ": "subagent"}):
            with patch.dict(self.state.claims, claim):
                self.assertFalse(await self.allowed())
        for changes in (
            {"model_id": "other"},
            {"chat_id": "other"},
            {"user_id": "other"},
            {"session_id": "other"},
            {"tool_ids": ["lookup", "other"]},
            {"params": {"function_calling": "legacy"}},
            {"internal": True},
            {"subagent": True},
            {"automation_id": "job"},
            {"machine_id": "external"},
            {"files": [{}]},
            {"skill_ids": ["extra"]},
            {"features": {"web_search": True}},
            {"features": {"memory": True}},
            {"features": {"video_generation": True}},
            {"features": {"voice": True}},
        ):
            for obj in (self.state.metadata, self.meta):
                with patch.dict(obj, changes):
                    self.assertFalse(await self.allowed())
        self.socket_user.return_value = "other"
        self.assertFalse(await self.allowed())
        self.socket_user.return_value = "reader"
        self.verify.return_value = None
        self.assertFalse(await self.allowed())
        self.verify.side_effect = RuntimeError()
        self.assertFalse(await self.allowed())

    async def test_disallowed_database_states(self):
        for change in (
            self.chat.update().values(user_id="other"),
            self.chat.update().values(share_id="shared"),
            self.chat.update().values(folder_id="folder"),
            self.chat.update().values(meta={"automation_id": "job"}),
            self.share.insert().values(chat_id="saved"),
            self.model.update().values(meta={"toolIds": ["other"]}),
            self.model.update().values(meta={"toolIds": ["lookup"]}),
            self.model.update().values(
                meta={"toolIds": ["lookup"], "capabilities": {"builtin_tools": True}}
            ),
            self.model.update().values(is_active=False),
            self.tool.update().values(is_active=False),
            self.account.update().values(role="pending"),
            self.auth.update().values(active=False),
            self.grant.insert().values(("tool", "lookup", "user", "*", "read")),
            self.grant.insert().values(("model", "preset", "anyone", "*", "read")),
        ):
            self.conn.execute(change)
            self.assertFalse(await self.allowed())
            self.conn.rollback()
            self.assertTrue(await self.allowed())

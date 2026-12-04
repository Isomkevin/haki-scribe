"""kv_store: expiring shared state (room-mic presence, join codes)."""

import os
import tempfile
import time
import unittest
from unittest import mock

from app.services import kv_store


class KvStoreTests(unittest.TestCase):
    def tearDown(self):
        kv_store.use_backend(None)
        kv_store.clear_memory()

    def test_file_backend_survives_a_restart_and_expires(self):
        path = os.path.join(tempfile.mkdtemp(), "kv.json")
        with mock.patch.dict(os.environ, {"HAKISCRIBE_KV_FILE": path}):
            kv_store.use_backend("file")
            kv_store.put("a", {"x": 1}, 60)
            kv_store.put("old", {"x": 2}, 0.01)
            kv_store.clear_memory()  # "restart"
            time.sleep(0.02)
            self.assertEqual(kv_store.get("a"), {"x": 1})
            self.assertIsNone(kv_store.get("old"))
            self.assertEqual(kv_store.update("a", {"y": 2}, 60), {"x": 1, "y": 2})
            kv_store.delete("a")
            self.assertIsNone(kv_store.get("a"))

    def test_database_errors_fall_back_to_memory(self):
        kv_store.use_backend("supabase")
        with mock.patch.object(kv_store, "_client", side_effect=RuntimeError("db down")):
            kv_store.put("k", {"v": 1}, 60)
            self.assertEqual(kv_store.get("k"), {"v": 1})

    def test_supabase_backend_shape(self):
        kv_store.use_backend("supabase")
        calls = []

        class Q:
            def __getattr__(self, name):
                def f(*a, **k):
                    calls.append((name, a))
                    return self
                return f

            def execute(self):
                return type("R", (), {"data": [{"value": {"v": 3}, "expires_at": "x"}]})()

        client = type("C", (), {"table": lambda self, name: (calls.append(("table", (name,))), Q())[1]})()
        with mock.patch.object(kv_store, "_client", return_value=client):
            kv_store.put("k", {"v": 3}, 60)
            self.assertEqual(kv_store.get("k"), {"v": 3})
        self.assertIn(("table", ("haki_kv",)), calls)
        self.assertTrue(any(name == "upsert" for name, _ in calls))


if __name__ == "__main__":
    unittest.main()

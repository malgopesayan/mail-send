import unittest
from unittest.mock import patch

import dashboard_cache as cache


class Doc:
    exists = True

    def __init__(self, key, title=""):
        self.id = key
        self.title = title

    def to_dict(self):
        return dict(created_at=self.id, title=self.title)


class DashboardTest(unittest.TestCase):
    def setUp(self):
        cache.forget("a")
        cache.forget("b")
        self.docs = {str(i): Doc(str(i)) for i in range(1000, 1620)}
        self.reads = 0

    def page(self, cursor, size):
        keys = sorted(self.docs, reverse=True)
        if cursor:
            keys = [k for k in keys if k < cursor["id"]]
        return self.fetch(keys[:size])

    def fetch(self, keys):
        self.reads += len(keys)
        return [self.docs[k] for k in keys if k in self.docs]

    def read(self, uid="a"):
        return cache.read(uid, self.page, self.fetch)

    def test_reads_and_isolation(self):
        self.assertEqual(len(self.read()), 600)
        self.read()
        self.assertEqual(self.reads, 600)
        self.docs["1619"] = Doc("1619", "changed")
        cache.changed("a", ["1619"])
        self.assertEqual(self.read()[0]["title"], "changed")
        self.assertEqual(self.reads, 601)
        self.docs.clear()
        self.assertEqual(self.read("b"), [])
        self.assertEqual(len(self.read()), 600)

    def test_cursor_after_delete_and_insert(self):
        self.read()
        del self.docs["1020"]
        cache.changed("a", ["1020"])
        self.assertEqual(self.read()[-1]["id"], "1019")
        self.assertEqual(self.reads, 602)
        self.docs["1700"] = Doc("1700")
        cache.changed("a", ["1700"])
        rows = self.read()
        self.assertEqual((len(rows), rows[0]["id"], rows[-1]["id"]), (600, "1700", "1021"))

    def test_retry_and_inflight_change(self):
        self.read()
        cache.changed("a", ["1619"])
        def fail(keys):
            cache.changed("a", ["1618"])
            raise RuntimeError("quota")
        with self.assertRaises(RuntimeError):
            cache.read("a", self.page, fail)
        self.read()
        self.assertEqual(self.reads, 602)

    def test_expiry_and_purge(self):
        self.read()
        self.docs.clear()
        with patch.object(cache, "monotonic", return_value=float("inf")):
            self.assertEqual(self.read(), [])
        self.docs["1000"] = Doc("1000")
        cache.forget("a")
        self.assertEqual(len(self.read()), 1)

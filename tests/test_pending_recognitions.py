import unittest

from server.pending_recognitions import PendingRecognitionStore


class PendingRecognitionStoreTests(unittest.TestCase):
    def setUp(self):
        self.now = 10.0
        self.store = PendingRecognitionStore(
            ttl_seconds=5,
            clock=lambda: self.now,
        )

    def test_recognition_is_branch_scoped_and_single_use(self):
        token = self.store.create("BRANCH_A", {"customer_id": 7})

        with self.assertRaises(ValueError):
            self.store.get("BRANCH_B", token)

        self.assertEqual(self.store.consume("BRANCH_A", token), {"customer_id": 7})
        with self.assertRaises(ValueError):
            self.store.consume("BRANCH_A", token)

    def test_new_scan_invalidates_previous_recognition_for_branch(self):
        old_token = self.store.create("BRANCH_A", {"customer_id": 7})
        new_token = self.store.create("BRANCH_A", {"customer_id": 8})

        with self.assertRaises(ValueError):
            self.store.get("BRANCH_A", old_token)
        self.assertEqual(self.store.get("BRANCH_A", new_token), {"customer_id": 8})

    def test_expired_recognition_cannot_be_used(self):
        token = self.store.create("BRANCH_A", {"customer_id": 7})
        self.now += 5

        with self.assertRaisesRegex(ValueError, "hết hạn"):
            self.store.get("BRANCH_A", token)


if __name__ == "__main__":
    unittest.main()

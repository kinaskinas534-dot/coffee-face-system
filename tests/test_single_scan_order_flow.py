import base64
import importlib
import json
import sys
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from prometheus_client import REGISTRY

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))


class FakeDatabase(types.ModuleType):
    EMBEDDING_MODEL = "buffalo_l"

    def __init__(self):
        super().__init__("database")
        self.orders = []
        self.scans = []
        self.matches = []

    def init_db(self):
        pass

    def find_customer_candidates_multi(self, embeddings):
        return self.matches

    def add_scan_event(self, branch_id, status, customer_id=None, similarity_score=None):
        self.scans.append((branch_id, status, customer_id, similarity_score))

    def get_customer_by_name(self, full_name):
        return None

    def add_new_customer(self, name, embedding):
        return 101

    def add_customer_embedding(self, customer_id, embedding, source_key):
        pass

    def add_order(self, customer_id, branch_id, item_name, note="", price=0, quantity=1):
        self.orders.append((customer_id, branch_id, item_name, note, price, quantity))

    def get_latest_order(self, customer_id):
        return {"item_name": "Test", "branch_id": "BRANCH_A"}

    def get_favorite_drinks(self, customer_id, limit=3):
        return []


class FakeFaceRecognitionService:
    model_name = "buffalo_l"

    def __init__(self):
        self.calls = 0

    def get_face_candidates(self, frame):
        self.calls += 1
        return [{"embedding": np.ones(512, dtype=np.float32), "quality": 1.0}]


class FakeChannel:
    def __init__(self):
        self.responses = []
        self.acked = []

    def queue_declare(self, **kwargs):
        pass

    def basic_publish(self, **kwargs):
        self.responses.append(json.loads(kwargs["body"].decode("utf-8")))

    def basic_ack(self, delivery_tag):
        self.acked.append(delivery_tag)

    def basic_nack(self, delivery_tag, requeue):
        raise AssertionError(f"Unexpected nack: {delivery_tag}, {requeue}")


class SingleScanOrderFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fake_db = FakeDatabase()
        fake_ai_module = types.ModuleType("ai_model")
        setattr(fake_ai_module, "FaceRecognitionService", FakeFaceRecognitionService)
        with patch.dict(sys.modules, {"database": fake_db, "ai_model": fake_ai_module}):
            cls.server = importlib.import_module("server.main")
        cls.fake_db = fake_db

    def setUp(self):
        self.fake_db.orders.clear()
        self.fake_db.scans.clear()
        self.fake_db.matches = []
        setattr(self.server, "ai_service", FakeFaceRecognitionService())
        setattr(
            self.server,
            "pending_recognitions",
            self.server.PendingRecognitionStore(),
        )
        self.channel = FakeChannel()

    @staticmethod
    def _request_body(payload):
        return json.dumps(payload).encode("utf-8")

    def _identify(self, published_at=None):
        success, encoded = cv2.imencode(
            ".jpg", np.zeros((24, 24, 3), dtype=np.uint8)
        )
        self.assertTrue(success)
        image = base64.b64encode(encoded).decode("ascii")
        payload = {
            "branch_id": "BRANCH_A",
            "operation": "identify",
            "image_base64": image,
        }
        if published_at is not None:
            payload["published_at"] = published_at
        self.server.process_request(
            self.channel,
            types.SimpleNamespace(delivery_tag=1),
            None,
            self._request_body(payload),
        )
        return self.channel.responses[-1]

    def test_request_metrics_capture_queue_wait_and_operation(self):
        metric_names = (
            "coffee_face_queue_wait_seconds_count",
            "coffee_face_worker_process_seconds_count",
            "coffee_face_requests_completed_total",
        )
        before = {
            name: REGISTRY.get_sample_value(name, {"operation": "identify"}) or 0
            for name in metric_names
        }

        self._identify(published_at=time.time() - 0.1)

        for name in metric_names:
            self.assertEqual(
                REGISTRY.get_sample_value(name, {"operation": "identify"}),
                before[name] + 1,
                name,
            )

    def test_order_uses_first_scan_without_processing_an_image_again(self):
        identified = self._identify()
        token = identified["recognition_token"]
        self.assertEqual(identified["status"], "UNKNOWN_CUSTOMER")
        self.assertEqual(self.server.ai_service.calls, 1)

        self.server.process_request(
            self.channel,
            types.SimpleNamespace(delivery_tag=2),
            None,
            self._request_body(
                {
                    "branch_id": "BRANCH_A",
                    "operation": "place_order",
                    "recognition_token": token,
                    "new_customer_name": "Test Customer",
                    "order_items": [
                        {"item_name": "Latte", "price": 30000, "quantity": 1}
                    ],
                }
            ),
        )

        self.assertEqual(self.server.ai_service.calls, 1)
        self.assertEqual(self.fake_db.orders, [
            (101, "BRANCH_A", "Latte", "", 30000, 1)
        ])
        self.assertEqual(len(self.fake_db.scans), 1)
        self.assertEqual(self.channel.responses[-1]["status"], "NEW_CUSTOMER")
        self.assertEqual(self.channel.acked, [1, 2])

    def test_confirmed_customer_order_uses_the_same_scan(self):
        self.fake_db.matches = [(42, "Known Customer", 0.9)]
        identified = self._identify()

        self.assertEqual(identified["status"], "KNOWN_CUSTOMER")
        self.server.process_request(
            self.channel,
            types.SimpleNamespace(delivery_tag=2),
            None,
            self._request_body(
                {
                    "branch_id": "BRANCH_A",
                    "operation": "place_order",
                    "recognition_token": identified["recognition_token"],
                    "confirmed_customer_id": 42,
                    "order_items": [
                        {"item_name": "Americano", "price": 25000, "quantity": 2}
                    ],
                }
            ),
        )

        self.assertEqual(self.server.ai_service.calls, 1)
        self.assertEqual(self.fake_db.orders, [
            (42, "BRANCH_A", "Americano", "", 25000, 2)
        ])
        self.assertEqual(self.channel.responses[-1]["status"], "KNOWN_CUSTOMER")


if __name__ == "__main__":
    unittest.main()

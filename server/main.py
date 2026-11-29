"""Central face-recognition worker consuming requests from branch clients."""

import base64
import json
import math
import re
import sys
import time
import uuid
from pathlib import Path

import cv2
import numpy as np
import pika
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from prometheus_client import Counter, Histogram, start_http_server

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from rabbitmq_config import connection_parameters

from ai_model import FaceRecognitionService
import database as db
from observability import start_workflow_span, tracer
from pending_recognitions import PendingRecognitionStore


REQUEST_QUEUE = "face_requests"
RESPONSE_QUEUE_PREFIX = "face_responses."
BRANCH_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
MATCH_THRESHOLD = 0.50
REVIEW_THRESHOLD = 0.35
MATCH_MARGIN = 0.08
pending_recognitions = PendingRecognitionStore(ttl_seconds=300)
REQUESTS_RECEIVED = Counter(
    "coffee_face_requests_received_total",
    "Requests delivered to the Coffee Face worker",
    ["operation"],
)
REQUESTS_COMPLETED = Counter(
    "coffee_face_requests_completed_total",
    "Requests successfully acknowledged by the Coffee Face worker",
    ["operation"],
)
REQUEST_ERRORS = Counter(
    "coffee_face_request_errors_total",
    "Requests that failed during Coffee Face worker processing",
    ["operation"],
)
QUEUE_WAIT_SECONDS = Histogram(
    "coffee_face_queue_wait_seconds",
    "Time requests spent waiting in the RabbitMQ request queue",
    ["operation"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
WORKER_PROCESS_SECONDS = Histogram(
    "coffee_face_worker_process_seconds",
    "Time spent processing requests in the Coffee Face worker",
    ["operation"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60),
)


def response_queue_name(branch_id):
    """Use one RabbitMQ response queue per branch so clients cannot steal replies."""
    if not isinstance(branch_id, str) or not BRANCH_ID_PATTERN.fullmatch(branch_id):
        raise ValueError("branch_id must contain 1-80 letters, digits, '_' or '-'")
    return f"{RESPONSE_QUEUE_PREFIX}{branch_id}"


db.init_db()
# Duplicate customer records are intentionally never merged at startup. Merging
# changes customer IDs and order ownership, so an operator must review it first.
ai_service = FaceRecognitionService()
if ai_service.model_name != db.EMBEDDING_MODEL:
    raise RuntimeError(
        f"Model InsightFace ({ai_service.model_name}) không khớp model DB "
        f"({db.EMBEDDING_MODEL})"
    )


def _publish_response(channel, response):
    queue_name = response_queue_name(response["branch_id"])
    channel.queue_declare(queue=queue_name, durable=True)
    with tracer.start_as_current_span(
        "rabbitmq.publish_response",
        attributes={
            "messaging.destination.name": queue_name,
            "coffee_face.response.status": response.get("status", "unknown"),
        },
    ):
        channel.basic_publish(
            exchange="",
            routing_key=queue_name,
            body=json.dumps(response, ensure_ascii=False).encode("utf-8"),
            properties=pika.BasicProperties(content_type="application/json", delivery_mode=2),
        )


def _log_result(response):
    """Print the branch, customer, current order and one favorite on the server."""
    status = response.get("status")
    print("\n========== KẾT QUẢ SERVER ==========")
    print(f"Chi nhánh: {response.get('branch_id')}")
    if status in {"KNOWN_CUSTOMER", "NEW_CUSTOMER"}:
        label = "Khách quen" if status == "KNOWN_CUSTOMER" else "Khách mới"
        print(f"{label}: {response.get('customer_name')} (ID {response.get('customer_id')})")
    elif status == "POSSIBLE_MATCH":
        print(
            f"Chưa xác định chắc: {response.get('candidate_customer_name')} "
            f"(ID {response.get('candidate_customer_id')})"
        )
    else:
        print(response.get("message", status))
    if response.get("saved_order"):
        print(
            f"Món vừa gọi: {response['saved_order']} | "
            f"Tổng: {response.get('order_total', 0):,} ₫"
        )
    favorites = response.get("favorite_drinks", [])
    if favorites:
        print(f"Món yêu thích: {favorites[0]['item_name']}")
    print("====================================\n")


def _validate_order_items(data, operation):
    items = data.get("order_items")
    if items is None:
        # Support older clients for identification only; their orders must use
        # the explicit place_order operation to avoid saving during recognition.
        legacy_item = data.get("order_item", "")
        if not isinstance(legacy_item, str):
            raise ValueError("order_item phải là chuỗi")
        items = [
            {"item_name": item.strip(), "price": 0, "quantity": 1}
            for item in legacy_item.split(",") if item.strip()
        ]
    if not isinstance(items, list) or len(items) > 10:
        raise ValueError("order_items phải là danh sách tối đa 10 món")
    if operation == "place_order" and not items:
        raise ValueError("Chọn ít nhất một món trước khi tạo đơn")

    cleaned = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Mỗi món phải có tên, giá và số lượng")
        name, price, quantity = (
            item.get("item_name"), item.get("price", 0), item.get("quantity", 1)
        )
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            raise ValueError("Tên món không hợp lệ (tối đa 120 ký tự)")
        if isinstance(price, bool) or not isinstance(price, int) or not 0 <= price <= 100_000_000:
            raise ValueError("Giá món phải là số nguyên không âm")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= 99:
            raise ValueError("Số lượng mỗi món phải từ 1 đến 99")
        cleaned.append({"item_name": name.strip(), "price": price, "quantity": quantity})
    return cleaned


def _match_faces(face_candidates):
    embeddings = [candidate["embedding"] for candidate in face_candidates]
    candidates = db.find_customer_candidates_multi(embeddings)
    customer_id, customer_name, score = candidates[0] if candidates else (None, None, -1.0)
    runner_up_score = candidates[1][2] if len(candidates) > 1 else -1.0
    confident = (
        customer_id is not None
        and score >= MATCH_THRESHOLD
        and score - runner_up_score >= MATCH_MARGIN
    )
    possible = customer_id is not None and (
        score >= REVIEW_THRESHOLD or (score >= MATCH_THRESHOLD and not confident)
    )
    return customer_id, customer_name, score, confident, possible


def _record_scan(branch_id, status, customer_id=None, score=None):
    with tracer.start_as_current_span(
        "sqlite.record_scan",
        attributes={"coffee_face.scan.status": status},
    ):
        db.add_scan_event(branch_id, status, customer_id=customer_id, similarity_score=score)


def _process_request(ch, method, properties, body):
    """Handle a recognition-only request or a separately confirmed order."""
    branch_id = None
    workflow_id = None
    operation = "invalid"
    started_at = time.perf_counter()
    request_counted = False
    try:
        data = json.loads(body.decode("utf-8"))
        branch_id = data.get("branch_id")
        workflow_id = data.get("workflow_id")
        requested_operation = data.get("operation", "identify")
        if isinstance(requested_operation, str) and requested_operation in {
            "identify", "place_order"
        }:
            operation = requested_operation
        REQUESTS_RECEIVED.labels(operation).inc()
        request_counted = True
        published_at = data.get("published_at")
        if (
            isinstance(published_at, (int, float))
            and not isinstance(published_at, bool)
            and math.isfinite(published_at)
            and 0 < published_at <= time.time()
        ):
            queue_wait = max(0.0, time.time() - published_at)
            QUEUE_WAIT_SECONDS.labels(operation).observe(queue_wait)
            with tracer.start_as_current_span(
                "rabbitmq.queue_wait",
                start_time=int(published_at * 1_000_000_000),
                attributes={
                    "messaging.destination.name": REQUEST_QUEUE,
                    "coffee_face.queue_wait_seconds": queue_wait,
                },
            ):
                pass
        response_queue_name(branch_id)
        if operation not in {"identify", "place_order"}:
            raise ValueError("operation phải là identify hoặc place_order")

        if operation == "identify":
            pending_recognitions.discard_branch(branch_id)
            images_b64 = data.get("images_base64")
            if images_b64 is None:
                images_b64 = [data.get("image_base64")]
            if (
                not isinstance(images_b64, list)
                or not 1 <= len(images_b64) <= 8
                or any(not isinstance(image, str) or not image for image in images_b64)
            ):
                raise ValueError("Request phải có từ 1 đến 8 ảnh base64 hợp lệ")
        else:
            images_b64 = []

        order_items = _validate_order_items(data, operation)
        order_note = data.get("order_note", "")
        new_customer_name = data.get("new_customer_name", "")
        confirmed_customer_id = data.get("confirmed_customer_id")
        recognition_token = data.get("recognition_token")
        if not isinstance(order_note, str) or len(order_note) > 300:
            raise ValueError("Ghi chú phải là chuỗi tối đa 300 ký tự")
        if not isinstance(new_customer_name, str) or len(new_customer_name.strip()) > 100:
            raise ValueError("Tên khách mới phải là chuỗi tối đa 100 ký tự")
        order_note = order_note.strip()
        new_customer_name = new_customer_name.strip()
        if confirmed_customer_id is not None and (
            isinstance(confirmed_customer_id, bool)
            or not isinstance(confirmed_customer_id, int)
            or confirmed_customer_id < 1
        ):
            raise ValueError("confirmed_customer_id không hợp lệ")
        if operation == "identify":
            # The first request may only identify; it cannot create profiles/orders.
            order_items = []
            confirmed_customer_id = None
            new_customer_name = ""
        else:
            if not isinstance(recognition_token, str) or not recognition_token:
                raise ValueError("Thiếu kết quả nhận diện; hãy quét webcam trước khi đặt đơn.")
            if bool(confirmed_customer_id) == bool(new_customer_name):
                raise ValueError("Cần xác nhận đúng một trong: khách quen hoặc tên khách mới")
            recognition = pending_recognitions.get(branch_id, recognition_token)

        order_display = ", ".join(
            f"{item['item_name']} x{item['quantity']}" if item["quantity"] > 1
            else item["item_name"] for item in order_items
        ) or None
        order_total = sum(item["price"] * item["quantity"] for item in order_items)

        print(f"[*] Nhận request ({operation}) từ chi nhánh: {branch_id}")
        face_candidates = []
        if operation == "identify":
            with tracer.start_as_current_span(
                "insightface.detect_faces",
                attributes={"coffee_face.image_count": len(images_b64)},
            ):
                for image_b64 in images_b64:
                    image_bytes = base64.b64decode(image_b64, validate=True)
                    frame = cv2.imdecode(
                        np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR
                    )
                    if frame is None:
                        raise ValueError("Không giải mã được ảnh; hãy gửi ảnh JPEG/PNG hợp lệ")
                    candidates = ai_service.get_face_candidates(frame)
                    if candidates:
                        face_candidates.append(max(candidates, key=lambda item: item["quality"]))

        response = {"branch_id": branch_id, "workflow_id": workflow_id}
        if operation == "identify" and not face_candidates:
            response.update(
                status="NO_FACE_DETECTED",
                stage="identified" if operation == "identify" else "order",
                message="Không phát hiện khuôn mặt; chưa tạo hồ sơ và chưa lưu đơn.",
                saved_order=None,
                order_total=0,
            )
            _record_scan(branch_id, response["status"])
        else:
            if operation == "identify":
                best_face = max(face_candidates, key=lambda item: item["quality"])
                with tracer.start_as_current_span("sqlite.match_customer") as match_span:
                    customer_id, customer_name, score, confident, possible = _match_faces(
                        face_candidates
                    )
                    match_span.set_attribute("coffee_face.match.status", (
                        "KNOWN_CUSTOMER" if confident else
                        "POSSIBLE_MATCH" if possible else "UNKNOWN_CUSTOMER"
                    ))
            else:
                best_face = {"embedding": recognition["embedding"]}
                customer_id = recognition["customer_id"]
                customer_name = recognition["customer_name"]
                score = recognition["score"]
                confident = recognition["confident"]
                possible = recognition["possible"]

            if operation == "identify":
                if confident:
                    response.update(
                        status="KNOWN_CUSTOMER",
                        stage="identified",
                        customer_id=customer_id,
                        customer_name=customer_name,
                        latest_order=db.get_latest_order(customer_id),
                        favorite_drinks=db.get_favorite_drinks(customer_id, limit=1),
                        similarity_score=float(score),
                    )
                elif possible:
                    response.update(
                        status="POSSIBLE_MATCH",
                        stage="identified",
                        candidate_customer_id=customer_id,
                        candidate_customer_name=customer_name,
                        similarity_score=float(score),
                        message=(
                            "Có hồ sơ gần giống nhưng chưa đủ chắc. "
                            "Nếu xác nhận đây là khách mới, nhập tên để tạo hồ sơ và lưu đơn. "
                            "Chưa tạo hồ sơ và chưa lưu đơn."
                        ),
                    )
                else:
                    response.update(
                        status="UNKNOWN_CUSTOMER",
                        stage="identified",
                        message="Chưa có hồ sơ phù hợp. Nhập tên khách để tạo hồ sơ và đặt đơn.",
                    )
                _record_scan(
                    branch_id,
                    response["status"],
                    customer_id=response.get("customer_id"),
                    score=response.get("similarity_score"),
                )
                response["recognition_token"] = pending_recognitions.create(
                    branch_id,
                    {
                        "embedding": best_face["embedding"],
                        "customer_id": customer_id if confident else None,
                        "customer_name": customer_name if confident else None,
                        "score": float(score),
                        "confident": confident,
                        "possible": possible,
                    },
                )
            else:
                status = None
                if confirmed_customer_id is not None:
                    if not confident or customer_id != confirmed_customer_id:
                        raise ValueError(
                            "Hồ sơ xác nhận không khớp với kết quả nhận diện. "
                            "Hãy quét lại và xác nhận đúng khách."
                        )
                    status = "KNOWN_CUSTOMER"
                elif confident:
                    # A clearly known face must not be enrolled under a second name.
                    response.update(
                        status="KNOWN_CUSTOMER",
                        stage="identified",
                        customer_id=customer_id,
                        customer_name=customer_name,
                        latest_order=db.get_latest_order(customer_id),
                        favorite_drinks=db.get_favorite_drinks(customer_id, limit=1),
                        similarity_score=float(score),
                        recognition_token=recognition_token,
                        message="Kết quả nhận diện khớp khách quen. Xác nhận hồ sơ trước khi lưu đơn.",
                    )
                elif db.get_customer_by_name(new_customer_name) is not None:
                    raise ValueError(
                        "Tên này đã có hồ sơ. Hãy nhận diện và xác nhận khách quen đó."
                    )
                else:
                    customer_name = new_customer_name
                    status = "NEW_CUSTOMER"

                if status is not None:
                    pending_recognitions.consume(branch_id, recognition_token)
                    if status == "NEW_CUSTOMER":
                        with tracer.start_as_current_span("sqlite.create_customer"):
                            customer_id = db.add_new_customer(
                                new_customer_name, best_face["embedding"]
                            )
                        print(f"[!] Tạo hồ sơ khách mới {customer_name} tại {branch_id}")
                    if confirmed_customer_id is not None:
                        db.add_customer_embedding(
                            customer_id,
                            best_face["embedding"],
                            f"confirmed:{branch_id}:{uuid.uuid4().hex}",
                        )
                    for item in order_items:
                        with tracer.start_as_current_span(
                            "sqlite.save_order_item",
                            attributes={"coffee_face.order.quantity": item["quantity"]},
                        ):
                            db.add_order(
                                customer_id, branch_id, item["item_name"], order_note,
                                price=item["price"], quantity=item["quantity"],
                            )
                    response.update(
                        status=status,
                        stage="order",
                        customer_id=customer_id,
                        customer_name=customer_name,
                        latest_order=db.get_latest_order(customer_id),
                        favorite_drinks=db.get_favorite_drinks(customer_id, limit=1),
                        similarity_score=float(score) if score >= 0 else None,
                        saved_order=order_display,
                        order_total=order_total,
                    )
                    print(
                        f"[+] Đã lưu đơn cho {customer_name} tại {branch_id}: "
                        f"{order_display}"
                    )

        trace.get_current_span().set_attribute(
            "coffee_face.request.status", response.get("status", "UNKNOWN")
        )
        _log_result(response)
        _publish_response(ch, response)
        trace.get_current_span().add_event("rabbitmq.ack")
        ch.basic_ack(delivery_tag=method.delivery_tag)
        REQUESTS_COMPLETED.labels(operation).inc()
    except Exception as exc:
        span = trace.get_current_span()
        span.record_exception(exc)
        span.set_status(Status(StatusCode.ERROR, str(exc)))
        span.set_attribute("coffee_face.request.status", "ERROR")
        if not request_counted:
            REQUESTS_RECEIVED.labels(operation).inc()
        REQUEST_ERRORS.labels(operation).inc()
        print(f"[!] Không xử lý được request: {exc}")
        if isinstance(branch_id, str) and BRANCH_ID_PATTERN.fullmatch(branch_id):
            try:
                _publish_response(
                    ch,
                    {
                        "branch_id": branch_id,
                        "workflow_id": workflow_id,
                        "status": "ERROR",
                        "message": str(exc),
                    },
                )
                ch.basic_ack(delivery_tag=method.delivery_tag)
                REQUESTS_COMPLETED.labels(operation).inc()
                return
            except Exception as publish_error:
                print(f"[!] Không gửi được phản hồi lỗi: {publish_error}")
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
    finally:
        WORKER_PROCESS_SECONDS.labels(operation).observe(
            time.perf_counter() - started_at
        )


def process_request(ch, method, properties, body):
    """Create one trace per workflow and process this RabbitMQ delivery."""
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:
        return _process_request(ch, method, properties, body)
    if not isinstance(data, dict):
        return _process_request(ch, method, properties, body)

    workflow_id = data.get("workflow_id")
    if not isinstance(workflow_id, str) or not re.fullmatch(r"[0-9a-fA-F]{32}", workflow_id):
        workflow_id = uuid.uuid4().hex
    data["workflow_id"] = workflow_id.lower()
    operation = data.get("operation", "identify")
    if operation not in {"identify", "place_order"}:
        operation = "invalid"
    branch_id = data.get("branch_id")
    attributes = {
        "coffee_face.operation": operation,
        "coffee_face.workflow_id": workflow_id.lower(),
        "messaging.destination.name": REQUEST_QUEUE,
    }
    if isinstance(branch_id, str):
        attributes["coffee_face.branch_id"] = branch_id

    published_at = data.get("published_at")
    root_start_time = None
    if (
        isinstance(published_at, (int, float))
        and not isinstance(published_at, bool)
        and math.isfinite(published_at)
        and 0 < published_at <= time.time()
    ):
        root_start_time = int(published_at * 1_000_000_000)

    with start_workflow_span(
        workflow_id.lower(), f"server.{operation}", attributes,
        start_time=root_start_time,
    ) as span:
        if root_start_time is not None:
            span.add_event("client.request_published", timestamp=root_start_time)
        span.add_event("rabbitmq.delivery_received")
        _process_request(
            ch,
            method,
            properties,
            json.dumps(data, ensure_ascii=False).encode("utf-8"),
        )


def start_server():
    """Start the single RabbitMQ consumer for all branch requests."""
    start_http_server(8002, addr="0.0.0.0")
    connection = pika.BlockingConnection(connection_parameters())
    channel = connection.channel()
    try:
        channel.queue_declare(queue=REQUEST_QUEUE, durable=True)
        channel.basic_qos(prefetch_count=1)
        channel.basic_consume(
            queue=REQUEST_QUEUE,
            on_message_callback=process_request,
            exclusive=True,
        )

        print("==========================================")
        print("🚀 SERVER DỊCH VỤ NHẬN DIỆN ĐÃ KHỞI ĐỘNG!")
        print(f"Đang chờ request trên queue {REQUEST_QUEUE}...")
        print("Chỉ chạy một tiến trình server để giữ phiên nhận diện.")
        print("==========================================")
        channel.start_consuming()
    finally:
        if connection.is_open:
            connection.close()


if __name__ == "__main__":
    start_server()

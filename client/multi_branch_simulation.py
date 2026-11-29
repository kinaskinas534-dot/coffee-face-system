"""Simulate staged recognition and optional orders from one saved image."""

import argparse
import base64
import json
import re
import sys
import time
import uuid
from pathlib import Path

import cv2
import pika

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from rabbitmq_config import connection_parameters


REQUEST_QUEUE = "face_requests"
RESPONSE_QUEUE_PREFIX = "face_responses."
BRANCH_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def resolve_image(path):
    if path.is_dir():
        images = sorted(
            candidate
            for candidate in path.rglob("*")
            if candidate.is_file() and candidate.suffix.lower() in IMAGE_EXTENSIONS
        )
        if not images:
            raise FileNotFoundError(f"Không tìm thấy ảnh trong {path}")
        return images[0]
    if not path.is_file() or path.suffix.lower() not in IMAGE_EXTENSIONS:
        raise FileNotFoundError(f"Đường dẫn không phải ảnh hỗ trợ: {path}")
    return path


def main():
    parser = argparse.ArgumentParser(
        description="Kiểm thử nhận diện lần lượt ở nhiều branch_id bằng ảnh tĩnh"
    )
    parser.add_argument(
        "--image",
        required=True,
        type=Path,
        help="Đường dẫn ảnh hoặc thư mục ảnh, ví dụ dataset\\Huy",
    )
    parser.add_argument(
        "--branches",
        nargs="+",
        default=["Chi_Nhanh_Quan_1", "Chi_Nhanh_Quan_2"],
        help="Mã các chi nhánh cần mô phỏng",
    )
    parser.add_argument("--timeout", type=float, default=30, help="Thời gian chờ phản hồi (giây)")
    parser.add_argument("--order-item", default="", help="Tùy chọn món đặt sau khi nhận diện")
    parser.add_argument("--order-note", default="", help="Ghi chú món")
    parser.add_argument(
        "--confirmed-customer-name",
        default="",
        help="Tên khách mới nếu lượt nhận diện chưa xác định được hồ sơ",
    )
    args = parser.parse_args()

    if len(set(args.branches)) != len(args.branches):
        parser.error("Danh sách branch_id không được lặp")
    for branch_id in args.branches:
        if not BRANCH_ID_PATTERN.fullmatch(branch_id):
            parser.error(f"branch_id không hợp lệ: {branch_id}")

    image_path = resolve_image(args.image.resolve())
    frame = cv2.imread(str(image_path))
    if frame is None:
        raise RuntimeError(f"Không đọc được ảnh: {image_path}")
    success, buffer = cv2.imencode(".jpg", frame)
    if not success:
        raise RuntimeError("Không mã hóa được ảnh thành JPEG")
    image_base64 = base64.b64encode(buffer).decode("ascii")

    connection = pika.BlockingConnection(connection_parameters())
    try:
        channel = connection.channel()
        channel.queue_declare(queue=REQUEST_QUEUE, durable=True)
        responses = {}
        workflow_ids = {}

        def make_callback(expected_branch):
            def callback(ch, method, properties, body):
                response = json.loads(body.decode("utf-8"))
                responses[expected_branch] = response
                status = response.get("status")
                print(f"\n[{expected_branch}] {status}")
                if status in {"KNOWN_CUSTOMER", "MANUAL_CONFIRMED", "NEW_CUSTOMER"}:
                    latest = response.get("latest_order", {})
                    print(
                        f"  Khách: {response.get('customer_name')} "
                        f"(ID {response.get('customer_id')}, "
                        f"điểm {response.get('similarity_score', 0):.2f})"
                    )
                    print(f"  Món ghi nhận: {response.get('saved_order') or latest.get('item_name', 'Chưa có đơn')}")
                    favorites = response.get("favorite_drinks", [])
                    if favorites:
                        print(f"  Món yêu thích: {favorites[0]['item_name']}")
                elif status == "POSSIBLE_MATCH":
                    print(
                        f"  Ứng viên: {response.get('candidate_customer_name')} "
                        f"(điểm {response.get('similarity_score', 0):.2f}); "
                        "chưa tạo khách mới"
                    )
                else:
                    print(f"  {response.get('message', response.get('customer_name', ''))}")
                    if response.get("saved_order"):
                        print(f"  Đã lưu khách vãng lai: {response['saved_order']}")

            return callback

        for branch_id in args.branches:
            response_queue = f"{RESPONSE_QUEUE_PREFIX}{branch_id}"
            channel.queue_declare(queue=response_queue, durable=True)
            channel.basic_consume(
                queue=response_queue,
                on_message_callback=make_callback(branch_id),
                auto_ack=True,
            )

        def send(branch_id, operation, **fields):
            workflow_id = fields.pop("workflow_id", None)
            if operation == "identify":
                workflow_id = uuid.uuid4().hex
                workflow_ids[branch_id] = workflow_id
            workflow_id = workflow_id or workflow_ids.get(branch_id) or uuid.uuid4().hex
            payload = {
                "branch_id": branch_id,
                "operation": operation,
                "workflow_id": workflow_id,
                **fields,
            }
            if operation == "identify":
                payload["image_base64"] = image_base64
            payload["published_at"] = time.time()
            channel.basic_publish(
                exchange="",
                routing_key=REQUEST_QUEUE,
                body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                properties=pika.BasicProperties(content_type="application/json", delivery_mode=2),
            )
            print(f"Đã gửi {operation} từ {branch_id} với ảnh {image_path.name}")

        def wait_for(branch_id):
            responses.pop(branch_id, None)
            deadline = time.monotonic() + args.timeout
            while branch_id not in responses and time.monotonic() < deadline:
                connection.process_data_events(
                    time_limit=min(1.0, max(0.0, deadline - time.monotonic()))
                )
            if branch_id not in responses:
                raise TimeoutError(
                    f"Chưa nhận phản hồi từ {branch_id}; kiểm tra server/RabbitMQ đang chạy"
                )
            return responses[branch_id]

        recognized_ids = set()
        for branch_id in args.branches:
            send(branch_id, "identify")
            identified = wait_for(branch_id)
            if identified.get("status") == "KNOWN_CUSTOMER":
                recognized_ids.add(identified.get("customer_id"))

            if not args.order_item:
                continue
            order_fields = {
                "recognition_token": identified.get("recognition_token"),
                "workflow_id": identified.get("workflow_id"),
                "order_items": [
                    {"item_name": args.order_item, "price": 0, "quantity": 1}
                ],
                "order_note": args.order_note,
            }
            if identified.get("status") == "KNOWN_CUSTOMER":
                order_fields["confirmed_customer_id"] = identified["customer_id"]
            elif args.confirmed_customer_name and identified.get("status") in {
                "UNKNOWN_CUSTOMER", "POSSIBLE_MATCH"
            }:
                order_fields["new_customer_name"] = args.confirmed_customer_name
            else:
                print(
                    f"[{branch_id}] Chưa lưu đơn: cần khách quen được nhận diện chắc "
                    "hoặc nhập --confirmed-customer-name cho khách mới."
                )
                continue

            if not order_fields["recognition_token"]:
                print(f"[{branch_id}] Không có phiên nhận diện để lưu đơn.")
                continue
            send(branch_id, "place_order", **order_fields)
            wait_for(branch_id)

        if len(recognized_ids) > 1:
            print("\nCẢNH BÁO: cùng ảnh trả về các customer_id khác nhau.")
        elif recognized_ids:
            print("\nOK: các lượt nhận diện khách quen trả về cùng customer_id.")
    finally:
        if connection.is_open:
            connection.close()


if __name__ == "__main__":
    main()

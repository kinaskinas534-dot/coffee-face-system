"""Camera client for a coffee-shop branch."""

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
from rabbitmq_config import connection_parameters, default_branch_id


REQUEST_QUEUE = "face_requests"
BRANCH_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def response_queue_name(branch_id):
    if not BRANCH_ID_PATTERN.fullmatch(branch_id):
        raise ValueError("Mã chi nhánh chỉ được có chữ, số, '_' hoặc '-', tối đa 80 ký tự")
    return f"face_responses.{branch_id}"


def listen_for_responses(branch_id, on_response=None):
    """Listen only to this branch's response queue."""
    queue_name = response_queue_name(branch_id)
    try:
        connection = pika.BlockingConnection(connection_parameters())
        channel = connection.channel()
        channel.queue_declare(queue=queue_name, durable=True)

        def callback(ch, method, properties, body):
            response = json.loads(body.decode("utf-8"))
            if on_response is not None:
                on_response(response)
                return
            print("\n==========================================")
            print(f"📢 KẾT QUẢ CHI NHÁNH {branch_id}")
            status = response.get("status")
            if status in {"KNOWN_CUSTOMER", "MANUAL_CONFIRMED", "NEW_CUSTOMER"}:
                latest = response.get("latest_order", {})
                if status == "NEW_CUSTOMER":
                    print(f"✨ KHÁCH MỚI ĐÃ TẠO HỒ SƠ: {response['customer_name']}")
                elif status == "MANUAL_CONFIRMED":
                    print(f"✅ NHÂN VIÊN XÁC NHẬN KHÁCH: {response['customer_name']}")
                else:
                    print(f"✅ KHÁCH HÀNG THÂN THIẾT: {response['customer_name']}")
                print(f"🆔 CUSTOMER ID: {response.get('customer_id')}")
                print(f"📊 ĐỘ TƯƠNG THÍCH: {(response.get('similarity_score') or 0):.2f}")
                print(f"🧋 MÓN VỪA GỌI: {response.get('saved_order') or 'Chỉ nhận diện, chưa nhập món'}")
                if latest.get("branch_id"):
                    print(f"☕ ĐƠN GẦN NHẤT: {latest.get('item_name')} — {latest['branch_id']}")
                favorites = response.get("favorite_drinks", [])
                if favorites:
                    print(f"⭐ MÓN YÊU THÍCH: {favorites[0]['item_name']}")
                else:
                    print("⭐ Chưa có lịch sử món để tính món yêu thích.")
                scans = response.get("scan_history", [])
                if scans:
                    print("📷 Các lượt nhận diện gần đây: " + ", ".join(
                        f"{scan['branch_id']} ({scan['created_at']})" for scan in scans
                    ))
            elif status == "NO_FACE_DETECTED":
                print(f"⚠️ {response.get('message')}")
                if response.get("saved_order"):
                    print(f"🧋 Đã lưu đơn khách vãng lai: {response['saved_order']}")
            elif status == "POSSIBLE_MATCH":
                print(
                    f"⚠️ ẢNH CHƯA ĐỦ RÕ ĐỂ XÁC NHẬN. Hồ sơ gần nhất: "
                    f"{response.get('candidate_customer_name')} "
                    f"(ID {response.get('candidate_customer_id')}, "
                    f"điểm {response.get('similarity_score', 0):.2f})."
                )
                print(response.get("message"))
                if response.get("saved_order"):
                    print(f"🧋 Đã lưu món dạng khách vãng lai: {response['saved_order']}")
            else:
                print(f"❌ LỖI: {response.get('message', 'Server không xử lý được yêu cầu')}")
            print("==========================================\n")

        channel.basic_consume(
            queue=queue_name, on_message_callback=callback, auto_ack=True
        )
        channel.start_consuming()
    except pika.exceptions.AMQPConnectionError as exc:
        print(f"Không kết nối được RabbitMQ để nhận phản hồi: {exc}")


def send_image_request(
    frames, branch_id, order_item="", order_note="", confirmed_customer_name="",
    force_new_customer=False, operation="identify", confirmed_customer_id=None,
    new_customer_name="", workflow_id=None,
):
    """Encode a short burst and publish it to the central recognition worker."""
    if not isinstance(frames, (list, tuple)):
        frames = [frames]
    encoded_frames = []
    for frame in frames[:8]:
        height, width = frame.shape[:2]
        scale = min(1.0, 1280.0 / max(height, width))
        if scale < 1.0:
            frame = cv2.resize(
                frame, (int(width * scale), int(height * scale)),
                interpolation=cv2.INTER_AREA,
            )
        success, buffer = cv2.imencode(
            ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88]
        )
        if not success:
            continue
        encoded_frames.append(base64.b64encode(buffer).decode("ascii"))
    if not encoded_frames:
        raise RuntimeError("Không mã hóa được ảnh camera thành JPEG")
    workflow_id = workflow_id or uuid.uuid4().hex
    payload = {
        "branch_id": branch_id,
        "workflow_id": workflow_id,
        "images_base64": encoded_frames,
        "order_note": order_note,
        "confirmed_customer_name": confirmed_customer_name,
        "force_new_customer": force_new_customer,
        "operation": operation,
        "confirmed_customer_id": confirmed_customer_id,
        "new_customer_name": new_customer_name,
    }
    if isinstance(order_item, (list, tuple)):
        payload["order_items"] = list(order_item)
    else:
        payload["order_item"] = order_item

    connection = pika.BlockingConnection(connection_parameters())
    try:
        channel = connection.channel()
        channel.queue_declare(queue=REQUEST_QUEUE, durable=True)
        channel.queue_declare(queue=response_queue_name(branch_id), durable=True)
        payload["published_at"] = time.time()
        channel.basic_publish(
            exchange="",
            routing_key=REQUEST_QUEUE,
            body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            properties=pika.BasicProperties(content_type="application/json", delivery_mode=2),
        )
    finally:
        connection.close()
    print(f"-> Đã gửi ảnh từ {branch_id} lên server.")


def send_order_request(
    branch_id, recognition_token, order_items, order_note="",
    confirmed_customer_id=None, new_customer_name="", workflow_id=None,
):
    """Publish an order using the result of the branch's last face scan."""
    payload = {
        "branch_id": branch_id,
        "workflow_id": workflow_id or uuid.uuid4().hex,
        "operation": "place_order",
        "recognition_token": recognition_token,
        "order_items": list(order_items),
        "order_note": order_note,
        "confirmed_customer_id": confirmed_customer_id,
        "new_customer_name": new_customer_name,
    }

    connection = pika.BlockingConnection(connection_parameters())
    try:
        channel = connection.channel()
        channel.queue_declare(queue=REQUEST_QUEUE, durable=True)
        channel.queue_declare(queue=response_queue_name(branch_id), durable=True)
        payload["published_at"] = time.time()
        channel.basic_publish(
            exchange="",
            routing_key=REQUEST_QUEUE,
            body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            properties=pika.BasicProperties(content_type="application/json", delivery_mode=2),
        )
    finally:
        connection.close()
    print(f"-> Đã gửi đơn từ {branch_id} sau khi xác nhận nhận diện.")


def main():
    parser = argparse.ArgumentParser(description="Client camera cho chi nhánh quán cà phê")
    parser.add_argument(
        "--branch-id",
        default=default_branch_id(),
        help="Mã chi nhánh (mặc định: BRANCH_ID hoặc Chi_Nhanh_Quan_1)",
    )
    parser.add_argument("--camera-index", type=int, default=0, help="Chỉ số webcam")
    args = parser.parse_args()
    response_queue_name(args.branch_id)

    from branch_ui import BranchOrderUI

    BranchOrderUI(args.branch_id, args.camera_index).run()


if __name__ == "__main__":
    main()

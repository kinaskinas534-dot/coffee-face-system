"""Enroll face profiles from image files in a dataset directory."""

import argparse
from pathlib import Path

import cv2

import database as db
from ai_model import FaceRecognitionService


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATASET = PROJECT_ROOT / "dataset"
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def enroll_directory(dataset_dir, ai_service):
    image_paths = sorted(
        path
        for path in dataset_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
    )
    if not image_paths:
        print(f"Không tìm thấy ảnh trong thư mục: {dataset_dir}")
        return 0, 0

    groups = {}
    for image_path in image_paths:
        relative_path = image_path.relative_to(dataset_dir)
        # The first directory is the person's label, even when images are
        # nested below helper folders such as person_name/images/.
        customer_name = relative_path.parts[0] if len(relative_path.parts) > 1 else image_path.stem
        groups.setdefault(customer_name, []).append(image_path)

    enrolled = 0
    skipped = 0
    for customer_name, customer_images in sorted(groups.items()):
        exemplars = []
        legacy_names = []
        for image_path in customer_images:
            image = cv2.imread(str(image_path))
            if image is None:
                print(f"[BỎ QUA] Không đọc được ảnh: {image_path}")
                skipped += 1
                continue
            try:
                embedding = ai_service.get_face_embedding(image)
                if embedding is None:
                    print(f"[BỎ QUA] Không phát hiện khuôn mặt: {image_path}")
                    skipped += 1
                    continue
                source_key = image_path.relative_to(dataset_dir).as_posix()
                exemplars.append((source_key, embedding))
                legacy_names.append(image_path.stem)
            except Exception as exc:
                print(f"[LỖI] {image_path}: {exc}")
                skipped += 1

        if exemplars:
            try:
                customer_id = db.enroll_customer_group(
                    customer_name, exemplars, legacy_names=legacy_names
                )
                print(
                    f"[OK] {customer_name}: {len(exemplars)} ảnh mẫu "
                    f"-> 1 hồ sơ khách hàng (id={customer_id})"
                )
                enrolled += 1
            except Exception as exc:
                print(f"[LỖI] Không lưu được hồ sơ {customer_name}: {exc}")
                skipped += len(exemplars)
    return enrolled, skipped


def main():
    parser = argparse.ArgumentParser(
        description="Nạp hồ sơ khuôn mặt từ các ảnh trong dataset/"
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=DEFAULT_DATASET,
        help=f"Thư mục ảnh (mặc định: {DEFAULT_DATASET})",
    )
    args = parser.parse_args()
    dataset_dir = args.dataset.resolve()
    if not dataset_dir.is_dir():
        parser.error(f"Không tìm thấy thư mục dataset: {dataset_dir}")

    db.init_db()
    ai_service = FaceRecognitionService()
    enrolled, skipped = enroll_directory(dataset_dir, ai_service)
    print(f"Hoàn tất: nạp/cập nhật {enrolled}, bỏ qua {skipped} ảnh.")


if __name__ == "__main__":
    main()

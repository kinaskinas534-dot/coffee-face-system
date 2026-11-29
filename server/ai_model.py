"""InsightFace embedding extraction with basic face quality ranking."""

from pathlib import Path

import cv2
import numpy as np
from insightface.app import FaceAnalysis


MODEL_NAME = "buffalo_l"


class FaceRecognitionService:
    def __init__(self):
        # The recognition worker runs centrally, so use the more accurate
        # server model pack rather than the lightweight mobile pack.
        self.model_name = MODEL_NAME
        self.app = FaceAnalysis(name=MODEL_NAME, providers=["CPUExecutionProvider"])
        self.app.prepare(ctx_id=0, det_size=(640, 640))

    @staticmethod
    def _load_image(image_path_or_frame):
        if isinstance(image_path_or_frame, (str, Path)):
            image = cv2.imread(str(image_path_or_frame))
        else:
            image = image_path_or_frame
        if image is None or not isinstance(image, np.ndarray) or image.size == 0:
            raise ValueError("Ảnh đầu vào không hợp lệ hoặc không đọc được")
        return image

    def get_face_candidates(self, image_path_or_frame):
        """Return each detected face with its embedding and a simple quality score."""
        image = self._load_image(image_path_or_frame)
        image_area = float(image.shape[0] * image.shape[1])
        candidates = []
        for face in self.app.get(image):
            x1, y1, x2, y2 = [int(value) for value in face.bbox]
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(image.shape[1], x2), min(image.shape[0], y2)
            if x2 <= x1 or y2 <= y1:
                continue

            face_crop = image[y1:y2, x1:x2]
            gray = cv2.cvtColor(face_crop, cv2.COLOR_BGR2GRAY)
            sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            area_fraction = ((x2 - x1) * (y2 - y1)) / image_area
            sharpness_factor = sharpness / (sharpness + 100.0)
            quality = float(face.det_score) * np.sqrt(area_fraction) * sharpness_factor
            candidates.append(
                {
                    "embedding": np.asarray(face.embedding, dtype=np.float32),
                    "quality": quality,
                    "det_score": float(face.det_score),
                    "bbox_area": int((x2 - x1) * (y2 - y1)),
                }
            )
        return candidates

    def get_face_embedding(self, image_path_or_frame):
        """Return the best quality face embedding, for dataset enrollment."""
        candidates = self.get_face_candidates(image_path_or_frame)
        if not candidates:
            return None
        return max(candidates, key=lambda item: item["quality"])["embedding"]


if __name__ == "__main__":
    FaceRecognitionService()
    print("Mô hình InsightFace buffalo_l đã sẵn sàng.")

import sys
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))

from client import branch_ui


class BranchOrderValidationTests(unittest.TestCase):
    def test_save_handlers_warn_before_other_guards_when_cart_is_empty(self):
        for handler_name in (
            "_confirm_known_and_order",
            "_create_named_customer_and_order",
            "_send_order",
        ):
            with self.subTest(handler=handler_name):
                ui = object.__new__(branch_ui.BranchOrderUI)
                ui.cart_items = []
                ui.root = object.__new__(tk.Tk)
                ui._set_result = Mock()

                with patch.object(branch_ui.messagebox, "showwarning") as showwarning:
                    getattr(ui, handler_name)()

                showwarning.assert_called_once_with(
                    "Chưa có đồ uống",
                    "Chưa chọn đồ uống. Vui lòng thêm ít nhất một đồ uống trước khi lưu đơn.",
                    parent=ui.root,
                )
                ui._set_result.assert_called_once()

    def test_save_handler_explains_when_recognition_token_is_missing(self):
        ui = object.__new__(branch_ui.BranchOrderUI)
        ui.cart_items = [{"item_name": "Latte", "price": 30000, "quantity": 1}]
        ui.waiting_for_response = False
        ui.recognition_token = None
        ui.identified_customer_id = 42
        ui.root = object.__new__(tk.Tk)
        ui._set_result = Mock()

        with patch.object(branch_ui.messagebox, "showwarning") as showwarning:
            ui._confirm_known_and_order()

        showwarning.assert_called_once_with(
            "Chưa có kết quả nhận diện",
            (
                "Không có phiên nhận diện hợp lệ để lưu. Hãy nhận diện lại; "
                "nếu lỗi vẫn tiếp diễn, khởi động lại server trung tâm và chỉ chạy một server."
            ),
            parent=ui.root,
        )
        ui._set_result.assert_called_once()


if __name__ == "__main__":
    unittest.main()

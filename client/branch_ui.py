"""Tkinter branch interface for camera recognition and drink orders."""

import sys
import threading
import time
import uuid
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2
from PIL import Image, ImageTk

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from branch_client import (
    listen_for_responses,
    response_queue_name,
    send_image_request,
    send_order_request,
)
from rabbitmq_config import default_branch_id


MENU = {
    "Cà phê đen": 25000,
    "Cà phê sữa": 28000,
    "Cà phê đen đá": 25000,
    "Cà phê sữa đá": 28000,
    "Trà đào": 30000,
    "Trà sữa": 35000,
    "Bạc xỉu": 32000,
    "Cà phê muối": 35000,
    "Cà phê trứng": 40000,
    "Sinh tố bơ": 45000,
    "Sinh tố dâu": 45000,
    "Matcha latte": 40000,
}
MENU_CHOICES = [f"{name} — {price:,} ₫" for name, price in MENU.items()]
MENU_BY_LABEL = {
    f"{name} — {price:,} ₫": (name, price) for name, price in MENU.items()
}
COLORS = {
    "background": "#f4f1eb",
    "card": "#fffdfa",
    "ink": "#20332c",
    "muted": "#78857f",
    "green": "#174c3e",
    "green_hover": "#103c31",
    "blue": "#355f91",
    "orange": "#bd6d38",
    "line": "#e6dfd4",
    "camera": "#142722",
}


def branch_display_name(branch_id):
    parts = branch_id.replace("_", " ").split()
    if len(parts) >= 3 and [part.lower() for part in parts[:2]] == ["chi", "nhanh"]:
        return f"CHI NHÁNH {' '.join(parts[2:]).upper()}"
    return f"CHI NHÁNH {branch_id.replace('_', ' ').upper()}"


class BranchOrderUI:
    def __init__(self, branch_id, camera_index=0):
        self.branch_id = branch_id
        self.camera = cv2.VideoCapture(camera_index)
        if not self.camera.isOpened():
            raise RuntimeError(
                f"Không mở được camera index {camera_index}; kiểm tra webcam hoặc đổi --camera-index"
            )

        self.root = tk.Tk()
        self.root.title(f"Coffee Face — {branch_id}")
        self.root.geometry("1180x800")
        self.root.minsize(1000, 700)
        self.root.configure(bg=COLORS["background"])
        self.current_frame = None
        self.photo = None
        self.cart_items = []
        self.uploaded_images = []
        self.workflow_state = None
        self.identified_customer_id = None
        self.recognition_token = None
        self.workflow_id = None
        self.quantity_var = tk.IntVar(value=1)
        self.waiting_for_response = False

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        self.listener = threading.Thread(
            target=listen_for_responses,
            args=(self.branch_id, self._response_from_listener),
            daemon=True,
        )
        self.listener.start()
        self.root.after(20, self._update_camera)

    def _build_ui(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "TCombobox", padding=7, fieldbackground=COLORS["card"],
            background=COLORS["card"], foreground=COLORS["ink"],
        )
        style.configure(
            "TSpinbox", padding=6, fieldbackground=COLORS["card"],
            background=COLORS["card"], foreground=COLORS["ink"],
        )
        style.configure(
            "TEntry", padding=8, fieldbackground="#f8f7f3",
            foreground=COLORS["ink"], bordercolor=COLORS["line"],
        )
        style.configure(
            "Soft.TButton", padding=(10, 7), background="#eee8dc",
            foreground=COLORS["ink"], font=("Segoe UI", 9, "bold"), borderwidth=0,
        )
        style.map("Soft.TButton", background=[("active", "#e4dac9")])
        style.configure(
            "Primary.TButton", padding=(12, 11), background=COLORS["green"],
            foreground="white", font=("Segoe UI", 10, "bold"), borderwidth=0,
            focusthickness=0,
        )
        style.map(
            "Primary.TButton",
            background=[("disabled", "#aab8b1"), ("pressed", "#10392f"), ("active", "#23634f")],
            foreground=[("disabled", "#edf0ee"), ("!disabled", "white")],
        )
        style.configure(
            "Blue.TButton", padding=(12, 11), background=COLORS["blue"],
            foreground="white", font=("Segoe UI", 10, "bold"), borderwidth=0,
            focusthickness=0,
        )
        style.map(
            "Blue.TButton",
            background=[("disabled", "#aab4c1"), ("pressed", "#233f64"), ("active", "#456fa5")],
            foreground=[("disabled", "#edf0ee"), ("!disabled", "white")],
        )
        style.configure(
            "Warm.TButton", padding=(12, 9), background=COLORS["orange"],
            foreground="white", font=("Segoe UI", 10, "bold"), borderwidth=0,
            focusthickness=0,
        )
        style.map(
            "Warm.TButton",
            background=[("disabled", "#c8b4a6"), ("pressed", "#874822"), ("active", "#ce7e4b")],
            foreground=[("disabled", "#f4efeb"), ("!disabled", "white")],
        )

        header = tk.Frame(self.root, bg=COLORS["green"], height=76)
        header.pack(fill="x")
        header.pack_propagate(False)
        tk.Label(
            header,
            text=f"COFFEE FACE  |  {branch_display_name(self.branch_id)}",
            bg=COLORS["green"],
            fg="white",
            font=("Segoe UI", 18, "bold"),
        ).pack(side="left", padx=22)

        tk.Label(
            header,
            text="NHẬN DIỆN  •  ĐẶT MÓN",
            bg=COLORS["green"], fg="#c7d8d0", font=("Segoe UI", 9),
        ).pack(side="right", padx=24)

        body = tk.Frame(self.root, bg=COLORS["background"], padx=20, pady=18)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(0, weight=1)

        camera_panel = tk.Frame(body, bg=COLORS["camera"], padx=12, pady=12,
                                highlightthickness=1, highlightbackground="#263e36")
        camera_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        camera_panel.rowconfigure(1, weight=1)
        camera_panel.columnconfigure(0, weight=1)
        self.camera_title_label = tk.Label(
            camera_panel, text="CAMERA CHI NHÁNH", bg=COLORS["camera"],
            fg="#e6c397", font=("Segoe UI", 10, "bold"), anchor="w",
        )
        self.camera_title_label.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.camera_label = tk.Label(
            camera_panel,
            text="Đang mở camera…",
            bg="#1b302a",
            fg="white",
            font=("Segoe UI", 15, "bold"),
        )
        self.camera_label.grid(row=1, column=0, sticky="nsew")
        tk.Label(
            camera_panel,
            text="Chọn chụp bằng webcam hoặc tra cứu ảnh tải lên",
            bg=COLORS["camera"],
            fg="#c6d2cc",
            font=("Segoe UI", 10),
            pady=8,
        ).grid(row=2, column=0, sticky="ew", pady=(4, 8))

        camera_actions = tk.Frame(camera_panel, bg=COLORS["camera"])
        camera_actions.grid(row=3, column=0, sticky="ew")
        camera_actions.columnconfigure(0, weight=1, uniform="camera_actions")
        camera_actions.columnconfigure(1, weight=1, uniform="camera_actions")
        self.capture_button = ttk.Button(
            camera_actions,
            text="📷  Nhận diện webcam",
            command=self._identify_camera,
            style="Primary.TButton", cursor="hand2",
        )
        self.capture_button.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.upload_button = ttk.Button(
            camera_actions,
            text="🔍  Kiểm tra ảnh tải lên",
            command=self._lookup_uploaded_images,
            style="Blue.TButton", cursor="hand2",
        )
        self.upload_button.grid(row=0, column=1, sticky="ew", padx=(6, 0))

        image_row = tk.Frame(camera_panel, bg=COLORS["camera"])
        image_row.grid(row=4, column=0, sticky="ew", pady=(9, 3))
        ttk.Button(
            image_row, text="Chọn ảnh", style="Soft.TButton", command=self._choose_images
        ).pack(side="left")
        ttk.Button(
            image_row, text="Bỏ ảnh", style="Soft.TButton", command=self._clear_uploaded_images
        ).pack(side="left", padx=(7, 0))
        self.upload_label = tk.Label(
            camera_panel, text="Chưa chọn ảnh tải lên", bg=COLORS["camera"],
            fg="#c6d2cc", anchor="w", font=("Segoe UI", 9),
        )
        self.upload_label.grid(row=5, column=0, sticky="ew")

        panel = tk.Frame(body, bg=COLORS["card"], padx=20, pady=18,
                         highlightthickness=1, highlightbackground=COLORS["line"])
        panel.grid(row=0, column=1, sticky="nsew")
        panel.columnconfigure(0, weight=1)
        tk.Label(
            panel,
            text="ĐƠN HÀNG",
            bg=COLORS["card"],
            fg=COLORS["green"],
            font=("Segoe UI", 16, "bold"),
        ).grid(row=0, column=0, sticky="w")

        tk.Label(panel, text="Chọn món và số lượng", bg=COLORS["card"],
                 fg=COLORS["muted"], font=("Segoe UI", 9, "bold")).grid(
            row=1, column=0, sticky="w", pady=(16, 4)
        )
        menu_row = tk.Frame(panel, bg=COLORS["card"])
        menu_row.grid(row=2, column=0, sticky="ew")
        menu_row.columnconfigure(0, weight=1)
        self.menu_choice = tk.StringVar(value=MENU_CHOICES[0])
        self.menu_box = ttk.Combobox(
            menu_row, textvariable=self.menu_choice, values=MENU_CHOICES, font=("Segoe UI", 10)
        )
        self.menu_box.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.menu_box.state(["readonly"])
        self.quantity_box = ttk.Spinbox(
            menu_row, from_=1, to=99, textvariable=self.quantity_var, width=5
        )
        self.quantity_box.grid(row=0, column=1, padx=(0, 6))
        ttk.Button(menu_row, text="Thêm món", style="Soft.TButton",
                   command=self._add_item).grid(row=0, column=2)

        tk.Label(panel, text="Đơn hàng", bg=COLORS["card"],
                 fg=COLORS["muted"], font=("Segoe UI", 9, "bold")).grid(
            row=3, column=0, sticky="w", pady=(12, 4)
        )
        cart_frame = tk.Frame(panel, bg=COLORS["card"])
        cart_frame.grid(row=4, column=0, sticky="nsew")
        panel.rowconfigure(4, weight=1)
        self.cart = tk.Listbox(
            cart_frame,
            height=6,
            selectmode=tk.EXTENDED,
            font=("Segoe UI", 10),
            relief="flat",
            borderwidth=0,
            bg="#f6f7f3",
            fg=COLORS["ink"],
            selectbackground="#d9e9df",
            selectforeground=COLORS["ink"],
            highlightthickness=1,
            highlightbackground=COLORS["line"],
        )
        self.cart.pack(side="left", fill="both", expand=True)
        ttk.Button(cart_frame, text="Xóa món chọn", style="Soft.TButton",
                   command=self._remove_items).pack(
            side="right", padx=(8, 0), anchor="n"
        )
        self.total_label = tk.Label(
            panel, text="Tổng cộng: 0 ₫", bg=COLORS["card"], fg=COLORS["green"],
            font=("Segoe UI", 12, "bold"),
        )
        self.total_label.grid(row=5, column=0, sticky="e", pady=(8, 0))

        tk.Label(panel, text="Ghi chú (ví dụ: ít đá, ít đường)", bg=COLORS["card"],
                 fg=COLORS["muted"], font=("Segoe UI", 9, "bold")).grid(
            row=6, column=0, sticky="w", pady=(10, 4)
        )
        self.note_entry = ttk.Entry(panel, font=("Segoe UI", 10))
        self.note_entry.grid(row=7, column=0, sticky="ew")

        self.customer_name_label = tk.Label(
            panel, text="Tên khách mới:", bg=COLORS["card"], fg=COLORS["green"],
            font=("Segoe UI", 9, "bold")
        )
        self.customer_name_label.grid(row=8, column=0, sticky="w", pady=(8, 2))
        self.customer_name_entry = ttk.Entry(panel, font=("Segoe UI", 10))
        self.customer_name_entry.grid(row=9, column=0, sticky="ew")
        self.customer_name_label.grid_remove()
        self.customer_name_entry.grid_remove()

        tk.Label(panel, text="KẾT QUẢ NHẬN DIỆN", bg=COLORS["card"],
                 fg=COLORS["green"], font=("Segoe UI", 10, "bold")).grid(
            row=10, column=0, sticky="w", pady=(8, 4)
        )
        self.result = tk.Text(
            panel,
            height=5,
            wrap="word",
            state="disabled",
            bg="#f4f6f2",
            fg=COLORS["ink"],
            font=("Segoe UI", 9),
            relief="flat",
            padx=8,
            pady=8,
        )
        self.result.grid(row=11, column=0, sticky="nsew")
        panel.rowconfigure(11, weight=1)
        self.known_order_button = ttk.Button(
            panel,
            text="XÁC NHẬN KHÁCH QUEN & LƯU ĐƠN",
            command=self._confirm_known_and_order,
            style="Primary.TButton", cursor="hand2",
        )
        self.known_order_button.grid(row=12, column=0, sticky="ew", pady=(6, 0))
        self.known_order_button.grid_remove()
        self.create_customer_button = ttk.Button(
            panel,
            text="TẠO HỒ SƠ KHÁCH MỚI & LƯU ĐƠN",
            command=self._create_named_customer_and_order,
            style="Warm.TButton", cursor="hand2",
        )
        self.create_customer_button.grid(row=13, column=0, sticky="ew", pady=(6, 0))
        self.create_customer_button.grid_remove()
        self._set_result("Sẵn sàng. Kiểm tra khách trước, sau đó xác nhận để lưu đơn.")

    def _set_result(self, text):
        self.result.configure(state="normal")
        self.result.delete("1.0", "end")
        self.result.insert("1.0", text)
        self.result.configure(state="disabled")

    def _add_item(self):
        selected = MENU_BY_LABEL.get(self.menu_choice.get())
        if not selected:
            return
        item_name, price = selected
        try:
            quantity = int(self.quantity_var.get())
        except (ValueError, tk.TclError):
            messagebox.showerror("Số lượng", "Số lượng phải là số nguyên từ 1 đến 99.")
            return
        if not 1 <= quantity <= 99:
            messagebox.showerror("Số lượng", "Số lượng phải từ 1 đến 99.")
            return

        existing = next(
            (entry for entry in self.cart_items
             if entry["item_name"] == item_name and entry["price"] == price),
            None,
        )
        if existing:
            existing["quantity"] += quantity
        else:
            self.cart_items.append(
                {"item_name": item_name, "price": price, "quantity": quantity}
            )
        self._render_cart()
        self.quantity_var.set(1)

    def _render_cart(self):
        self.cart.delete(0, "end")
        for item in self.cart_items:
            line_total = item["price"] * item["quantity"]
            self.cart.insert(
                "end",
                f"{item['item_name']} x{item['quantity']} — {line_total:,} ₫",
            )
        self._update_total()

    def _update_total(self):
        total = sum(item["price"] * item["quantity"] for item in self.cart_items)
        self.total_label.configure(text=f"Tổng cộng: {total:,} ₫")

    def _remove_items(self):
        for index in reversed(self.cart.curselection()):
            del self.cart_items[index]
        self._render_cart()

    def _choose_images(self):
        paths = filedialog.askopenfilenames(
            title="Chọn ảnh khuôn mặt",
            filetypes=[("Ảnh", "*.jpg *.jpeg *.png *.bmp *.webp"), ("Tất cả", "*.*")],
        )
        if not paths:
            return
        images = []
        for path in paths:
            image = cv2.imread(path)
            if image is None:
                messagebox.showwarning("Ảnh không hợp lệ", f"Không đọc được ảnh:\n{path}")
                continue
            images.append((Path(path), image))
        self.uploaded_images = images[:8]
        if len(images) > 8:
            messagebox.showinfo("Giới hạn ảnh", "Mỗi lượt tra cứu gửi tối đa 8 ảnh tải lên.")
        self._refresh_upload_label()

    def _refresh_upload_label(self):
        self.upload_label.configure(
            text=(f"Đã chọn {len(self.uploaded_images)} ảnh tải lên"
                  if self.uploaded_images else "Chưa chọn ảnh tải lên")
        )
        if self.uploaded_images:
            self._show_uploaded_image(0)
        else:
            self.camera_title_label.configure(text="CAMERA CHI NHÁNH")
            if self.current_frame is not None:
                self._display_frame(self.current_frame)
            else:
                self.camera_label.configure(text="Không đọc được camera", image="")

    def _show_uploaded_image(self, index):
        _, image = self.uploaded_images[index]
        self.camera_title_label.configure(text="ẢNH TẢI LÊN")
        self._display_frame(image)

    def _display_frame(self, frame):
        height, width = frame.shape[:2]
        scale = min(1.0, 720 / width, 560 / height)
        if scale < 1:
            frame = cv2.resize(frame, (int(width * scale), int(height * scale)))
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        self.photo = ImageTk.PhotoImage(Image.fromarray(rgb))
        self.camera_label.configure(image=self.photo, text="")

    def _clear_uploaded_images(self):
        self.uploaded_images.clear()
        self._refresh_upload_label()

    def _update_camera(self):
        if not self.root.winfo_exists():
            return
        ok, frame = self.camera.read()
        if ok:
            frame = cv2.flip(frame, 1)
            self.current_frame = frame.copy()
            if not self.uploaded_images:
                self.camera_title_label.configure(text="CAMERA CHI NHÁNH")
                self._display_frame(frame)
        elif not self.uploaded_images:
            self.camera_label.configure(text="Không đọc được camera", image="")
        self.root.after(30, self._update_camera)

    def _identify_camera(self):
        if self.waiting_for_response:
            return
        if self.current_frame is None:
            messagebox.showerror("Camera", "Chưa có hình từ camera.")
            return

        frames = [self.current_frame.copy()]
        for _ in range(4):
            time.sleep(0.06)
            ok, frame = self.camera.read()
            if ok:
                frames.append(cv2.flip(frame, 1))
        self._send_images(frames, "webcam", operation="identify")

    def _lookup_uploaded_images(self):
        if self.waiting_for_response:
            return
        if not self.uploaded_images:
            messagebox.showerror("Chưa chọn ảnh", "Bấm ‘Chọn ảnh tải lên’ trước khi tra cứu.")
            return
        # Send only selected files; this path never reads webcam frames.
        images = [image.copy() for _, image in self.uploaded_images]
        self._send_images(images, "ảnh tải lên", operation="identify")

    def _send_images(
        self, frames, source, operation, confirmed_customer_id=None, new_customer_name=""
    ):
        self.create_customer_button.grid_remove()
        self.known_order_button.grid_remove()
        self.customer_name_label.grid_remove()
        self.customer_name_entry.grid_remove()
        order_items = [dict(item) for item in self.cart_items]
        note = self.note_entry.get().strip()
        if operation == "identify":
            self.workflow_state = "identifying"
            self.identified_customer_id = None
            self.recognition_token = None
            self.workflow_id = uuid.uuid4().hex
            order_items = []
            note = ""
        frames = [frame.copy() for frame in frames]
        self.waiting_for_response = True
        self.capture_button.configure(state="disabled", text="ĐANG XỬ LÝ…")
        self.upload_button.configure(state="disabled", text="ĐANG XỬ LÝ…")
        self._set_result(f"Đang gửi {source} để server trung tâm so sánh…")
        threading.Thread(
            target=self._publish_request,
            args=(
                frames, order_items, note, operation,
                confirmed_customer_id, new_customer_name, self.workflow_id,
            ),
            daemon=True,
        ).start()

    def _confirm_known_and_order(self):
        if not self._require_order_items():
            return
        if self.waiting_for_response:
            return
        if not self._require_recognition_token():
            return
        if not self.identified_customer_id:
            return
        self._send_order(
            confirmed_customer_id=self.identified_customer_id,
        )

    def _create_named_customer_and_order(self):
        if not self._require_order_items():
            return
        if self.waiting_for_response:
            return
        if not self._require_recognition_token():
            return
        name = self.customer_name_entry.get().strip()
        if not name:
            messagebox.showerror(
                "Thiếu tên khách",
                "Nhập tên khách trước khi tạo hồ sơ và lưu đơn.",
                parent=self.root,
            )
            return
        self._send_order(
            new_customer_name=name,
        )

    def _require_order_items(self):
        if self.cart_items:
            return True
        message = "Chưa chọn đồ uống. Vui lòng thêm ít nhất một đồ uống trước khi lưu đơn."
        self._set_result(message)
        messagebox.showwarning("Chưa có đồ uống", message, parent=self.root)
        return False

    def _require_recognition_token(self):
        if self.recognition_token:
            return True
        message = (
            "Không có phiên nhận diện hợp lệ để lưu. Hãy nhận diện lại; "
            "nếu lỗi vẫn tiếp diễn, khởi động lại server trung tâm và chỉ chạy một server."
        )
        self._set_result(message)
        messagebox.showwarning("Chưa có kết quả nhận diện", message, parent=self.root)
        return False

    def _send_order(self, confirmed_customer_id=None, new_customer_name=""):
        if not self._require_order_items():
            return
        if self.waiting_for_response:
            return
        if not self._require_recognition_token():
            return
        order_items = [dict(item) for item in self.cart_items]
        note = self.note_entry.get().strip()
        total = sum(item["price"] * item["quantity"] for item in order_items)
        self.workflow_state = "placing_order"
        self.waiting_for_response = True
        self.capture_button.configure(state="disabled", text="ĐANG LƯU ĐƠN…")
        self.upload_button.configure(state="disabled", text="ĐANG LƯU ĐƠN…")
        self.known_order_button.grid_remove()
        self.create_customer_button.grid_remove()
        self.customer_name_label.grid_remove()
        self.customer_name_entry.grid_remove()
        self._set_result(f"Đang lưu đơn ({total:,} ₫)…")
        threading.Thread(
            target=self._publish_order_request,
            args=(
                self.recognition_token, order_items, note,
                confirmed_customer_id, new_customer_name, self.workflow_id,
            ),
            daemon=True,
        ).start()

    def _publish_request(
        self, frames, order_items, note, operation,
        confirmed_customer_id=None, new_customer_name="", workflow_id=None,
    ):
        try:
            send_image_request(
                frames, self.branch_id, order_items, note,
                operation=operation,
                confirmed_customer_id=confirmed_customer_id,
                new_customer_name=new_customer_name,
                workflow_id=workflow_id,
            )
        except Exception as exc:
            try:
                self.root.after(0, lambda error=exc: self._send_failed(error))
            except RuntimeError:
                pass

    def _publish_order_request(
        self, token, order_items, note, confirmed_customer_id, new_customer_name,
        workflow_id,
    ):
        try:
            send_order_request(
                self.branch_id,
                token,
                order_items,
                order_note=note,
                confirmed_customer_id=confirmed_customer_id,
                new_customer_name=new_customer_name,
                workflow_id=workflow_id,
            )
        except Exception as exc:
            try:
                self.root.after(0, lambda error=exc: self._send_failed(error))
            except RuntimeError:
                pass

    def _clear_order_inputs(self):
        self.cart_items.clear()
        self._render_cart()
        self.note_entry.delete(0, "end")
        self._clear_uploaded_images()
        self.customer_name_entry.delete(0, "end")
        self.customer_name_label.grid_remove()
        self.customer_name_entry.grid_remove()
        self.known_order_button.grid_remove()
        self.create_customer_button.grid_remove()
        self.workflow_state = None
        self.identified_customer_id = None
        self.recognition_token = None
        self.workflow_id = None

    def _send_failed(self, error):
        self.waiting_for_response = False
        self.capture_button.configure(state="normal", text="📷  Nhận diện webcam")
        self.upload_button.configure(state="normal", text="🔍  Kiểm tra ảnh tải lên")
        if self.workflow_state == "placing_order":
            self.workflow_state = None
            self.recognition_token = None
            self._set_result(
                f"Không gửi được đơn: {error}\nHãy nhận diện lại trước khi thử lưu lại."
            )
            return
        if self.workflow_state == "known_pending":
            self.known_order_button.grid()
        elif self.workflow_state == "new_pending":
            self.customer_name_label.grid()
            self.customer_name_entry.grid()
            self.create_customer_button.grid()
        self._set_result(f"Không gửi được request: {error}")

    def _response_from_listener(self, response):
        try:
            self.root.after(0, lambda: self._show_response(response))
        except RuntimeError:
            pass

    def _show_response(self, response):
        status = response.get("status")
        stage = response.get("stage")
        self.create_customer_button.grid_remove()
        self.known_order_button.grid_remove()
        self.customer_name_label.grid_remove()
        self.customer_name_entry.grid_remove()
        lines = []
        if status in {"KNOWN_CUSTOMER", "MANUAL_CONFIRMED", "NEW_CUSTOMER"}:
            if status == "NEW_CUSTOMER":
                lines.append(f"Khách mới: {response.get('customer_name')} (ID {response.get('customer_id')})")
            else:
                lines.append(f"Khách quen: {response.get('customer_name')} (ID {response.get('customer_id')})")
            if stage == "identified":
                lines.append(
                    "Đã nhận diện. Chọn món rồi xác nhận để lưu đơn; không cần quét lại."
                )
            else:
                lines.append(f"Món vừa gọi: {response.get('saved_order') or 'Chưa gọi món'}")
                if response.get("saved_order"):
                    lines.append(f"Tổng đơn: {response.get('order_total', 0):,} ₫")
            favorites = response.get("favorite_drinks", [])
            if favorites:
                lines.append(f"Món yêu thích: {favorites[0]['item_name']}")
        elif status == "POSSIBLE_MATCH":
            lines.extend(
                [
                    f"Ứng viên gần nhất (chưa xác nhận): {response.get('candidate_customer_name')} "
                    f"(ID {response.get('candidate_customer_id')})",
                    response.get("message", "Chưa gán đơn vào hồ sơ khách."),
                ]
            )
        else:
            lines.append(response.get("message", "Không nhận diện được khuôn mặt."))
            if response.get("saved_order"):
                lines.append(
                    f"Đơn khách vãng lai đã lưu: {response['saved_order']} — "
                    f"{response.get('order_total', 0):,} ₫"
                )

        if response.get("workflow_id"):
            lines.append(f"Trace ID: {response['workflow_id']}")
        self._set_result("\n".join(lines))
        if stage == "identified" and status == "KNOWN_CUSTOMER":
            self.workflow_state = "known_pending"
            self.identified_customer_id = response.get("customer_id")
            self.recognition_token = response.get("recognition_token")
            self.workflow_id = response.get("workflow_id", self.workflow_id)
            self.known_order_button.grid()
        elif stage == "identified" and status in {"UNKNOWN_CUSTOMER", "POSSIBLE_MATCH"}:
            self.workflow_state = "new_pending"
            self.recognition_token = response.get("recognition_token")
            self.workflow_id = response.get("workflow_id", self.workflow_id)
            self.customer_name_entry.delete(0, "end")
            self.customer_name_label.grid()
            self.customer_name_entry.grid()
            self.create_customer_button.grid()
        elif stage == "identified" and status == "NO_FACE_DETECTED":
            self.workflow_state = None
            self.recognition_token = None
        elif status == "ERROR":
            if self.workflow_state == "placing_order":
                self.workflow_state = None
                self.recognition_token = None
                lines.append(
                    "Hãy nhận diện lại trước khi thử lưu lại đơn."
                )
                self._set_result("\n".join(lines))
            elif self.workflow_state == "known_pending":
                self.known_order_button.grid()
            elif self.workflow_state == "new_pending":
                self.customer_name_label.grid()
                self.customer_name_entry.grid()
                self.create_customer_button.grid()
        elif status == "IDENTITY_CHANGED":
            self.workflow_state = None
        elif status in {"KNOWN_CUSTOMER", "MANUAL_CONFIRMED", "NEW_CUSTOMER", "NO_FACE_DETECTED"}:
            self._clear_order_inputs()
        self.waiting_for_response = False
        self.capture_button.configure(state="normal", text="📷  Nhận diện webcam")
        self.upload_button.configure(state="normal", text="🔍  Kiểm tra ảnh tải lên")

    def close(self):
        if self.camera.isOpened():
            self.camera.release()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Giao diện camera và nhập đơn cho chi nhánh")
    parser.add_argument(
        "--branch-id", default=default_branch_id()
    )
    parser.add_argument("--camera-index", type=int, default=0)
    args = parser.parse_args()
    response_queue_name(args.branch_id)
    BranchOrderUI(args.branch_id, args.camera_index).run()


if __name__ == "__main__":
    main()

"""SQLite persistence for customers and branch-level order history."""

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import numpy as np


DB_NAME = Path(__file__).resolve().parent.parent / "coffee_shop.db"
EMBEDDING_MODEL = "buffalo_l"


def _connect():
    connection = sqlite3.connect(DB_NAME, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


@contextmanager
def _connection():
    connection = _connect()
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _embedding_json(embedding):
    vector = np.asarray(embedding, dtype=np.float32).reshape(-1)
    if vector.size != 512:
        raise ValueError(f"Face embedding must contain 512 values, got {vector.size}")
    if not np.isfinite(vector).all():
        raise ValueError("Face embedding contains non-finite values")
    return json.dumps(vector.tolist())


def init_db():
    """Create tables and migrate older databases to include branch tracking."""
    with _connection() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS customers (
                customer_id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL UNIQUE,
                face_embedding TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS orders (
                order_id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id INTEGER NOT NULL,
                branch_id TEXT NOT NULL,
                item_name TEXT NOT NULL,
                price INTEGER NOT NULL DEFAULT 0,
                quantity INTEGER NOT NULL DEFAULT 1,
                note TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (customer_id) REFERENCES customers (customer_id)
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS customer_face_embeddings (
                embedding_id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id INTEGER NOT NULL,
                face_embedding TEXT NOT NULL,
                source_key TEXT NOT NULL,
                model_name TEXT NOT NULL DEFAULT 'buffalo_s',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(customer_id, source_key),
                FOREIGN KEY (customer_id) REFERENCES customers (customer_id)
                    ON DELETE CASCADE
            )"""
        )
        embedding_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(customer_face_embeddings)")
        }
        if "model_name" not in embedding_columns:
            # Existing vectors were produced with the former buffalo_s pack.
            conn.execute(
                "ALTER TABLE customer_face_embeddings "
                "ADD COLUMN model_name TEXT NOT NULL DEFAULT 'buffalo_s'"
            )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS scan_events (
                scan_id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id INTEGER,
                branch_id TEXT NOT NULL,
                status TEXT NOT NULL,
                similarity_score REAL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (customer_id) REFERENCES customers (customer_id)
                    ON DELETE SET NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS walk_in_orders (
                order_id INTEGER PRIMARY KEY AUTOINCREMENT,
                branch_id TEXT NOT NULL,
                item_name TEXT NOT NULL,
                price INTEGER NOT NULL DEFAULT 0,
                quantity INTEGER NOT NULL DEFAULT 1,
                note TEXT DEFAULT '',
                similarity_score REAL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_scan_events_customer_time "
            "ON scan_events(customer_id, created_at DESC, scan_id DESC)"
        )
        conn.execute(
            "UPDATE scan_events SET status = 'KNOWN_CUSTOMER' WHERE status = 'RECOGNIZED'"
        )

        # Older local databases may lack branch_id; keep their rows and mark
        # the source as unknown while upgrading the schema.
        order_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(orders)")
        }
        if "branch_id" not in order_columns:
            conn.execute(
                "ALTER TABLE orders ADD COLUMN branch_id TEXT NOT NULL DEFAULT 'UNKNOWN'"
            )
        if "price" not in order_columns:
            conn.execute("ALTER TABLE orders ADD COLUMN price INTEGER NOT NULL DEFAULT 0")
        if "quantity" not in order_columns:
            conn.execute("ALTER TABLE orders ADD COLUMN quantity INTEGER NOT NULL DEFAULT 1")
        walk_in_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(walk_in_orders)")
        }
        if "price" not in walk_in_columns:
            conn.execute(
                "ALTER TABLE walk_in_orders ADD COLUMN price INTEGER NOT NULL DEFAULT 0"
            )
        if "quantity" not in walk_in_columns:
            conn.execute(
                "ALTER TABLE walk_in_orders ADD COLUMN quantity INTEGER NOT NULL DEFAULT 1"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_orders_customer_time "
            "ON orders(customer_id, created_at DESC, order_id DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_face_embeddings_customer "
            "ON customer_face_embeddings(customer_id)"
        )
        # Migrate the existing single-vector customer records to the exemplar
        # table. INSERT OR IGNORE makes this safe on every startup.
        for row in conn.execute(
            "SELECT customer_id, face_embedding FROM customers"
        ).fetchall():
            has_embeddings = conn.execute(
                "SELECT 1 FROM customer_face_embeddings WHERE customer_id = ? LIMIT 1",
                (row["customer_id"],),
            ).fetchone()
            if has_embeddings is None:
                conn.execute(
                    """INSERT INTO customer_face_embeddings
                       (customer_id, face_embedding, source_key, model_name)
                       VALUES (?, ?, ?, 'buffalo_s')""",
                    (row["customer_id"], row["face_embedding"], f"legacy:{row['customer_id']}"),
                )
    print(f"Database đã sẵn sàng: {DB_NAME}")


def add_new_customer(name, embedding):
    """Insert a customer and return its database id."""
    with _connection() as conn:
        cursor = conn.execute(
            "INSERT INTO customers (full_name, face_embedding) VALUES (?, ?)",
            (name, _embedding_json(embedding)),
        )
        customer_id = cursor.lastrowid
        conn.execute(
            """INSERT INTO customer_face_embeddings
               (customer_id, face_embedding, source_key, model_name) VALUES (?, ?, ?, ?)""",
            (customer_id, _embedding_json(embedding), f"live:{customer_id}", EMBEDDING_MODEL),
        )
        return customer_id


def add_customer_embedding(customer_id, embedding, source_key):
    """Add a staff-confirmed face view to an existing customer's profile."""
    embedding_json = _embedding_json(embedding)
    with _connection() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO customer_face_embeddings
               (customer_id, face_embedding, source_key, model_name) VALUES (?, ?, ?, ?)""",
            (customer_id, embedding_json, source_key, EMBEDDING_MODEL),
        )


def enroll_customer(name, embedding):
    """Insert or refresh one named profile with an additional exemplar."""
    return enroll_customer_group(name, [(f"manual:{name}", embedding)])


def enroll_customer_group(name, exemplars, legacy_names=()):
    """Store a person's images under one customer and merge old per-file rows.

    `exemplars` contains (stable_source_key, 512-value embedding) pairs. The
    source keys make re-enrollment idempotent while preserving different views.
    `legacy_names` identifies old customer rows created from each image filename.
    """
    exemplars = [(str(source), _embedding_json(embedding)) for source, embedding in exemplars]
    if not exemplars:
        raise ValueError("At least one face embedding is required")

    with _connection() as conn:
        row = conn.execute(
            "SELECT customer_id FROM customers WHERE full_name = ? ORDER BY customer_id LIMIT 1",
            (name,),
        ).fetchone()
        if row:
            customer_id = row["customer_id"]
        else:
            conn.execute(
                "INSERT INTO customers (full_name, face_embedding) VALUES (?, ?)",
                (name, exemplars[0][1]),
            )
            row = conn.execute(
                "SELECT customer_id FROM customers WHERE full_name = ? ORDER BY customer_id DESC LIMIT 1",
                (name,),
            ).fetchone()
            customer_id = row["customer_id"]

        legacy_names = set(legacy_names)
        for legacy_name in legacy_names:
            old_rows = conn.execute(
                "SELECT customer_id FROM customers WHERE full_name = ?",
                (legacy_name,),
            ).fetchall()
            for old_row in old_rows:
                old_id = old_row["customer_id"]
                if old_id == customer_id:
                    continue
                # Preserve non-legacy vectors. Legacy primary vectors will be
                # recomputed from their corresponding dataset files below.
                vectors = conn.execute(
                    """SELECT face_embedding, source_key, model_name FROM customer_face_embeddings
                       WHERE customer_id = ?""",
                    (old_id,),
                ).fetchall()
                for vector in vectors:
                    if vector["source_key"] == f"legacy:{old_id}":
                        continue
                    conn.execute(
                        """INSERT OR IGNORE INTO customer_face_embeddings
                           (customer_id, face_embedding, source_key, model_name)
                           VALUES (?, ?, ?, ?)""",
                        (
                            customer_id,
                            vector["face_embedding"],
                            f"merged:{old_id}:{vector['source_key']}",
                            vector["model_name"],
                        ),
                    )
                conn.execute(
                    "UPDATE orders SET customer_id = ? WHERE customer_id = ?",
                    (customer_id, old_id),
                )
                conn.execute("DELETE FROM customers WHERE customer_id = ?", (old_id,))

        for source_key, embedding_json in exemplars:
            conn.execute(
                """INSERT INTO customer_face_embeddings
                   (customer_id, face_embedding, source_key, model_name) VALUES (?, ?, ?, ?)
                   ON CONFLICT(customer_id, source_key)
                   DO UPDATE SET face_embedding = excluded.face_embedding,
                                 model_name = excluded.model_name""",
                (customer_id, embedding_json, source_key, EMBEDDING_MODEL),
            )
        conn.execute(
            "UPDATE customers SET face_embedding = ? WHERE customer_id = ?",
            (exemplars[0][1], customer_id),
        )
        return customer_id


def find_best_customer_candidate(target_embedding):
    """Return the nearest profile and its score, even below recognition threshold."""
    return find_best_customer_candidate_multi([target_embedding])


def find_best_customer_candidate_multi(target_embeddings):
    """Return the nearest profile after scoring a short frame burst."""
    candidates = find_customer_candidates_multi(target_embeddings)
    return candidates[0] if candidates else (None, None, -1.0)


def find_customer_candidates_multi(target_embeddings):
    """Return all customer candidates, best first, for match and ambiguity checks."""
    targets = []
    for embedding in target_embeddings:
        target = np.asarray(embedding, dtype=np.float32).reshape(-1)
        if target.size != 512 or not np.isfinite(target).all():
            raise ValueError("Target embeddings must contain finite 512-value vectors")
        target_norm = np.linalg.norm(target)
        if target_norm > 0:
            targets.append((target, target_norm))
    if not targets:
        return []

    with _connection() as conn:
        rows = conn.execute(
            """SELECT c.customer_id, c.full_name, e.face_embedding
               FROM customers AS c
               JOIN customer_face_embeddings AS e ON e.customer_id = c.customer_id
               WHERE e.model_name = ?""",
            (EMBEDDING_MODEL,),
        ).fetchall()

    scores_per_customer = {}
    for row in rows:
        stored = np.asarray(json.loads(row["face_embedding"]), dtype=np.float32)
        if stored.shape != (512,):
            continue
        stored_norm = np.linalg.norm(stored)
        if stored_norm == 0:
            continue
        profile = scores_per_customer.setdefault(
            row["customer_id"],
            {"name": row["full_name"], "scores": [-1.0] * len(targets)},
        )
        for index, (target, target_norm) in enumerate(targets):
            similarity = float(np.dot(target, stored) / (target_norm * stored_norm))
            profile["scores"][index] = max(profile["scores"][index], similarity)

    per_customer = []
    for customer_id, profile in scores_per_customer.items():
        valid_scores = [score for score in profile["scores"] if score >= 0]
        best_scores = sorted(valid_scores, reverse=True)[: min(2, len(valid_scores))]
        if best_scores:
            per_customer.append(
                (customer_id, profile["name"], float(np.mean(best_scores)))
            )
    return sorted(per_customer, key=lambda match: match[2], reverse=True)


def find_matching_customer(target_embedding, threshold=0.50):
    """Return a match only when the best score reaches the given threshold."""
    best = find_best_customer_candidate(target_embedding)
    if best[0] is not None and best[2] >= threshold:
        return best
    return None, None, best[2]


def merge_customer_records(source_customer_id, target_customer_id):
    """Merge a confirmed duplicate into a canonical customer, preserving data."""
    if source_customer_id == target_customer_id:
        return
    with _connection() as conn:
        source = conn.execute(
            "SELECT customer_id FROM customers WHERE customer_id = ?",
            (source_customer_id,),
        ).fetchone()
        target = conn.execute(
            "SELECT customer_id FROM customers WHERE customer_id = ?",
            (target_customer_id,),
        ).fetchone()
        if source is None or target is None:
            raise ValueError("Both source and target customer records must exist")

        embeddings = conn.execute(
            """SELECT face_embedding, source_key, model_name FROM customer_face_embeddings
               WHERE customer_id = ?""",
            (source_customer_id,),
        ).fetchall()
        for embedding in embeddings:
            conn.execute(
                """INSERT OR IGNORE INTO customer_face_embeddings
                   (customer_id, face_embedding, source_key, model_name) VALUES (?, ?, ?, ?)""",
                (
                    target_customer_id,
                    embedding["face_embedding"],
                    f"merged:{source_customer_id}:{embedding['source_key']}",
                    embedding["model_name"],
                ),
            )
        conn.execute(
            "UPDATE orders SET customer_id = ? WHERE customer_id = ?",
            (target_customer_id, source_customer_id),
        )
        conn.execute("DELETE FROM customers WHERE customer_id = ?", (source_customer_id,))


def merge_generated_customer_duplicates(threshold=0.50):
    """Fold old auto-created guest rows into named profiles when clearly matched."""
    with _connection() as conn:
        customer_rows = conn.execute(
            "SELECT customer_id, full_name FROM customers ORDER BY customer_id"
        ).fetchall()
        profiles = {}
        for customer in customer_rows:
            rows = conn.execute(
                """SELECT face_embedding FROM customer_face_embeddings
                   WHERE customer_id = ? AND model_name = ?""",
                (customer["customer_id"], EMBEDDING_MODEL),
            ).fetchall()
            profiles[customer["customer_id"]] = {
                "name": customer["full_name"],
                "vectors": [
                    np.asarray(json.loads(row["face_embedding"]), dtype=np.float32)
                    for row in rows
                ],
            }

    named_profiles = {
        customer_id: profile
        for customer_id, profile in profiles.items()
        if not profile["name"].startswith("Khách hàng mới #")
    }
    merges = []
    for source_id, source in profiles.items():
        if not source["name"].startswith("Khách hàng mới #"):
            continue
        best = (None, None, -1.0)
        for target_id, target in named_profiles.items():
            for source_vector in source["vectors"]:
                source_norm = np.linalg.norm(source_vector)
                if source_norm == 0:
                    continue
                for target_vector in target["vectors"]:
                    target_norm = np.linalg.norm(target_vector)
                    if target_norm == 0 or target_vector.shape != source_vector.shape:
                        continue
                    score = float(
                        np.dot(source_vector, target_vector)
                        / (source_norm * target_norm)
                    )
                    if score > best[2]:
                        best = (target_id, target["name"], score)
        if best[0] is not None and best[2] >= threshold:
            merge_customer_records(source_id, best[0])
            merges.append((source_id, source["name"], best[0], best[1], best[2]))
    return merges


def get_order_history(customer_id, limit=20):
    """Return a customer's newest orders, including the branch for each visit."""
    limit = max(1, min(int(limit), 100))
    with _connection() as conn:
        rows = conn.execute(
            """SELECT order_id, branch_id, item_name, price, quantity, note, created_at
               FROM orders WHERE customer_id = ?
               ORDER BY created_at DESC, order_id DESC LIMIT ?""",
            (customer_id, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def get_latest_order(customer_id):
    """Return the newest order, retaining its source branch and timestamp."""
    history = get_order_history(customer_id, limit=1)
    if history:
        return history[0]
    return {
        "item_name": "Chưa có đơn hàng",
        "note": "",
        "branch_id": None,
        "created_at": None,
    }


def add_order(customer_id, branch_id, item_name, note="", price=0, quantity=1):
    """Record an order together with the branch that served it."""
    with _connection() as conn:
        cursor = conn.execute(
            """INSERT INTO orders
               (customer_id, branch_id, item_name, price, quantity, note)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (customer_id, branch_id, item_name, int(price), int(quantity), note),
        )
        return cursor.lastrowid


def get_favorite_drinks(customer_id, limit=3):
    """Return most frequently ordered drinks, with recent orders breaking ties."""
    limit = max(1, min(int(limit), 20))
    with _connection() as conn:
        rows = conn.execute(
            """SELECT item_name, SUM(quantity) AS order_count,
                      MAX(created_at) AS last_order_at
               FROM orders WHERE customer_id = ?
               GROUP BY item_name
               ORDER BY order_count DESC, last_order_at DESC LIMIT ?""",
            (customer_id, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def add_walk_in_order(
    branch_id, item_name, note="", similarity_score=None, price=0, quantity=1
):
    """Save an order without attaching an uncertain face to a customer profile."""
    with _connection() as conn:
        cursor = conn.execute(
            """INSERT INTO walk_in_orders
               (branch_id, item_name, price, quantity, note, similarity_score)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (branch_id, item_name, int(price), int(quantity), note, similarity_score),
        )
        return cursor.lastrowid


def get_customer_by_name(full_name):
    with _connection() as conn:
        row = conn.execute(
            "SELECT customer_id FROM customers WHERE full_name = ?", (full_name,)
        ).fetchone()
    return row["customer_id"] if row else None


def add_scan_event(branch_id, status, customer_id=None, similarity_score=None):
    """Persist a recognition attempt without saving the captured image."""
    with _connection() as conn:
        cursor = conn.execute(
            """INSERT INTO scan_events
               (customer_id, branch_id, status, similarity_score)
               VALUES (?, ?, ?, ?)""",
            (customer_id, branch_id, status, similarity_score),
        )
        return cursor.lastrowid


def get_scan_history(customer_id, limit=10):
    """Return the newest branches and outcomes for a recognized customer."""
    limit = max(1, min(int(limit), 100))
    with _connection() as conn:
        rows = conn.execute(
            """SELECT branch_id, status, similarity_score, created_at
               FROM scan_events WHERE customer_id = ?
               ORDER BY created_at DESC, scan_id DESC LIMIT ?""",
            (customer_id, limit),
        ).fetchall()
    return [dict(row) for row in rows]


if __name__ == "__main__":
    init_db()

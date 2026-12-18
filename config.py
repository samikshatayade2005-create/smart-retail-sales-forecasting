"""
config.py - central configuration + database helpers.

Every module does:
    import config
    df = config.run_query("SELECT * FROM products")

Credentials come from a `.env` file (copy .env.example -> .env), so no
passwords are hard-coded or committed to Git.
"""
import os
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import bindparam, create_engine, text
from sqlalchemy.engine import URL, Engine

# ---------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
DATA_RAW_DIR = BASE_DIR / "data" / "raw"
DATA_PROCESSED_DIR = BASE_DIR / "data" / "processed"
MODELS_DIR = BASE_DIR / "models"
SCHEMA_PATH = BASE_DIR / "database" / "schema.sql"

load_dotenv(BASE_DIR / ".env")

# ---------------------------------------------------------------------
# Database settings (override in .env)
# ---------------------------------------------------------------------
DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = int(os.getenv("DB_PORT", "3306"))
DB_USER = os.getenv("DB_USER", "root")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
DB_NAME = os.getenv("DB_NAME", "smart_retail_db")  # must match schema.sql

# ---------------------------------------------------------------------
# Business / ML settings shared by the modules
# ---------------------------------------------------------------------
STORE_NAME = "Smart Retail Grocery"
CURRENCY = "₹"

FORECAST_HORIZON_DAYS = 7          # Module 2: forecast window
SERVICE_LEVEL_Z = 1.65             # Module 3: z-score for ~95% service level
EXPIRY_CRITICAL_DAYS = 2           # Module 4: red banner
EXPIRY_WARNING_DAYS = 7            # Module 4: amber banner
RFM_CLUSTERS = 3                   # Module 5: Loyal / At-Risk / New
RANDOM_STATE = 42


# ---------------------------------------------------------------------
# Engine helpers
# ---------------------------------------------------------------------
def _build_url(include_db: bool = True) -> URL:
    """Build a SQLAlchemy URL (handles special characters in passwords)."""
    return URL.create(
        drivername="mysql+mysqlconnector",
        username=DB_USER,
        password=DB_PASSWORD,
        host=DB_HOST,
        port=DB_PORT,
        database=DB_NAME if include_db else None,
    )


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Shared engine bound to the project database (pooled, cached)."""
    return create_engine(_build_url(True), pool_pre_ping=True, pool_recycle=3600)


@lru_cache(maxsize=1)
def get_server_engine() -> Engine:
    """Engine WITHOUT a default database - used to create the DB itself."""
    return create_engine(_build_url(False), pool_pre_ping=True)


def run_query(sql: str, params: dict | None = None, parse_dates=None) -> pd.DataFrame:
    """
    Run a SELECT and return a DataFrame.

        config.run_query("SELECT * FROM transactions WHERE sale_date >= :d",
                         {"d": "2026-09-01"}, parse_dates=["sale_date"])
    """
    with get_engine().connect() as conn:
        return pd.read_sql(text(sql), conn, params=params, parse_dates=parse_dates)


class BillingError(ValueError):
    """An expected checkout validation error that can be shown to the cashier."""


@lru_cache(maxsize=1)
def ensure_billing_schema() -> None:
    """Create the bill header table for existing installations and reserve unique bill IDs."""
    with get_engine().begin() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS billing_bills (
                bill_id INT UNSIGNED NOT NULL AUTO_INCREMENT,
                store_id INT UNSIGNED NOT NULL,
                cashier_id INT UNSIGNED NOT NULL,
                customer_id INT UNSIGNED NULL,
                payment_method ENUM('Cash','UPI','Card') NOT NULL,
                sale_date DATE NOT NULL,
                subtotal DECIMAL(12,2) NOT NULL,
                tax_rate DECIMAL(5,2) NOT NULL DEFAULT 0,
                tax_amount DECIMAL(12,2) NOT NULL DEFAULT 0,
                discount_amount DECIMAL(12,2) NOT NULL DEFAULT 0,
                grand_total DECIMAL(12,2) NOT NULL,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (bill_id),
                INDEX idx_billing_store_created (store_id, created_at),
                CONSTRAINT fk_billing_store FOREIGN KEY (store_id)
                    REFERENCES stores (store_id) ON DELETE RESTRICT ON UPDATE CASCADE,
                CONSTRAINT fk_billing_cashier FOREIGN KEY (cashier_id)
                    REFERENCES users (user_id) ON DELETE RESTRICT ON UPDATE CASCADE,
                CONSTRAINT fk_billing_customer FOREIGN KEY (customer_id)
                    REFERENCES customers (customer_id) ON DELETE SET NULL ON UPDATE CASCADE
            ) ENGINE=InnoDB
        """))
        highest_id = conn.execute(text("""
            SELECT GREATEST(
                COALESCE((SELECT MAX(bill_id) FROM transactions), 0),
                COALESCE((SELECT MAX(bill_id) FROM billing_bills), 0)
            )
        """)).scalar_one()
        next_id = int(highest_id) + 1
        conn.execute(text(f"ALTER TABLE billing_bills AUTO_INCREMENT = {next_id}"))


def _money(value, field: str) -> Decimal:
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise BillingError(f"{field} must be a valid amount.") from exc
    if not amount.is_finite():
        raise BillingError(f"{field} must be a valid amount.")
    return amount


def process_checkout(
    store_id: int,
    cashier_id: int,
    items: dict[int, int],
    payment_method: str,
    discount_amount=0,
    tax_rate=0,
    customer_id: int | None = None,
    new_customer: dict | None = None,
    sale_date: date | None = None,
) -> dict:
    """Validate and commit a bill and its FIFO stock deductions atomically."""
    if not items:
        raise BillingError("Add at least one item before checkout.")
    if payment_method not in {"Cash", "UPI", "Card"}:
        raise BillingError("Choose Cash, UPI, or Card as the payment method.")
    if customer_id is not None and new_customer is not None:
        raise BillingError("Choose an existing customer or register a new one, not both.")

    quantities: dict[int, int] = {}
    for product_id, quantity in items.items():
        try:
            product_id, quantity = int(product_id), int(quantity)
        except (TypeError, ValueError) as exc:
            raise BillingError("The cart contains an invalid product or quantity.") from exc
        if product_id <= 0 or quantity <= 0 or quantity > 65535:
            raise BillingError("Each item quantity must be between 1 and 65,535.")
        quantities[product_id] = quantities.get(product_id, 0) + quantity
    if any(quantity > 65535 for quantity in quantities.values()):
        raise BillingError("An item's quantity exceeds the maximum supported quantity.")

    rate = _money(tax_rate, "Tax rate")
    discount = _money(discount_amount, "Discount")
    if rate < 0 or rate > 100:
        raise BillingError("Tax rate must be between 0% and 100%.")
    if discount < 0:
        raise BillingError("Discount cannot be negative.")

    sale_day = sale_date or date.today()
    product_ids = sorted(quantities)
    id_bind = bindparam("ids", expanding=True)
    receipt_lines = []

    with get_engine().begin() as conn:
        cashier = conn.execute(text(
            "SELECT user_id FROM users WHERE user_id=:u AND store_id=:s AND is_active=1 FOR UPDATE"),
            {"u": cashier_id, "s": store_id}).first()
        if cashier is None:
            raise BillingError("The selected cashier is not active for this store.")

        if customer_id is not None:
            customer = conn.execute(text(
                "SELECT customer_id FROM customers WHERE customer_id=:c AND store_id=:s FOR UPDATE"),
                {"c": customer_id, "s": store_id}).first()
            if customer is None:
                raise BillingError("The selected customer does not belong to this store.")
        if new_customer is not None:
            name = str(new_customer.get("name", "")).strip()
            contact = str(new_customer.get("contact", "")).strip()
            if not name or len(name) > 100 or len(contact) > 120:
                raise BillingError("Enter a customer name (up to 100 characters) and contact (up to 120).")

        product_rows = conn.execute(text(
            "SELECT product_id, name, unit_price FROM products "
            "WHERE product_id IN :ids ORDER BY product_id FOR UPDATE"
        ).bindparams(id_bind), {"ids": product_ids}).mappings().all()
        products = {int(row["product_id"]): row for row in product_rows}
        if len(products) != len(product_ids):
            raise BillingError("One or more cart products no longer exist. Refresh the catalog.")

        deductions: dict[int, list[tuple[int, int]]] = {}
        for product_id in product_ids:
            remaining = quantities[product_id]
            batches = conn.execute(text(
                "SELECT batch_id, current_stock FROM inventory_batches "
                "WHERE store_id=:s AND product_id=:p AND expiry_date >= :d AND current_stock > 0 "
                "ORDER BY expiry_date, received_date, batch_id FOR UPDATE"),
                {"s": store_id, "p": product_id, "d": sale_day}).mappings().all()
            available = sum(int(batch["current_stock"]) for batch in batches)
            if available < remaining:
                name = products[product_id]["name"]
                raise BillingError(f"Insufficient unexpired stock for {name}: "
                                   f"{available} available, {remaining} requested.")
            product_deductions = []
            for batch in batches:
                if remaining == 0:
                    break
                taken = min(remaining, int(batch["current_stock"]))
                product_deductions.append((int(batch["batch_id"]), taken))
                remaining -= taken
            deductions[product_id] = product_deductions

        subtotal = sum(
            (_money(products[pid]["unit_price"], "Product price") * quantity
             for pid, quantity in quantities.items()),
            Decimal("0.00"),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if discount > subtotal:
            raise BillingError("Discount cannot exceed the cart subtotal.")
        tax_amount = ((subtotal - discount) * rate / Decimal("100")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP)
        grand_total = subtotal - discount + tax_amount
        if grand_total > Decimal("9999999999.99"):
            raise BillingError("The bill total exceeds the database's supported amount.")

        if new_customer is not None:
            result = conn.execute(text(
                "INSERT INTO customers (store_id, customer_name, contact_info, registered_date) "
                "VALUES (:s, :n, :c, :d)"),
                {"s": store_id, "n": name, "c": contact or None, "d": sale_day})
            customer_id = int(result.lastrowid)

        for product_id in product_ids:
            for batch_id, taken in deductions[product_id]:
                updated = conn.execute(text(
                    "UPDATE inventory_batches SET current_stock=current_stock-:q "
                    "WHERE batch_id=:b AND store_id=:s AND current_stock>=:q"),
                    {"q": taken, "b": batch_id, "s": store_id})
                if updated.rowcount != 1:
                    raise BillingError("Stock changed during checkout. Please retry the bill.")

        header_result = conn.execute(text("""
            INSERT INTO billing_bills
                (store_id, cashier_id, customer_id, payment_method, sale_date, subtotal,
                 tax_rate, tax_amount, discount_amount, grand_total)
            VALUES (:s, :cashier, :customer, :payment, :d, :subtotal,
                    :rate, :tax, :discount, :total)
        """), {"s": store_id, "cashier": cashier_id, "customer": customer_id,
               "payment": payment_method, "d": sale_day, "subtotal": subtotal,
               "rate": rate, "tax": tax_amount, "discount": discount, "total": grand_total})
        bill_id = int(header_result.lastrowid)

        line_subtotals = {
            product_id: (_money(products[product_id]["unit_price"], "Product price")
                         * quantities[product_id]).quantize(Decimal("0.01"))
            for product_id in product_ids
        }
        subtotal_cents = int(subtotal * 100)
        discount_cents = int(discount * 100)
        discount_allocations = {
            product_id: (discount_cents * int(line_subtotals[product_id] * 100)) // subtotal_cents
            for product_id in product_ids
        }
        remaining_cents = discount_cents - sum(discount_allocations.values())
        remainder_order = sorted(
            product_ids,
            key=lambda product_id: (
                -(discount_cents * int(line_subtotals[product_id] * 100) % subtotal_cents),
                product_id,
            ),
        )
        for product_id in remainder_order[:remaining_cents]:
            discount_allocations[product_id] += 1

        line_inserts = []
        for product_id in product_ids:
            product = products[product_id]
            quantity = quantities[product_id]
            unit_price = _money(product["unit_price"], "Product price")
            line_subtotal = line_subtotals[product_id]
            line_discount = Decimal(discount_allocations[product_id]) / Decimal("100")
            line_total = line_subtotal - line_discount
            receipt_lines.append({
                "product_id": product_id,
                "name": str(product["name"]),
                "quantity": quantity,
                "unit_price": unit_price,
                "subtotal": line_subtotal,
                "discount": line_discount,
                "total": line_total,
            })
            line_inserts.append({
                "store_id": store_id, "bill_id": bill_id, "sale_date": sale_day,
                "product_id": product_id, "quantity": quantity, "unit_price": unit_price,
                "total_amount": line_total, "customer_id": customer_id,
            })

        conn.execute(text("""
            INSERT INTO transactions
                (store_id, bill_id, sale_date, product_id, quantity, unit_price, total_amount, customer_id)
            VALUES
                (:store_id, :bill_id, :sale_date, :product_id, :quantity, :unit_price, :total_amount, :customer_id)
        """), line_inserts)

    return {
        "bill_id": bill_id, "store_id": store_id, "cashier_id": cashier_id,
        "customer_id": customer_id, "customer_name": (name if new_customer is not None else None),
        "payment_method": payment_method, "sale_date": sale_day,
        "subtotal": subtotal, "tax_rate": rate, "tax_amount": tax_amount,
        "discount_amount": discount, "grand_total": grand_total, "lines": receipt_lines,
    }


def get_billing_history(store_id: int, limit: int = 200) -> pd.DataFrame:
    """Return recent bills for one store, including legacy transaction-only bills."""
    limit = max(1, min(int(limit), 1000))
    return run_query(f"""
        SELECT t.bill_id,
               COALESCE(MAX(b.created_at), CAST(MAX(t.sale_date) AS DATETIME)) AS bill_datetime,
               COALESCE(MAX(c.customer_name), 'Walk-in') AS customer,
               COALESCE(MAX(u.full_name), 'Legacy sale') AS cashier,
               COALESCE(MAX(b.payment_method), 'Legacy') AS payment_method,
               COALESCE(MAX(b.subtotal), SUM(t.total_amount)) AS subtotal,
               COALESCE(MAX(b.tax_amount), 0) AS tax_amount,
               COALESCE(MAX(b.discount_amount), 0) AS discount_amount,
               COALESCE(MAX(b.grand_total), SUM(t.total_amount)) AS grand_total,
               SUM(t.quantity) AS units
        FROM transactions t
        LEFT JOIN billing_bills b ON b.store_id=t.store_id AND b.bill_id=t.bill_id
        LEFT JOIN customers c ON c.customer_id=COALESCE(b.customer_id, t.customer_id)
        LEFT JOIN users u ON u.user_id=b.cashier_id
        WHERE t.store_id=:s
        GROUP BY t.bill_id
        ORDER BY MAX(t.sale_date) DESC, t.bill_id DESC
        LIMIT {limit}
    """, {"s": store_id}, parse_dates=["bill_datetime"])


def get_bill_receipt(store_id: int, bill_id: int) -> dict | None:
    """Load one store-scoped bill and its line items for receipt/history rendering."""
    header = run_query("""
        SELECT t.bill_id, MAX(t.sale_date) AS sale_date,
               COALESCE(MAX(b.cashier_id), 0) AS cashier_id,
               COALESCE(MAX(u.full_name), 'Legacy sale') AS cashier,
               COALESCE(MAX(c.customer_name), 'Walk-in') AS customer,
               COALESCE(MAX(b.payment_method), 'Legacy') AS payment_method,
               COALESCE(MAX(b.subtotal), SUM(t.total_amount)) AS subtotal,
               COALESCE(MAX(b.tax_rate), 0) AS tax_rate,
               COALESCE(MAX(b.tax_amount), 0) AS tax_amount,
               COALESCE(MAX(b.discount_amount), 0) AS discount_amount,
               COALESCE(MAX(b.grand_total), SUM(t.total_amount)) AS grand_total
        FROM transactions t
        LEFT JOIN billing_bills b ON b.store_id=t.store_id AND b.bill_id=t.bill_id
        LEFT JOIN customers c ON c.customer_id=COALESCE(b.customer_id, t.customer_id)
        LEFT JOIN users u ON u.user_id=b.cashier_id
        WHERE t.store_id=:s AND t.bill_id=:b
        GROUP BY t.bill_id
    """, {"s": store_id, "b": bill_id}, parse_dates=["sale_date"])
    if header.empty:
        return None
    lines = run_query("""
        SELECT p.name, t.quantity, t.unit_price, t.total_amount
        FROM transactions t JOIN products p ON p.product_id=t.product_id
        WHERE t.store_id=:s AND t.bill_id=:b
        ORDER BY p.name
    """, {"s": store_id, "b": bill_id})
    details = header.iloc[0].to_dict()
    details["lines"] = [
        {"name": str(row.name), "quantity": int(row.quantity),
         "unit_price": _money(row.unit_price, "Product price"),
         "subtotal": _money(row.unit_price, "Product price") * int(row.quantity),
         "discount": (_money(row.unit_price, "Product price") * int(row.quantity)
                      - _money(row.total_amount, "Line total")),
         "total": _money(row.total_amount, "Line total")}
        for row in lines.itertuples(index=False)
    ]
    details["bill_id"] = int(details["bill_id"])
    return details


@lru_cache(maxsize=64)
def get_asof_date(store_id: int):
    """
    "Today" for a store's dashboards = the day after its last recorded sale.
    Using the data's own clock keeps expiry / stock maths consistent even if
    you open the dashboard days after generating the mock data.
    A brand-new store with no sales yet falls back to the real today.
    Call get_asof_date.cache_clear() after loading new sales.
    """
    last = run_query("SELECT MAX(sale_date) AS d FROM transactions WHERE store_id = :s",
                     {"s": store_id}, parse_dates=["d"]).iloc[0, 0]
    if pd.isna(last):
        return pd.Timestamp.today().normalize()
    return (pd.Timestamp(last) + pd.Timedelta(days=1)).normalize()


def test_connection() -> bool:
    """Quick health check - returns True/False and prints the reason."""
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        print(f"Connected to MySQL database '{DB_NAME}' on {DB_HOST}:{DB_PORT}")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Database connection failed: {exc}")
        return False


if __name__ == "__main__":
    test_connection()

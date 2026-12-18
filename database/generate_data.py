"""
generate_data.py - realistic mock data for the Smart Retail project.

Simulates a grocery store day by day:
  * daily foot traffic (weekday/weekend pattern, month-start bump, festivals, slow growth, noise)
  * 4 customer behaviours -> distinct purchase histories (great for RFM):
        loyal   : visit often, whole period, bigger baskets
        regular : occasional shoppers
        at_risk : used to shop often, then stopped 6-15 weeks ago
        new     : first visit in the last ~4 weeks
    plus anonymous walk-ins (customer_id = NULL)
  * batch-level inventory with FIFO selling, supplier lead times, reorders,
    perishable expiry (milk 4 days, bread 4 days ...) and real waste/stock-outs

MULTI-STORE: creates 3 demo stores (own customers, stock, sales each), a developer admin account
and one manager login per store (passwords are stored hashed). See main() for the demo credentials.

Usage:
    python database/generate_data.py                 # 6 months, 3 stores -> CSV + MySQL
    python database/generate_data.py --days 30 --stores 1 --csv-only --out-dir test_pack
    python database/generate_data.py --seed 7 --customers 800
"""
import argparse
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from faker import Faker
from sqlalchemy import text

# allow `python database/generate_data.py` from the project root
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config  # noqa: E402
from utils import auth  # noqa: E402  (password hashing for the demo accounts)

# ---------------------------------------------------------------------
# Product catalogue (INR).  Tuple =
# (name, category, price, cost_ratio, shelf_life_days, popularity, lead_time_days)
# popularity = relative chance of being picked into a basket
# ---------------------------------------------------------------------
CATALOG = [
    # 5 perishables (short shelf life -> expiry / waste module) ...
    ("Full Cream Milk 500ml", "Dairy", 30, 0.82, 4, 12, 1),
    ("Curd 400g", "Dairy", 35, 0.78, 6, 7, 1),
    ("White Bread 400g", "Bakery", 40, 0.80, 4, 8, 1),
    ("Tomato 1kg", "Fruits & Vegetables", 40, 0.70, 5, 9, 1),
    ("Eggs 6 pcs", "Eggs & Meat", 48, 0.85, 10, 7, 1),
    # ... and 5 non-perishables (long shelf life -> reorder / safety-stock module)
    ("Basmati Rice 1kg", "Staples", 110, 0.85, 365, 4, 3),
    ("Sugar 1kg", "Staples", 46, 0.90, 365, 5, 3),
    ("Sunflower Oil 1L", "Staples", 140, 0.90, 270, 4, 3),
    ("Potato Chips 52g", "Snacks", 20, 0.80, 90, 8, 2),
    ("Cola 750ml", "Beverages", 40, 0.80, 180, 6, 2),
]
PERISHABLE_MAX_SHELF_LIFE = 30  # days <= this => is_perishable = 1

# ---------------------------------------------------------------------
# Traffic model
# ---------------------------------------------------------------------
BASE_FOOTFALL = 70                                     # avg bills/day
WEEKDAY_FACTOR = [0.85, 0.85, 0.90, 0.95, 1.15, 1.40, 1.35]  # Mon..Sun
# Illustrative festival / event days (extra traffic on the day and day before)
FESTIVAL_DATES = {date(2026, 8, 15), date(2026, 8, 28), date(2026, 9, 14),
                  date(2026, 10, 2), date(2026, 10, 20), date(2026, 11, 8)}
QTY_CHOICES, QTY_PROBS = [1, 2, 3, 4], [0.60, 0.25, 0.10, 0.05]
AVG_QTY = float(np.dot(QTY_CHOICES, QTY_PROBS))
BASKET_LAMBDA = {"loyal": 2.6, "regular": 1.8, "at_risk": 2.0, "new": 1.6, "walkin": 1.2}  # extra items per bill (10-item store)


def build_traffic(dates, rng, base=BASE_FOOTFALL):
    """Expected number of bills per day (shape: len(dates))."""
    traffic = []
    for i, d in enumerate(dates):
        f = base * WEEKDAY_FACTOR[d.weekday()]
        f *= 1 + 0.0006 * i                      # slow business growth
        if d.day <= 5:
            f *= 1.15                            # salary / month-start shopping
        if d in FESTIVAL_DATES or (d + timedelta(days=1)) in FESTIVAL_DATES:
            f *= 1.25
        f *= rng.lognormal(0, 0.07)              # random daily noise
        traffic.append(int(round(f)))
    return np.array(traffic)


# ---------------------------------------------------------------------
# Table builders
# ---------------------------------------------------------------------
def build_products() -> pd.DataFrame:
    rows = []
    for pid, (name, cat, price, ratio, shelf, _pop, lead) in enumerate(CATALOG, start=1):
        rows.append(dict(product_id=pid, name=name, category=cat,
                         unit_price=float(price), cost_price=round(price * ratio, 2),
                         shelf_life_days=shelf, lead_time_days=lead,
                         is_perishable=int(shelf <= PERISHABLE_MAX_SHELF_LIFE)))
    return pd.DataFrame(rows)


def build_customers(n, dates, rng, fake):
    """Customer table + hidden behaviour profile (type, active window, visit prob)."""
    start, end, n_days = dates[0], dates[-1], len(dates)
    types = rng.choice(["loyal", "regular", "at_risk", "new"], size=n, p=[0.25, 0.35, 0.22, 0.18])
    rows, profile = [], []
    for cid in range(1, n + 1):
        t = types[cid - 1]
        if t == "loyal":
            first, last, p = start + timedelta(days=int(rng.integers(0, 15))), end, rng.uniform(0.22, 0.40)
        elif t == "regular":
            first, last, p = start + timedelta(days=int(rng.integers(0, n_days // 2))), end, rng.uniform(0.04, 0.10)
        elif t == "at_risk":
            first = start + timedelta(days=int(rng.integers(0, 15)))
            lo = min(45, max(7, n_days // 3))              # works for 1-month as well as 6-month histories
            hi = max(lo + 1, min(110, n_days - 5))
            last = end - timedelta(days=int(rng.integers(lo, hi)))
            p = rng.uniform(0.12, 0.25)
        else:  # new
            first, last, p = end - timedelta(days=int(rng.integers(2, max(3, min(28, n_days - 2))))), end, rng.uniform(0.15, 0.30)
        if last <= first:
            last = first + timedelta(days=10)
        rows.append(dict(customer_id=cid, customer_name=fake.name(),
                         contact_info=fake.phone_number(), registered_date=first))
        profile.append((t, first, last, p))
    return pd.DataFrame(rows), profile


# ---------------------------------------------------------------------
# Core simulation
# ---------------------------------------------------------------------
def simulate(dates, products, customers, profile, rng, footfall=BASE_FOOTFALL):
    P = len(products)
    pop = np.array([c[5] for c in CATALOG], dtype=float)
    pop_p = pop / pop.sum()
    prices = products["unit_price"].to_numpy()
    shelf = products["shelf_life_days"].to_numpy()
    lead = products["lead_time_days"].to_numpy()
    cats = products["category"].to_numpy()
    category_list = sorted(set(cats))

    # per-customer product weights: 2 favourite categories get 2.5x weight
    cust_weights = []
    for _ in range(len(customers)):
        fav = set(rng.choice(category_list, size=2, replace=False))
        w = pop * np.where(np.isin(cats, list(fav)), 2.5, 1.0)
        cust_weights.append(w / w.sum())

    traffic = build_traffic(dates, rng, footfall)
    mean_traffic = traffic.mean()
    items_per_bill = 1 + BASKET_LAMBDA["regular"]
    # expected daily units per product (used to size first stock & orders)
    exp_daily = mean_traffic * items_per_bill * pop_p * AVG_QTY

    # customer arrays for vectorised daily visit sampling
    ctype = np.array([p[0] for p in profile])
    first = np.array([p[1] for p in profile])
    last = np.array([p[2] for p in profile])
    vprob = np.array([p[3] for p in profile])

    # ---- inventory state -------------------------------------------------
    batches, active = [], {i: [] for i in range(P)}

    def add_batch(i, received, qty):
        life = int(max(2, shelf[i] + rng.integers(-1, 2) if shelf[i] <= PERISHABLE_MAX_SHELF_LIFE
                       else shelf[i] * rng.uniform(0.7, 1.0)))
        b = dict(batch_id=len(batches) + 1, product_id=i + 1, received_date=received,
                 expiry_date=received + timedelta(days=life),
                 initial_quantity=int(qty), current_stock=int(qty))
        batches.append(b)
        active[i].append(b)
        active[i].sort(key=lambda x: x["expiry_date"])   # FIFO = earliest expiry first

    def cover_days(i):
        return max(1.5, min(14, shelf[i] * 0.7))

    for i in range(P):  # opening stock, received just before day 1
        add_batch(i, dates[0] - timedelta(days=int(rng.integers(1, 4))),
                  max(5, exp_daily[i] * cover_days(i) * rng.uniform(0.8, 1.2)))

    pending, history = {}, {i: [] for i in range(P)}
    sales_rows, bill_id, lost_units = [], 0, np.zeros(P)

    for d_idx, d in enumerate(dates):
        # 1) deliveries arrive
        for i, (arrive, qty) in list(pending.items()):
            if arrive <= d:
                add_batch(i, d, qty)
                del pending[i]
        # 2) drop expired batches from the sellable list; compute sellable stock
        sellable = np.zeros(P)
        for i in range(P):
            active[i] = [b for b in active[i] if b["expiry_date"] > d and b["current_stock"] > 0]
            sellable[i] = sum(b["current_stock"] for b in active[i])
        units_today = np.zeros(P)

        # 3) who shops today?
        mult = traffic[d_idx] / mean_traffic
        in_window = (first <= d) & (last >= d)
        visits = np.where(in_window & (rng.random(len(customers)) < np.minimum(1, vprob * mult)))[0]
        n_walkin = max(5, traffic[d_idx] - len(visits))
        shoppers = [(int(c) + 1, ctype[c], cust_weights[c]) for c in visits] + \
                   [(None, "walkin", pop_p)] * n_walkin
        rng.shuffle(shoppers)

        # 4) build each bill and deplete stock FIFO
        for cust_id, kind, w in shoppers:
            n_items = int(min(1 + rng.poisson(BASKET_LAMBDA[kind]), 12, P))
            bill_id += 1
            for i in rng.choice(P, size=n_items, replace=False, p=w):
                qty = int(rng.choice(QTY_CHOICES, p=QTY_PROBS))
                if sellable[i] <= 0:
                    lost_units[i] += qty               # stock-out => lost sale
                    continue
                sold = int(min(qty, sellable[i]))
                remaining = sold
                for b in active[i]:
                    take = min(b["current_stock"], remaining)
                    b["current_stock"] -= take
                    remaining -= take
                    if remaining == 0:
                        break
                sellable[i] -= sold
                units_today[i] += sold
                sales_rows.append((bill_id, d, i + 1, sold, float(prices[i]),
                                   round(sold * prices[i], 2), cust_id))

        # 5) end-of-day reorder decision (trailing 7-day demand drives the order)
        for i in range(P):
            history[i].append(units_today[i])
            avg = max(1.0, float(np.mean(history[i][-7:])) if d_idx >= 3 else exp_daily[i])
            if i not in pending and sellable[i] <= avg * (lead[i] + 1.5):
                qty = max(5, int(np.ceil(avg * cover_days(i) * rng.uniform(0.9, 1.25))))
                pending[i] = (d + timedelta(days=int(lead[i])), qty)

    sales = pd.DataFrame(sales_rows, columns=["bill_id", "sale_date", "product_id", "quantity",
                                              "unit_price", "total_amount", "customer_id"])
    sales.insert(0, "transaction_id", np.arange(1, len(sales) + 1))
    sales["customer_id"] = sales["customer_id"].astype(object).where(sales["customer_id"].notna(), None)
    return sales, pd.DataFrame(batches), traffic, lost_units


# ---------------------------------------------------------------------
# Database loading
# ---------------------------------------------------------------------
def init_schema():
    """Execute database/schema.sql (drops + re-creates all tables)."""
    sql = re.sub(r"--.*", "", config.SCHEMA_PATH.read_text(encoding="utf-8"))
    statements = [s.strip() for s in sql.split(";") if s.strip()]
    with config.get_server_engine().begin() as conn:
        for stmt in statements:
            conn.execute(text(stmt))
    print(f"Schema created from {config.SCHEMA_PATH.name}")


def load_to_mysql(tables: dict):
    engine = config.get_engine()
    # parents first: stores -> (users added separately) -> customers/products -> batches/transactions
    for name in ["stores", "customers", "products", "inventory_batches", "transactions"]:
        tables[name].to_sql(name, engine, if_exists="append", index=False,
                            chunksize=5000, method="multi")
        print(f"  loaded {len(tables[name]):>8,} rows -> {name}")


# ---------------------------------------------------------------------
# Demo stores (each gets its OWN customers, stock and sales) + demo logins
# (store_name, city, footfall scale vs BASE_FOOTFALL, manager username, manager full name)
# ---------------------------------------------------------------------
STORES = [
    ("Smart Retail - Aurangabad", "Aurangabad", 1.0, "aurangabad_mgr", "Ravi Deshmukh"),
    ("Fresh Basket - Pune", "Pune", 1.4, "pune_mgr", "Neha Kulkarni"),
    ("Green Mart - Nagpur", "Nagpur", 0.7, "nagpur_mgr", "Amit Patil"),
]
ADMIN_USER, ADMIN_PASSWORD = "admin", "Admin@123"        # you, the developer - CHANGE after first login
MANAGER_PASSWORD = "Store@123"                           # demo managers - CHANGE or delete in production


def create_demo_accounts(n_stores: int = len(STORES)):
    """Admin (developer) account + one manager per demo store."""
    auth.create_user(ADMIN_USER, ADMIN_PASSWORD, "System Administrator", role="admin", store_id=None)
    for sid, (_, _, _, uname, full) in enumerate(STORES[:n_stores], start=1):
        auth.create_user(uname, MANAGER_PASSWORD, full, role="manager", store_id=sid)
    print(f"  created {1 + n_stores} demo user accounts")


# ---------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--months", type=float, default=6, help="history length, 3-6 recommended")
    ap.add_argument("--days", type=int, default=None, help="exact history length in days (overrides --months)")
    ap.add_argument("--out-dir", type=Path, default=None, help="where to write the CSVs (default data/raw)")
    ap.add_argument("--customers", type=int, default=300, help="customers for a store with scale 1.0")
    ap.add_argument("--stores", type=int, default=3, choices=range(1, len(STORES) + 1), help="demo stores (1-3)")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--end-date", type=date.fromisoformat, default=None, help="default: yesterday")
    ap.add_argument("--csv-only", action="store_true", help="skip MySQL, only write CSVs")
    args = ap.parse_args()

    end = args.end_date or (date.today() - timedelta(days=1))
    n_days = args.days or int(round(args.months * 30.4))
    out_dir = args.out_dir or config.DATA_RAW_DIR
    dates = [end - timedelta(days=n_days - 1 - i) for i in range(n_days)]
    products = build_products()
    store_rows, cust_parts, batch_parts, sale_parts = [], [], [], []
    off = dict(customer=0, batch=0, tx=0, bill=0)

    for sid, (sname, city, scale, _u, _f) in enumerate(STORES[:args.stores], start=1):
        rng = np.random.default_rng(args.seed + sid)
        Faker.seed(args.seed + sid)
        fake = Faker("en_IN")
        n_cust = max(60, int(args.customers * scale))
        print(f"[{sname}] simulating {dates[0]} -> {dates[-1]} ({n_days} days, {n_cust} customers)...")
        customers, profile = build_customers(n_cust, dates, rng, fake)
        sales, batches, traffic, lost = simulate(dates, products, customers, profile, rng, BASE_FOOTFALL * scale)

        # make ids globally unique across stores, then tag with store_id
        customers["customer_id"] += off["customer"]
        sales["customer_id"] = sales["customer_id"].map(lambda c: None if pd.isna(c) else int(c) + off["customer"])
        sales["transaction_id"] += off["tx"]
        sales["bill_id"] += off["bill"]
        batches["batch_id"] += off["batch"]
        off.update(customer=off["customer"] + len(customers), batch=off["batch"] + len(batches),
                   tx=off["tx"] + len(sales), bill=off["bill"] + int(sales["bill_id"].max() - off["bill"]))
        for df in (customers, sales, batches):
            df.insert(1, "store_id", sid)
        store_rows.append(dict(store_id=sid, store_name=sname, city=city))
        cust_parts.append(customers); batch_parts.append(batches); sale_parts.append(sales)

        waste = (batches[(batches["expiry_date"] <= end) & (batches["current_stock"] > 0)]
                 .merge(products[["product_id", "cost_price"]], on="product_id")
                 .eval("current_stock * cost_price").sum())
        print(f"    {len(sales):,} lines / {sales['bill_id'].nunique():,} bills, revenue {config.CURRENCY}"
              f"{sales['total_amount'].sum():,.0f}, daily bills {traffic.min()}-{traffic.max()}, "
              f"expired waste {config.CURRENCY}{waste:,.0f}")

    tables = {"stores": pd.DataFrame(store_rows), "customers": pd.concat(cust_parts, ignore_index=True),
              "products": products, "inventory_batches": pd.concat(batch_parts, ignore_index=True),
              "transactions": pd.concat(sale_parts, ignore_index=True)}

    # ---- CSV copies (handy for notebooks / sharing) ----
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        df.to_csv(out_dir / f"{name}.csv", index=False)
    print(f"CSV files written to {out_dir}")

    if args.csv_only:
        print("\n--csv-only set: MySQL not touched.")
        return
    print("\nLoading into MySQL...")
    init_schema()
    load_to_mysql(tables)
    create_demo_accounts(args.stores)
    print("\nDemo logins (change these passwords!):")
    print(f"  developer/admin : {ADMIN_USER} / {ADMIN_PASSWORD}")
    for _, _, _, uname, _ in STORES[:args.stores]:
        print(f"  store manager   : {uname} / {MANAGER_PASSWORD}")
    print("Done. Test with:  python config.py   then   streamlit run app.py")


if __name__ == "__main__":
    main()

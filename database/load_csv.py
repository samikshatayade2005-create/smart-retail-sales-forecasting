"""
load_csv.py - load a folder of CSV files (stores, products, customers, inventory_batches, transactions)
into MySQL. Use it to load the ready-made test dataset or your own exports.

    python database/load_csv.py --dir path/to/test_dataset

WARNING: re-creates all tables (schema.sql) first, so existing data is replaced.
Also creates the developer login (admin) and one manager login per store: <store-name-slug>_mgr.
Passwords: Admin@123 (admin) / Store@123 (managers) - change them after the first login.
"""
import argparse
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config  # noqa: E402
from database.generate_data import ADMIN_PASSWORD, ADMIN_USER, MANAGER_PASSWORD, init_schema, load_to_mysql  # noqa: E402
from utils import auth  # noqa: E402

TABLES = ["stores", "customers", "products", "inventory_batches", "transactions"]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--dir", type=Path, required=True, help="folder containing the 5 CSV files")
    args = ap.parse_args()

    date_cols = {"customers": ["registered_date"], "inventory_batches": ["received_date", "expiry_date"],
                 "transactions": ["sale_date"]}
    tables = {}
    for name in TABLES:
        path = args.dir / f"{name}.csv"
        if not path.exists():
            sys.exit(f"Missing file: {path}")
        df = pd.read_csv(path, parse_dates=date_cols.get(name, []))
        for c in date_cols.get(name, []):
            df[c] = df[c].dt.date
        if name == "transactions":   # empty customer_id (walk-ins) must load as NULL, not NaN
            df["customer_id"] = df["customer_id"].astype("Int64").astype(object).where(df["customer_id"].notna(), None)
        tables[name] = df

    print(f"Loading {args.dir} into MySQL database '{config.DB_NAME}' (tables are re-created)...")
    init_schema()
    load_to_mysql(tables)
    auth.create_user(ADMIN_USER, ADMIN_PASSWORD, "System Administrator", role="admin")
    print(f"  admin login   : {ADMIN_USER} / {ADMIN_PASSWORD}")
    for _, r in tables["stores"].iterrows():
        uname = re.sub(r"[^a-z0-9]+", "_", r["store_name"].lower()).strip("_")[:24] + "_mgr"
        auth.create_user(uname, MANAGER_PASSWORD, f"Manager - {r['store_name']}", "manager", int(r["store_id"]))
        print(f"  manager login : {uname} / {MANAGER_PASSWORD}   ({r['store_name']})")
    print("Done. Start the app with:  streamlit run app.py")


if __name__ == "__main__":
    main()

"""
Data Entry - how a store owner loads and maintains its data. Works with YOUR file, whatever its columns are called:

  1. Upload sales   : CSV or Excel; you tell the app which column is the date / product / quantity (it guesses
                      from the column names). Optional: price, amount, bill number, customer, category.
                      Products that are not in the catalogue can be added automatically.
  2. Upload stock   : CSV or Excel with product, quantity and (optionally) expiry date per batch.
  3. Add stock      : one batch by hand.
  4. Remove stock   : damaged / expired / returned units.
Everything is written for the selected store only.
"""
from __future__ import annotations

import re

import numpy as np
import pandas as pd
import streamlit as st
from sqlalchemy import text

import config

NONE = "(none)"

# field key -> (label, required, hint, column-name synonyms used for auto-detection)
SALES_FIELDS = {
    "sale_date": ("Date", True, "Date of the sale", ["saledate", "date", "orderdate", "invoicedate", "billdate", "transactiondate", "day", "datetime", "timestamp"]),
    "product": ("Product", True, "Product / item name", ["product", "productname", "item", "itemname", "description", "sku", "name", "article"]),
    "quantity": ("Quantity", False, "Units sold. Leave as (none) to count every row as 1 unit", ["quantity", "qty", "units", "unitssold", "qtysold", "count", "pcs"]),
    "unit_price": ("Unit price", False, "Selling price per unit (default: catalogue price)", ["unitprice", "price", "rate", "mrp", "sellingprice", "priceperunit"]),
    "total_amount": ("Line amount", False, "Total for the line (default: quantity x price)", ["totalamount", "amount", "total", "linetotal", "sales", "revenue", "value", "netamount"]),
    "bill_id": ("Bill / invoice no.", False, "Rows with the same bill number are one basket", ["billid", "billno", "billnumber", "invoice", "invoiceno", "invoicenumber", "orderid", "receipt", "transactionid"]),
    "customer": ("Customer", False, "Name, phone or ID. Needed for customer segmentation", ["customer", "customername", "customerid", "customerphone", "phone", "mobile", "custid", "member", "contact"]),
    "category": ("Category", False, "Only used when new products are added", ["category", "productcategory", "department", "group", "type"]),
}
STOCK_FIELDS = {
    "product": ("Product", True, "Product / item name", SALES_FIELDS["product"][3]),
    "quantity": ("Quantity", True, "Units in the batch / on hand", ["quantity", "qty", "stock", "units", "onhand", "currentstock", "closingstock"]),
    "expiry_date": ("Expiry date", False, "Leave as (none) to use received date + product shelf life", ["expirydate", "expiry", "expdate", "bestbefore", "useby", "expiration"]),
    "received_date": ("Received date", False, "Leave as (none) to use the store's latest date", ["receiveddate", "received", "deliverydate", "purchasedate", "date", "mfgdate"]),
}


# ---------------------------------------------------------------------
# Reading files + guessing columns
# ---------------------------------------------------------------------
def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def guess_mapping(columns, fields: dict) -> dict:
    """Best-guess {field: column or None} from the column names."""
    norm = {_norm(c): c for c in columns}
    used, out = set(), {}
    for key, (_label, _req, _hint, syns) in fields.items():
        out[key] = None
        for s in syns:
            if s in norm and norm[s] not in used:
                out[key] = norm[s]
                used.add(norm[s])
                break
    return out


def read_table(uploaded, sheet: str | None = None) -> pd.DataFrame:
    """Read an uploaded CSV / Excel file into a DataFrame (delimiter and encoding auto-detected)."""
    name = uploaded.name.lower()
    uploaded.seek(0)
    if name.endswith((".xlsx", ".xlsm", ".xls")):
        df = pd.read_excel(uploaded, sheet_name=sheet or 0)
    else:
        try:
            df = pd.read_csv(uploaded, sep=None, engine="python")
        except UnicodeDecodeError:
            uploaded.seek(0)
            df = pd.read_csv(uploaded, sep=None, engine="python", encoding="latin-1")
    df.columns = [str(c).strip() for c in df.columns]
    return df.dropna(how="all")


def _mapping_ui(raw: pd.DataFrame, fields: dict, key: str) -> dict:
    """Dropdowns: which column of YOUR file is which field. Returns {field: column or None}."""
    options = [NONE] + list(raw.columns)
    guess = guess_mapping(raw.columns, fields)
    cols = st.columns(3)
    mapping = {}
    for i, (fkey, (label, required, hint, _)) in enumerate(fields.items()):
        idx = options.index(guess[fkey]) if guess[fkey] in options else 0
        choice = cols[i % 3].selectbox(label + (" *" if required else ""), options, index=idx, help=hint,
                                       key=f"{key}_{fkey}")
        mapping[fkey] = None if choice == NONE else choice
    return mapping


# ---------------------------------------------------------------------
# SALES: validate -> save
# ---------------------------------------------------------------------
def prepare_sales(raw: pd.DataFrame, mapping: dict, products: pd.DataFrame, dayfirst: bool,
                  add_new: bool) -> tuple[pd.DataFrame, dict]:
    """Turn the user's table into clean rows. Returns (clean, counts of problems)."""
    raw = raw.reset_index(drop=True)
    n = len(raw)
    g = lambda k: raw[mapping[k]] if mapping.get(k) else pd.Series([np.nan] * n, index=raw.index)  # noqa: E731
    df = pd.DataFrame({"sale_date": pd.to_datetime(g("sale_date"), errors="coerce", dayfirst=dayfirst),
                       "display": g("product").astype(str).str.strip()}, index=raw.index)
    df.loc[g("product").isna(), "display"] = ""
    df["key"] = df["display"].str.lower()
    qty = pd.to_numeric(g("quantity"), errors="coerce") if mapping.get("quantity") else pd.Series(1.0, index=raw.index)
    df["quantity"] = qty
    df["price"] = pd.to_numeric(g("unit_price"), errors="coerce")
    df["amount"] = pd.to_numeric(g("total_amount"), errors="coerce")
    df["bill"] = g("bill_id")
    df["customer"] = g("customer").astype(object)
    df["category"] = g("category").astype(str).where(g("category").notna(), None)

    catalogue = products.assign(key=products["name"].str.lower()).drop_duplicates("key")
    df = df.merge(catalogue[["key", "product_id", "unit_price"]].rename(columns={"unit_price": "cat_price"}),
                  on="key", how="left")

    bad_date = df["sale_date"].isna()
    bad_qty = df["quantity"].isna() | (df["quantity"] <= 0) | (df["quantity"] > 60000)
    no_prod = df["key"].eq("") | df["key"].eq("nan")
    unknown = df["product_id"].isna() & ~no_prod
    counts = {"bad_date": int(bad_date.sum()), "bad_quantity": int(bad_qty.sum()),
              "no_product": int(no_prod.sum()), "unknown_product": 0, "new_products": []}

    reject = bad_date | bad_qty | no_prod
    if add_new:
        # a new product needs some price: the price column, or amount / quantity
        est = df["price"].fillna(df["amount"] / df["quantity"])
        no_price = unknown & est.isna() & ~reject
        counts["no_price_for_new"] = int(no_price.sum())
        reject = reject | no_price
        newkeys = df.loc[unknown & ~reject, "key"].unique().tolist()
        counts["new_products"] = [df.loc[df["key"] == k, "display"].iloc[0] for k in newkeys]
    else:
        counts["unknown_product"] = int((unknown & ~reject).sum())
        counts["unknown_names"] = df.loc[unknown & ~reject, "display"].unique().tolist()[:8]
        reject = reject | unknown
    counts["rejected"] = int(reject.sum())
    clean = df[~reject].copy()
    clean["quantity"] = np.maximum(1, clean["quantity"].round()).astype(int)
    return clean, counts


def save_sales(store_id: int, clean: pd.DataFrame, replace_range: bool) -> dict:
    """Write validated sales (and any new products / customers) in ONE transaction."""
    res = {"lines": 0, "new_products": 0, "new_customers": 0}
    with config.get_engine().begin() as conn:
        prod = pd.read_sql(text("SELECT product_id, name, unit_price FROM products"), conn)
        prod["key"] = prod["name"].str.lower()
        pid_by_key = dict(zip(prod["key"], prod["product_id"]))
        price_by_key = dict(zip(prod["key"], prod["unit_price"]))

        # 1) new products
        est = clean["price"].fillna(clean["amount"] / clean["quantity"])
        for key, grp in clean[clean["product_id"].isna()].groupby("key"):
            if key in pid_by_key:                      # already created (e.g. by an earlier upload)
                continue
            price = float(round(est[grp.index].median(), 2))
            price = price if price > 0 else 1.0
            cat = grp["category"].dropna()
            cat = cat.iloc[0] if len(cat) and cat.iloc[0] not in ("None", "nan") else "Uncategorised"
            r = conn.execute(text(
                "INSERT INTO products (name, category, unit_price, cost_price, shelf_life_days, lead_time_days, "
                "is_perishable) VALUES (:n, :c, :p, :cp, 365, 3, 0)"),
                {"n": grp["display"].iloc[0][:120], "c": str(cat)[:60], "p": price, "cp": round(price * 0.8, 2)})
            pid_by_key[key], price_by_key[key] = r.lastrowid, price
            res["new_products"] += 1
        clean = clean.copy()
        clean["product_id"] = clean["key"].map(pid_by_key).astype(int)
        clean["cat_price"] = clean["key"].map(price_by_key)

        # 2) customers (matched by name or phone within THIS store, created when missing)
        cust_ids = pd.Series([None] * len(clean), index=clean.index, dtype=object)
        cvals = clean["customer"].dropna().astype(str).str.strip()
        cvals = cvals[~cvals.str.lower().isin(["", "nan", "none", "walk-in", "walkin", "cash"])]
        if len(cvals):
            existing = pd.read_sql(text("SELECT customer_id, customer_name, contact_info FROM customers "
                                        "WHERE store_id = :s"), conn, params={"s": store_id})
            lookup = {}
            for r in existing.itertuples():
                lookup[str(r.customer_name).strip().lower()] = int(r.customer_id)
                if r.contact_info:
                    lookup[str(r.contact_info).strip().lower()] = int(r.customer_id)
            first_seen = clean.loc[cvals.index].groupby(cvals.str.lower())["sale_date"].min()
            for val in cvals.unique():
                if val.lower() not in lookup:
                    is_phone = bool(re.fullmatch(r"[+\d][\d\s\-]{6,}", val))
                    r = conn.execute(text(
                        "INSERT INTO customers (store_id, customer_name, contact_info, registered_date) "
                        "VALUES (:s, :n, :c, :d)"),
                        {"s": store_id, "n": (f"Customer {val}" if is_phone else val)[:100],
                         "c": val[:120] if is_phone else None, "d": first_seen[val.lower()].date()})
                    lookup[val.lower()] = r.lastrowid
                    res["new_customers"] += 1
            cust_ids.loc[cvals.index] = cvals.str.lower().map(lookup)

        # 3) bills: same (date, bill no.) = one basket; no bill column = one bill per row
        base = conn.execute(text("SELECT COALESCE(MAX(bill_id), 0) FROM transactions WHERE store_id=:s"),
                            {"s": store_id}).scalar()
        bill_values = clean["bill"].astype("string").str.strip()
        has_bill_number = clean["bill"].notna() & bill_values.ne("")
        if has_bill_number.any():
            sale_days = clean["sale_date"].dt.strftime("%Y%m%d")
            bill_keys = [
                (sale_days.loc[index], str(bill_values.loc[index]))
                if has_bill_number.loc[index] else (sale_days.loc[index], "missing", int(index))
                for index in clean.index
            ]
            bills = pd.factorize(pd.Series(bill_keys, index=clean.index), sort=False)[0] + 1 + base
        else:
            bills = np.arange(len(clean)) + 1 + base

        # 4) prices
        unit_price = clean["price"].fillna(clean["amount"] / clean["quantity"]).fillna(clean["cat_price"])
        total = clean["amount"].fillna(clean["quantity"] * unit_price)

        out = pd.DataFrame({"store_id": store_id, "bill_id": bills, "sale_date": clean["sale_date"].dt.date.to_numpy(),
                            "product_id": clean["product_id"].to_numpy(), "quantity": clean["quantity"].to_numpy(),
                            "unit_price": unit_price.round(2).to_numpy(), "total_amount": total.round(2).to_numpy(),
                            "customer_id": [None if pd.isna(v) else int(v) for v in cust_ids]})
        out["customer_id"] = out["customer_id"].astype(object)
        if replace_range:
            conn.execute(text("DELETE FROM transactions WHERE store_id=:s AND sale_date BETWEEN :a AND :b"),
                         {"s": store_id, "a": out["sale_date"].min(), "b": out["sale_date"].max()})
        out.to_sql("transactions", conn, if_exists="append", index=False, chunksize=2000, method="multi")
        res["lines"] = len(out)
    return res


# ---------------------------------------------------------------------
# STOCK upload
# ---------------------------------------------------------------------
def save_stock(store_id: int, raw: pd.DataFrame, mapping: dict, products: pd.DataFrame, dayfirst: bool,
               default_received: pd.Timestamp) -> tuple[int, list[str]]:
    """Insert one batch per row. Returns (rows saved, problems)."""
    raw = raw.reset_index(drop=True)
    n = len(raw)
    g = lambda k: raw[mapping[k]] if mapping.get(k) else pd.Series([np.nan] * n, index=raw.index)  # noqa: E731
    df = pd.DataFrame({"key": g("product").astype(str).str.strip().str.lower(),
                       "qty": pd.to_numeric(g("quantity"), errors="coerce"),
                       "expiry": pd.to_datetime(g("expiry_date"), errors="coerce", dayfirst=dayfirst),
                       "received": pd.to_datetime(g("received_date"), errors="coerce", dayfirst=dayfirst)})
    cat = products.assign(key=products["name"].str.lower()).drop_duplicates("key")[["key", "product_id", "shelf_life_days"]]
    df = df.merge(cat, on="key", how="left")
    problems = []
    unknown = df["product_id"].isna()
    if unknown.any():
        names = raw.loc[unknown.to_numpy(), mapping["product"]].astype(str).unique()[:6]
        problems.append(f"{int(unknown.sum())} row(s) skipped: product not in the catalogue "
                        f"({', '.join(names)}). Upload sales with 'add new products' on first, then the stock.")
    bad_q = df["qty"].isna() | (df["qty"] <= 0)
    if (bad_q & ~unknown).any():
        problems.append(f"{int((bad_q & ~unknown).sum())} row(s) skipped: bad quantity.")
    df = df[~unknown & ~bad_q].copy()
    df["received"] = df["received"].fillna(default_received).dt.normalize()
    df["expiry"] = df["expiry"].fillna(df["received"] + pd.to_timedelta(df["shelf_life_days"], unit="D"))
    bad_exp = df["expiry"] <= df["received"]
    if bad_exp.any():
        problems.append(f"{int(bad_exp.sum())} row(s) skipped: expiry date is not after the received date.")
        df = df[~bad_exp]
    if df.empty:
        return 0, problems
    rows = [{"s": store_id, "p": int(r.product_id), "r": r.received.date(), "e": r.expiry.date(), "q": int(round(r.qty))}
            for r in df.itertuples()]
    with config.get_engine().begin() as conn:
        conn.execute(text("INSERT INTO inventory_batches (store_id, product_id, received_date, expiry_date, "
                          "initial_quantity, current_stock) VALUES (:s,:p,:r,:e,:q,:q)"), rows)
    return len(rows), problems


# ---------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------
def _refresh() -> None:
    """Drop cached results and jump the reference date to the newest day so new data shows immediately."""
    st.cache_data.clear()
    config.get_asof_date.cache_clear()
    st.session_state["reset_asof"] = True


def _file_block(label: str, key: str):
    """File uploader + sheet chooser; returns (raw DataFrame or None, signature string)."""
    up = st.file_uploader(label, type=["csv", "txt", "xlsx", "xls"], key=f"{key}_file")
    if up is None:
        return None, ""
    sheet = None
    if up.name.lower().endswith((".xlsx", ".xls", ".xlsm")):
        sheets = pd.ExcelFile(up).sheet_names
        if len(sheets) > 1:
            sheet = st.selectbox("Sheet", sheets, key=f"{key}_sheet")
    try:
        raw = read_table(up, sheet)
    except Exception as exc:  # noqa: BLE001
        st.error(f"Could not read the file: {exc}")
        return None, ""
    st.caption(f"{len(raw):,} rows, {len(raw.columns)} columns found. First rows of your file:")
    st.dataframe(raw.head(5), hide_index=True, use_container_width=True)
    return raw, f"{up.name}{up.size}{sheet}"


def render(store_id: int) -> None:
    if msg := st.session_state.pop("flash", None):
        st.success(msg)
    products = config.run_query("SELECT product_id, name, unit_price, shelf_life_days FROM products ORDER BY name")
    asof = config.get_asof_date(store_id)
    tab1, tab2, tab3, tab4 = st.tabs(["⬆️ Upload sales", "📦 Upload stock", "➕ Add one batch", "➖ Remove stock"])

    # ---- 1. sales upload (any columns) ----
    with tab1:
        st.write("Upload your sales as **CSV or Excel**. Your column names can be anything - "
                 "tell the app which column is which below (it guesses for you).")
        st.download_button("Download an example CSV", "sale_date,product,quantity\n2026-10-17,Full Cream Milk 500ml,2\n",
                           "sales_example.csv")
        raw, sig = _file_block("Sales file", "sales")
        if raw is not None:
            mapping = _mapping_ui(raw, SALES_FIELDS, f"sales_{sig}")
            c1, c2, c3 = st.columns(3)
            dayfirst = c1.checkbox("Dates are day-first (31/12/2026)", value=True, key="s_dayfirst")
            add_new = c2.checkbox("Add products that are not in my catalogue", value=True, key="s_addnew")
            replace = c3.checkbox("Replace my existing sales on these dates", value=False, key="s_replace",
                                  help="Tick this when re-uploading the same period, to avoid duplicates.")
            if not mapping["sale_date"] or not mapping["product"]:
                st.warning("Choose the **Date** and **Product** columns to continue.")
            else:
                clean, cnt = prepare_sales(raw, mapping, products, dayfirst, add_new)
                st.info(f"✅ {len(clean):,} of {len(raw):,} rows are ready to save"
                        + (f" · {cnt['rejected']:,} will be skipped" if cnt["rejected"] else ""))
                notes = []
                if cnt["bad_date"]:
                    notes.append(f"{cnt['bad_date']} row(s): date could not be read (try toggling day-first)")
                if cnt["bad_quantity"]:
                    notes.append(f"{cnt['bad_quantity']} row(s): quantity missing, zero or negative")
                if cnt["no_product"]:
                    notes.append(f"{cnt['no_product']} row(s): product name empty")
                if cnt["unknown_product"]:
                    notes.append(f"{cnt['unknown_product']} row(s): product not in catalogue "
                                 f"(e.g. {', '.join(cnt['unknown_names'])}) - tick 'Add products' to include them")
                if cnt.get("no_price_for_new"):
                    notes.append(f"{cnt['no_price_for_new']} row(s): new product but no price or amount column to price it")
                for n in notes:
                    st.warning(n)
                if cnt["new_products"]:
                    st.caption(f"{len(cnt['new_products'])} new product(s) will be added: "
                               + ", ".join(cnt["new_products"][:10]) + (" ..." if len(cnt["new_products"]) > 10 else ""))
                if len(clean) and st.button("Save sales to my store", type="primary"):
                    res = save_sales(store_id, clean, replace)
                    _refresh()
                    st.session_state["flash"] = (f"Saved {res['lines']:,} sales lines · {res['new_products']} new product(s) · "
                                                 f"{res['new_customers']} new customer(s). Dashboards now show the latest data.")
                    st.rerun()

    # ---- 2. stock upload ----
    with tab2:
        st.write("Upload current stock (one row per batch). Products must already exist in the catalogue "
                 "(upload sales first with 'Add products' ticked if they are new).")
        raw, sig = _file_block("Stock file", "stock")
        if raw is not None:
            mapping = _mapping_ui(raw, STOCK_FIELDS, f"stock_{sig}")
            dayfirst = st.checkbox("Dates are day-first (31/12/2026)", value=True, key="st_dayfirst")
            if not mapping["product"] or not mapping["quantity"]:
                st.warning("Choose the **Product** and **Quantity** columns to continue.")
            elif st.button("Save stock to my store", type="primary"):
                n, problems = save_stock(store_id, raw, mapping, products, dayfirst, asof)
                for p in problems:
                    st.warning(p)
                if n:
                    _refresh()
                    st.session_state["flash"] = f"Added {n} stock batch(es)."
                    st.rerun()

    # ---- 3. add one batch ----
    with tab3:
        with st.form("add_stock"):
            name = st.selectbox("Product", products["name"])
            qty = st.number_input("Quantity received", min_value=1, value=50, step=1)
            received = st.date_input("Received on", asof.date())
            shelf = int(products.loc[products["name"] == name, "shelf_life_days"].iloc[0])
            expiry = st.date_input("Expiry date", (asof + pd.Timedelta(days=shelf)).date(),
                                   help=f"Default = shelf life of {shelf} days")
            if st.form_submit_button("Add batch"):
                if expiry <= received:
                    st.error("Expiry date must be after the received date.")
                else:
                    pid = int(products.loc[products["name"] == name, "product_id"].iloc[0])
                    with config.get_engine().begin() as conn:
                        conn.execute(text(
                            "INSERT INTO inventory_batches (store_id, product_id, received_date, expiry_date, "
                            "initial_quantity, current_stock) VALUES (:s,:p,:r,:e,:q,:q)"),
                            {"s": store_id, "p": pid, "r": received, "e": expiry, "q": int(qty)})
                    _refresh()
                    st.session_state["flash"] = f"Added {int(qty)} × {name} (expires {expiry})."
                    st.rerun()

    # ---- 4. remove stock ----
    with tab4:
        b = config.run_query(
            "SELECT b.batch_id, p.name AS product, b.expiry_date, b.current_stock FROM inventory_batches b "
            "JOIN products p USING (product_id) WHERE b.store_id=:s AND b.current_stock>0 "
            "ORDER BY b.expiry_date", {"s": store_id})
        if b.empty:
            st.info("No stock on hand.")
        else:
            b["label"] = b.apply(lambda r: f"#{r.batch_id} · {r['product']} · exp {r.expiry_date} · {r.current_stock} left", axis=1)
            with st.form("remove_stock"):
                label = st.selectbox("Batch", b["label"])
                row = b[b["label"] == label].iloc[0]
                q = st.number_input("Units to remove", min_value=1, max_value=int(row["current_stock"]), value=1)
                st.selectbox("Reason", ["Damaged", "Expired / waste", "Returned to supplier", "Stock correction"])
                if st.form_submit_button("Remove"):
                    with config.get_engine().begin() as conn:
                        result = conn.execute(text(
                            "UPDATE inventory_batches SET current_stock = current_stock - :q "
                            "WHERE batch_id=:b AND store_id=:s AND current_stock >= :q"),
                            {"q": int(q), "b": int(row["batch_id"]), "s": store_id})
                    if result.rowcount != 1:
                        st.warning("Stock changed before it could be removed. Refresh the page and try again.")
                        return
                    _refresh()
                    st.session_state["flash"] = f"Removed {int(q)} unit(s) from batch #{int(row['batch_id'])}."
                    st.rerun()

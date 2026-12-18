# Smart Retail Sales Forecasting & Business Intelligence System

4th-year Data Science project for grocery stores (**10 products**, 6 months of mock data, **multi-store with login**).

| # | Module | File | Page |
|---|--------|------|------|
| 1 | Sales Analytics & Performance Dashboard | `modules/sales_analytics.py` | Sales Analytics |
| 2 | 7-day Demand Forecasting (XGBoost + Statsmodels Holt-Winters) | `modules/demand_forecasting.py` | Demand Forecast |
| 3 | Smart Inventory Reorder & Stock Alerts (forecast + safety stock) | `modules/inventory_alerts.py` | Inventory Alerts |
| 4 | Expiry Date & Waste Management (batch level, warning banners) | `modules/expiry_management.py` | Expiry & Waste |
| 5 | RFM Customer Segmentation (K-Means: Loyal / At-Risk / New) | `modules/rfm_segmentation.py` | Customer Segments |
| + | Data Entry (upload sales CSV, add / remove stock batches) | `modules/data_entry.py` | Data Entry |
| + | POS Billing (store-scoped checkout, FIFO stock deduction, receipts) | `views/billing.py` | Billing / Point of Sale |
| + | Admin Panel (developer only: users, stores, login audit log) | `modules/admin_panel.py` | Admin Panel |

## Folder structure
```
smart_retail/
├── app.py                      # Streamlit home page (streamlit run app.py)
├── config.py                   # DB connection (SQLAlchemy + mysql-connector), settings, run_query()
├── requirements.txt
├── .env.example                # copy to .env and set DB_PASSWORD
├── database/
│   ├── schema.sql              # MySQL tables, PK/FK/indexes/CHECKs + v_daily_sales view
│   ├── generate_data.py        # Faker + Pandas simulation -> CSV + MySQL
│   └── load_csv.py             # load a folder of CSVs (e.g. the test dataset) into MySQL
├── modules/                    # business logic (one file per module, each has render(store_id))
├── views/billing.py            # POS catalog, cart, checkout and printable receipt history
├── pages/                      # Streamlit multipage wrappers (1_..8_)
├── utils/auth.py               # password hashing, register, login, lockout, audit logging (no Streamlit)
├── utils/login_ui.py           # login / register forms, session, admin store selector
├── utils/helpers.py            # formatting, cached queries, page_setup() = login + store scope + expiry banner
├── data/raw/                   # generated CSVs (customers, products, inventory_batches, transactions)
├── data/processed/             # forecast, backtest scores, RFM segments (written by modules)
└── models/                     # saved XGBoost model (xgb_demand.joblib)
```

## Run it
```bash
pip install -r requirements.txt
cp .env.example .env            # then edit DB_PASSWORD (MySQL 8.0.16+ must be running)
python database/generate_data.py            # creates DB + tables + 3 demo stores + demo logins (--csv-only skips MySQL)
python config.py                            # connection check
streamlit run app.py
```
Optional: `python -m modules.demand_forecasting 1` and `python -m modules.rfm_segmentation 1` (1 = store_id) run those
modules from the terminal and save outputs to `data/processed/`.

## Multi-store login & backend login records
Every store has its own users, customers, stock and sales (`store_id` on every data table). A manager who logs in
sees **only their store**; the `admin` account (you, the developer) sees all stores and the Admin Panel.

| Demo account | Password | Sees |
|---|---|---|
| `admin` | `Admin@123` | all stores + Admin Panel (**change it!**) |
| `aurangabad_mgr`, `pune_mgr`, `nagpur_mgr` | `Store@123` | their own store only |

New store owners use the **Register new store** tab on the login screen (creates a store + manager account).
A new store starts empty: use **Data Entry** to upload sales and add stock.

Security: passwords are stored as salted PBKDF2 hashes; 5 wrong passwords lock a username for 15 minutes.

**Who logged in, and when** - table `login_audit` (one row per LOGIN_SUCCESS / LOGIN_FAILED / LOGOUT / REGISTER with time,
username, store, IP, browser). View it in the Admin Panel or query MySQL directly:
```sql
-- latest activity
SELECT event_time, event_type, username_attempted, store_id, ip_address, details
FROM login_audit ORDER BY event_time DESC LIMIT 50;
-- last login + total logins per user
SELECT u.username, s.store_name, u.last_login_at, u.login_count
FROM users u LEFT JOIN stores s USING (store_id) ORDER BY u.last_login_at DESC;
-- failed attempts today
SELECT username_attempted, COUNT(*) FROM login_audit
WHERE event_type='LOGIN_FAILED' AND DATE(event_time)=CURDATE() GROUP BY username_attempted;
```

## What the mock data contains
* 10 products: 5 perishables (milk, curd, bread, tomato, eggs) + 5 non-perishables (rice, sugar, oil, chips, cola)
* ~180 days of sales, varying daily foot traffic (weekday/weekend, month-start, festival days, growth, noise)
* 3 stores of different size, each with ~210-420 customers of distinct behaviours (loyal, regular, at-risk, new) + anonymous walk-ins
* batch-level inventory with FIFO selling, supplier lead times, reorders, expiry and stock-outs
* Change size with `--months 3` or `--days 30`, `--customers 500`, `--stores 2`, `--seed 7`, `--end-date 2026-09-30`.
* Load your own / the ready-made 1-month test dataset: `python database/load_csv.py --dir path/to/csv_folder`.

## Key formulas
* Safety stock = Z × σ(daily demand) × √lead time (Z = 1.65, ~95% service level)
* Reorder point = avg daily forecast × lead time + safety stock
* Order qty = (avg daily forecast × (lead time + 7)) + safety stock − sellable stock
* Expiry banners: red <= 2 days, amber <= 7 days (set in `config.py`). Switch them off with the sidebar checkbox, or remove
  them permanently by deleting the `if banner ...` lines in `page_setup` (`utils/helpers.py`).

## "View data as of" date (sidebar, every page)
Pick any past date and **every page re-draws using only sales before that date**: KPIs, top products, weekday chart,
category donut, forecast (shows what really sold afterwards in green), reorder plan, expiry banners and RFM segments.
Stock on past dates is rebuilt from sales. After you upload new data the date jumps to the newest day automatically.

## Loading YOUR data (Data Entry page)
* **Upload sales**: CSV or Excel, any column names. The app guesses which column is Date / Product / Quantity (and optional
  Unit price, Line amount, Bill no., Customer, Category) and lets you change each mapping. Tick *day-first* for dd/mm/yyyy
  dates, *Add products not in my catalogue* to create new products, and *Replace my existing sales on these dates* when
  re-uploading. Customers (name or phone) are created automatically so segmentation works.
* **Upload stock**: product + quantity (+ expiry date, optional) per batch; or add / remove single batches by hand.
* Minimum for forecasting: 28 days of sales before the chosen date.
* Customer segmentation labels profiles as **Unclassified** rather than failing when there are not enough distinct purchasing patterns.

## POS Billing
The **Billing / Point of Sale** page is scoped to the store chosen in the sidebar (managers are restricted to their
own store). Select an active store user as cashier, optionally select or register a customer, and check out with
Cash, UPI, or Card. Cart discount is in rupees; tax defaults to 0% until the store sets its applicable rate. Checkout
locks and deducts unexpired inventory batches in earliest-expiry order, and rolls back the bill and stock changes
together if any item is unavailable. Bill history includes downloadable, printable HTML receipts.

Note: the dashboards treat "today" as the day after the last sale in the database, so they stay
consistent even if you open them days after generating the data.

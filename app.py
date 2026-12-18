"""Streamlit home page (login required).   Run:  streamlit run app.py"""
import pandas as pd
import streamlit as st

import config
from modules import demand_forecasting, inventory_alerts, sales_analytics
from utils.helpers import fmt_inr, page_setup, reference_date

store_id = page_setup(f"{config.STORE_NAME} - BI & Forecasting System")

asof = reference_date(store_id)
st.caption(f"Viewing data as of **{asof:%d %b %Y}** (change in sidebar) · {config.FORECAST_HORIZON_DAYS}-day forecast horizon")

df = sales_analytics.load_sales(str((asof - pd.Timedelta(days=30)).date()), str((asof - pd.Timedelta(days=1)).date()), store_id)
if df.empty:
    st.info("Welcome! No sales are recorded for your store yet. Go to **Data Entry** to add your stock "
            "and upload your sales history - the dashboards fill in automatically.")
    st.stop()

k = sales_analytics.kpis(df)
c = st.columns(4)
c[0].metric("Revenue (last 30 days)", fmt_inr(k["revenue"]))
c[1].metric("Gross profit", fmt_inr(k["profit"]), f"{k['margin_pct']:.1f}% margin")
c[2].metric("Bills", f"{k['bills']:,}")
c[3].metric("Avg basket", fmt_inr(k["avg_basket"]))

if demand_forecasting.history_days(store_id, asof) >= demand_forecasting.MIN_HISTORY_DAYS:
    plan = inventory_alerts.build_plan(store_id, asof)
    urgent = plan[plan["status"].isin(["CRITICAL", "REORDER"])]
    if len(urgent):
        st.subheader("Needs attention today")
        st.dataframe(urgent[["product", "stock", "reorder_point", "status", "order_qty"]],
                     use_container_width=True, hide_index=True)

st.markdown("""
### Modules
| Page | What it does |
|---|---|
| 📊 Sales Analytics | KPIs, daily trend, top products, weekday pattern |
| 📈 Demand Forecast | 7-day forecast per product (XGBoost vs Holt-Winters) |
| 📦 Inventory Alerts | Stock vs forecast + safety stock → reorder quantities |
| ⏰ Expiry & Waste | Batch-level expiry warnings and waste analysis |
| 👥 Customer Segments | RFM clustering → Loyal / At-Risk / New |
| ✍️ Data Entry | Upload sales, add stock batches, remove / write off stock |
| 🧾 Billing / POS | Store-scoped checkout, FIFO stock deduction and printable bills |
| 🛡️ Admin Panel | (developer only) users, stores and the login audit log |
""")

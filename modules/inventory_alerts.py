"""
Module 3 - Smart Inventory Reorder & Stock Alerts.

For each product we compare the stock that can still be SOLD (non-expired batches)
with the forecast demand from Module 2:

    avg_daily      = forecast units over next 7 days / 7
    safety_stock   = Z * sigma_daily * sqrt(lead_time)         (Z=1.65 -> ~95% service)
    reorder_point  = avg_daily * lead_time + safety_stock
    order_up_to    = avg_daily * (lead_time + 7) + safety_stock   (cover lead time + 1 week)
    order_qty      = max(0, order_up_to - stock)     (perishables capped by shelf life)

Status: CRITICAL (stock-out before delivery) > REORDER (at/below reorder point)
        > OVERSTOCK (> 3 weeks cover) > OK
"""
from __future__ import annotations

import math

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import config
from modules import demand_forecasting, expiry_management
from utils.helpers import fmt_inr, reference_date

STATUS_ORDER = {"CRITICAL": 0, "REORDER": 1, "OVERSTOCK": 2, "OK": 3}


def current_stock(store_id: int, asof: pd.Timestamp) -> pd.DataFrame:
    """Sellable stock per product (this store) on `asof` = units in batches that have not expired yet."""
    batches = expiry_management.load_batches(store_id, asof)
    live = batches[(batches["expiry_date"] > asof) & (batches["current_stock"] > 0)]
    stock = live.groupby("product_id")["current_stock"].sum()
    prods = config.run_query(
        "SELECT product_id, name AS product, category, cost_price, lead_time_days, shelf_life_days, is_perishable "
        "FROM products WHERE product_id IN (SELECT product_id FROM transactions WHERE store_id = :s "
        "UNION SELECT product_id FROM inventory_batches WHERE store_id = :s)", {"s": store_id})
    prods["stock"] = prods["product_id"].map(stock).fillna(0).astype(float)
    return prods


def demand_volatility(store_id: int, asof, days: int = 28) -> pd.DataFrame:
    """Std-dev of daily units over the last `days` days before `asof` (drives safety stock)."""
    d = demand_forecasting.load_daily_demand(store_id, asof)
    recent = d[d["date"] > d["date"].max() - pd.Timedelta(days=days)]
    return recent.groupby("product_id")["units"].std().rename("sigma_daily").reset_index()


def build_plan(store_id: int, asof: pd.Timestamp, forecast: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per product with reorder point, safety stock, status and order qty."""
    fc = demand_forecasting.forecast_all(store_id, asof) if forecast is None else forecast
    f7 = fc.groupby("product_id")["forecast_units"].sum().rename("forecast_7d").reset_index()
    df = current_stock(store_id, asof).merge(f7, on="product_id").merge(demand_volatility(store_id, asof), on="product_id")

    df["avg_daily"] = df["forecast_7d"] / config.FORECAST_HORIZON_DAYS
    df["safety_stock"] = (config.SERVICE_LEVEL_Z * df["sigma_daily"] * df["lead_time_days"].pow(0.5)).apply(math.ceil)
    df["reorder_point"] = (df["avg_daily"] * df["lead_time_days"] + df["safety_stock"]).apply(math.ceil)
    df["order_up_to"] = df["avg_daily"] * (df["lead_time_days"] + config.FORECAST_HORIZON_DAYS) + df["safety_stock"]
    # perishables: never buy more than we can sell before it expires (80% of shelf life)
    cap = df["avg_daily"] * df["shelf_life_days"] * 0.8 + df["safety_stock"]
    df["order_up_to"] = df["order_up_to"].where(df["is_perishable"] == 0, df[["order_up_to"]].assign(c=cap).min(axis=1))
    df["order_qty"] = (df["order_up_to"] - df["stock"]).clip(lower=0).apply(math.ceil)
    df["days_of_cover"] = (df["stock"] / df["avg_daily"].clip(lower=0.1)).round(1)
    df["order_cost"] = df["order_qty"] * df["cost_price"]

    def status(r):
        if r["stock"] < r["avg_daily"] * r["lead_time_days"]:
            return "CRITICAL"
        if r["stock"] <= r["reorder_point"]:
            return "REORDER"
        if r["days_of_cover"] > 21 and r["is_perishable"] == 0:
            return "OVERSTOCK"
        return "OK"

    df["status"] = df.apply(status, axis=1)
    df.loc[df["status"].isin(["OK", "OVERSTOCK"]), "order_qty"] = 0
    df["order_cost"] = df["order_qty"] * df["cost_price"]
    cols = ["product", "category", "stock", "avg_daily", "forecast_7d", "lead_time_days", "safety_stock",
            "reorder_point", "days_of_cover", "status", "order_qty", "order_cost"]
    return df.sort_values("status", key=lambda s: s.map(STATUS_ORDER))[cols].reset_index(drop=True)


def render(store_id: int) -> None:
    asof = reference_date(store_id)
    if demand_forecasting.history_days(store_id, asof) < demand_forecasting.MIN_HISTORY_DAYS:
        st.info("Reorder planning needs the demand forecast, which needs at least "
                f"{demand_forecasting.MIN_HISTORY_DAYS} days of sales before the reference date. "
                "Move the date forward or upload history on the **Data Entry** page.")
        return
    st.caption(f"Stock and forecast as of **{asof:%d %b %Y}**")
    plan = build_plan(store_id, asof)
    crit, reord = plan[plan["status"] == "CRITICAL"], plan[plan["status"] == "REORDER"]

    if len(crit):
        st.error("🚨 **Stock-out risk before next delivery:** " + ", ".join(crit["product"]))
    if len(reord):
        st.warning("⚠️ **Reorder now:** " + ", ".join(reord["product"]))
    if plan["status"].isin(["CRITICAL", "REORDER"]).sum() == 0:
        st.success("✅ All products are above their reorder point.")

    to_order = plan[plan["order_qty"] > 0]
    c = st.columns(3)
    c[0].metric("Products to reorder", len(to_order))
    c[1].metric("Units to order", f"{int(to_order['order_qty'].sum()):,}")
    c[2].metric("Estimated purchase cost", fmt_inr(to_order["order_cost"].sum()))

    colors = {"CRITICAL": "#d62728", "REORDER": "#ff7f0e", "OVERSTOCK": "#1f77b4", "OK": "#2ca02c"}
    fig = go.Figure()
    fig.add_bar(x=plan["product"], y=plan["stock"], name="Stock on hand", marker_color=[colors[s] for s in plan["status"]])
    fig.add_scatter(x=plan["product"], y=plan["reorder_point"], name="Reorder point", mode="markers",
                    marker=dict(symbol="line-ew-open", size=22, line=dict(width=3, color="black")))
    fig.update_layout(title="Stock vs reorder point (bar colour = status)", yaxis_title="Units")
    st.plotly_chart(fig, use_container_width=True)

    st.subheader("Reorder plan")
    st.dataframe(plan.style.format({"avg_daily": "{:.1f}", "forecast_7d": "{:.0f}", "order_cost": "{:,.0f}"}),
                 use_container_width=True, hide_index=True)
    st.download_button("Download purchase list (CSV)", to_order.to_csv(index=False), "purchase_list.csv")
    st.caption("Safety stock = 1.65 × daily demand σ × √lead-time. Reorder point = demand during lead time + "
               "safety stock. Order quantity brings stock up to lead time + 7 days of forecast demand.")

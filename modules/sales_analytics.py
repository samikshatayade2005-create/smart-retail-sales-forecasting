"""
Module 1 - Sales Analytics & Performance Dashboard.

Pure-pandas query functions (testable without Streamlit) + a `render()` page.
All numbers come straight from MySQL via config.run_query / helpers.cached_query.
"""
from __future__ import annotations

import pandas as pd
import plotly.express as px
import streamlit as st

import config
from utils.helpers import cached_query, fmt_inr, reference_date


# ---------------------------------------------------------------------
# Data functions
# ---------------------------------------------------------------------
def load_sales(start: str, end: str, store_id: int) -> pd.DataFrame:
    """Transaction lines of ONE store joined with product info for a date range."""
    sql = """
        SELECT t.sale_date, t.bill_id, t.product_id, p.name AS product, p.category,
               t.quantity, t.total_amount, t.quantity * p.cost_price AS cost,
               t.customer_id
        FROM transactions t JOIN products p USING (product_id)
        WHERE t.store_id = :sid AND t.sale_date BETWEEN :s AND :e
    """
    return config.run_query(sql, {"sid": store_id, "s": start, "e": end}, parse_dates=["sale_date"])


def kpis(df: pd.DataFrame) -> dict:
    """Headline metrics for a slice of sales."""
    revenue = df["total_amount"].sum()
    profit = revenue - df["cost"].sum()
    bills = df["bill_id"].nunique()
    return {
        "revenue": revenue,
        "profit": profit,
        "margin_pct": 100 * profit / revenue if revenue else 0.0,
        "bills": bills,
        "units": int(df["quantity"].sum()),
        "avg_basket": revenue / bills if bills else 0.0,
        "member_share": 100 * df["customer_id"].notna().mean() if len(df) else 0.0,
    }


def daily_trend(df: pd.DataFrame) -> pd.DataFrame:
    """Revenue / bills per day + 7-day moving average."""
    d = df.groupby("sale_date").agg(revenue=("total_amount", "sum"), bills=("bill_id", "nunique")).reset_index()
    d["revenue_ma7"] = d["revenue"].rolling(7, min_periods=1).mean()
    return d


def top_products(df: pd.DataFrame, by: str = "revenue", n: int = 10) -> pd.DataFrame:
    g = df.groupby(["product", "category"]).agg(
        revenue=("total_amount", "sum"), units=("quantity", "sum"), cost=("cost", "sum")).reset_index()
    g["profit"] = g["revenue"] - g["cost"]
    return g.sort_values(by, ascending=False).head(n)


def weekday_pattern(df: pd.DataFrame) -> pd.DataFrame:
    """Average daily revenue per weekday (shows the weekend peak)."""
    d = df.groupby("sale_date")["total_amount"].sum().reset_index()
    d["weekday"] = d["sale_date"].dt.day_name()
    order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    out = d.groupby("weekday")["total_amount"].mean().reindex(order).reset_index()
    return out.rename(columns={"total_amount": "avg_revenue"})


# ---------------------------------------------------------------------
# Streamlit page
# ---------------------------------------------------------------------
def render(store_id: int) -> None:
    bounds = cached_query("SELECT MIN(sale_date) lo, MAX(sale_date) hi FROM transactions WHERE store_id = :sid",
                          (("sid", store_id),), parse_dates=("lo", "hi")).iloc[0]
    if pd.isna(bounds["lo"]):
        st.info("No sales recorded for this store yet. Add them on the **Data Entry** page.")
        return
    asof = reference_date(store_id)
    lo, hi = bounds["lo"].date(), min(bounds["hi"], asof - pd.Timedelta(days=1)).date()   # only sales BEFORE the reference date
    if hi < lo:
        st.info("No sales before the chosen reference date. Move it forward in the sidebar.")
        return
    st.caption(f"Showing sales up to **{hi:%d %b %Y}** (reference date {asof:%d %b %Y} - change it in the sidebar)")

    with st.sidebar:
        st.subheader("Filters")
        rng = st.date_input("Date range", (lo, hi), min_value=lo, max_value=hi)
        cats = cached_query("SELECT DISTINCT category FROM products ORDER BY 1")["category"].tolist()
        chosen = st.multiselect("Category", cats, default=cats)

    if not isinstance(rng, tuple) or len(rng) != 2:
        st.info("Pick an end date to continue.")
        return
    df = load_sales(str(rng[0]), str(rng[1]), store_id)
    df = df[df["category"].isin(chosen)]
    if df.empty:
        st.warning("No sales for this selection.")
        return

    k = kpis(df)
    c = st.columns(5)
    c[0].metric("Revenue", fmt_inr(k["revenue"]))
    c[1].metric("Gross profit", fmt_inr(k["profit"]), f"{k['margin_pct']:.1f}% margin")
    c[2].metric("Bills", f"{k['bills']:,}")
    c[3].metric("Avg basket", fmt_inr(k["avg_basket"]))
    c[4].metric("Loyalty-ID share", f"{k['member_share']:.0f}%")

    trend = daily_trend(df)
    fig = px.line(trend, x="sale_date", y=["revenue", "revenue_ma7"], title="Daily revenue (with 7-day average)",
                  labels={"value": "Revenue", "sale_date": "", "variable": ""})
    st.plotly_chart(fig, use_container_width=True)

    left, right = st.columns(2)
    with left:
        by = st.radio("Rank products by", ["revenue", "units", "profit"], horizontal=True)
        tp = top_products(df, by)
        st.plotly_chart(px.bar(tp, x=by, y="product", orientation="h", color="category",
                               title=f"Top products by {by}").update_yaxes(autorange="reversed"),
                        use_container_width=True)
    with right:
        st.plotly_chart(px.bar(weekday_pattern(df), x="weekday", y="avg_revenue",
                               title="Average revenue by weekday"), use_container_width=True)

    cat = df.groupby("category")["total_amount"].sum().reset_index()
    st.plotly_chart(px.pie(cat, names="category", values="total_amount", hole=0.45,
                           title="Revenue share by category"), use_container_width=True)
    with st.expander("Product performance table"):
        st.dataframe(top_products(df, "revenue", 50), use_container_width=True, hide_index=True)

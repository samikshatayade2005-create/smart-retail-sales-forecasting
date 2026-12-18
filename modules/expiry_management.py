"""
Module 4 - Expiry Date & Waste Management (batch level).

Uses inventory_batches (one row per received batch) so each batch carries its own expiry
date. Sales are deducted FIFO (earliest expiry first), so old stock is sold first.
"""
from __future__ import annotations

import pandas as pd
import plotly.express as px
import streamlit as st

import config
from utils.helpers import fmt_inr, reference_date


def get_reference_date(store_id: int) -> pd.Timestamp:
    """The sidebar "view data as of" date (see utils.helpers.reference_date)."""
    return reference_date(store_id)


def stock_as_of(batches: pd.DataFrame, store_id: int, asof: pd.Timestamp) -> pd.Series:
    """
    Rebuild how many units each batch still held on `asof` by replaying the store's sales day by day
    (oldest expiry sold first, expired batches no longer sellable) - the same rule the stock follows.
    Returns a Series indexed by batch_id.
    """
    sales = config.run_query(
        "SELECT sale_date, product_id, SUM(quantity) AS q FROM transactions "
        "WHERE store_id=:s AND sale_date < :d GROUP BY sale_date, product_id ORDER BY sale_date",
        {"s": store_id, "d": asof.strftime("%Y-%m-%d")}, parse_dates=["sale_date"])
    stock = batches.set_index("batch_id")["initial_quantity"].astype(float).copy()
    for pid, bs in batches.groupby("product_id"):
        bs = bs.sort_values(["expiry_date", "batch_id"])
        for day, qty in sales[sales["product_id"] == pid][["sale_date", "q"]].itertuples(index=False):
            remaining = float(qty)
            for b in bs.itertuples():
                if remaining <= 0:
                    break
                if b.received_date <= day < b.expiry_date and stock[b.batch_id] > 0:
                    take = min(stock[b.batch_id], remaining)
                    stock[b.batch_id] -= take
                    remaining -= take
    return stock


def load_batches(store_id: int, asof: pd.Timestamp | None = None) -> pd.DataFrame:
    """Batches of ONE store as they stood on `asof` (default: the sidebar reference date),
    with product info, days-to-expiry and a status label."""
    sql = """
        SELECT b.batch_id, p.product_id, p.name AS product, p.category, p.cost_price, p.unit_price,
               b.received_date, b.expiry_date, b.initial_quantity, b.current_stock
        FROM inventory_batches b JOIN products p USING (product_id)
        WHERE b.store_id = :sid
    """
    df = config.run_query(sql, {"sid": store_id}, parse_dates=["received_date", "expiry_date"])
    asof = pd.Timestamp(asof) if asof is not None else get_reference_date(store_id)
    df = df[df["received_date"] <= asof].copy()              # batches not delivered yet do not exist
    if asof < config.get_asof_date(store_id) and not df.empty:   # looking at the past: rebuild old stock
        df["current_stock"] = stock_as_of(df, store_id, asof).reindex(df["batch_id"]).round().astype(int).to_numpy()
    df.attrs["asof"] = asof.strftime("%Y-%m-%d")
    df["days_left"] = (df["expiry_date"] - asof).dt.days
    df["value_at_cost"] = df["current_stock"] * df["cost_price"]

    def label(d):
        if d <= 0:
            return "Expired"
        if d <= config.EXPIRY_CRITICAL_DAYS:
            return "Critical"
        if d <= config.EXPIRY_WARNING_DAYS:
            return "Warning"
        return "OK"

    df["status"] = df["days_left"].apply(label)
    return df


def at_risk(df: pd.DataFrame) -> pd.DataFrame:
    """Batches that still hold stock and are Expired / Critical / Warning."""
    return df[(df["current_stock"] > 0) & (df["status"] != "OK")].sort_values("days_left")


def suggested_discount(days_left: int) -> str:
    """Simple mark-down rule to clear stock before it expires."""
    if days_left <= 0:
        return "Remove from shelf / write off"
    if days_left <= config.EXPIRY_CRITICAL_DAYS:
        return "30% off today"
    return "10-15% off / place at front"


def render_banner(store_id: int) -> None:
    """Warning banners (top of every page; can be switched off in the sidebar)."""
    df = load_batches(store_id)
    live = df[(df["current_stock"] > 0)]
    crit = live[live["status"] == "Critical"]
    warn = live[live["status"] == "Warning"]
    when = f" (as of {pd.Timestamp(df.attrs['asof']):%d %b})" if "asof" in df.attrs else ""
    if len(crit):
        st.error(f"⏰ **{int(crit['current_stock'].sum())} units in {len(crit)} batch(es) expire within "
                 f"{config.EXPIRY_CRITICAL_DAYS} days{when}:** " + ", ".join(sorted(crit["product"].unique())))
    if len(warn):
        st.warning(f"📅 {int(warn['current_stock'].sum())} units in {len(warn)} batch(es) expire within "
                   f"{config.EXPIRY_WARNING_DAYS} days: " + ", ".join(sorted(warn["product"].unique())))


def render(store_id: int) -> None:
    df = load_batches(store_id)
    if df.empty:
        st.info("No stock batches recorded for this store as of this date. Add stock on the **Data Entry** page "
                "or choose a later reference date in the sidebar.")
        return
    st.caption(f"Situation as of **{pd.Timestamp(df.attrs['asof']):%d %b %Y}** (change it in the sidebar)")
    live = df[df["current_stock"] > 0]
    risk = at_risk(df)
    expired = df[(df["status"] == "Expired") & (df["current_stock"] > 0)]

    c = st.columns(4)
    c[0].metric("Active batches", int(((live["status"] != "Expired")).sum()))
    c[1].metric("Expiring ≤ 7 days", int(live["status"].isin(["Critical", "Warning"]).sum()))
    c[2].metric("Value at risk (cost)", fmt_inr(live[live["status"].isin(["Critical", "Warning"])]["value_at_cost"].sum()))
    c[3].metric("Waste to date (cost)", fmt_inr(expired["value_at_cost"].sum()), help="Unsold units of batches already expired")

    st.subheader("Near-expiry batches (act now)")
    soon = risk[risk["status"].isin(["Critical", "Warning"])].copy()
    if soon.empty:
        st.success("No batches expiring within the next week.")
    else:
        soon["action"] = soon["days_left"].apply(suggested_discount)
        st.dataframe(soon[["batch_id", "product", "expiry_date", "days_left", "current_stock",
                           "value_at_cost", "status", "action"]], use_container_width=True, hide_index=True)

    st.subheader("Waste analysis (expired, unsold stock)")
    if expired.empty:
        st.info("No expired stock recorded.")
    else:
        left, right = st.columns(2)
        by_p = expired.groupby("product")[["current_stock", "value_at_cost"]].sum().reset_index()
        left.plotly_chart(px.bar(by_p.sort_values("value_at_cost"), x="value_at_cost", y="product", orientation="h",
                                 title="Waste value by product (cost)"), use_container_width=True)
        monthly = expired.assign(month=expired["expiry_date"].dt.to_period("M").astype(str)) \
            .groupby("month")["value_at_cost"].sum().reset_index()
        right.plotly_chart(px.bar(monthly, x="month", y="value_at_cost", title="Waste value by month"),
                           use_container_width=True)
        top = by_p.sort_values("value_at_cost", ascending=False).iloc[0]
        st.info(f"💡 **{top['product']}** causes the most waste ({fmt_inr(top['value_at_cost'])}). "
                "Order smaller, more frequent batches using the forecast from the Demand Forecast page.")

    st.subheader("Stock by days-to-expiry")
    st.plotly_chart(px.histogram(live[live["days_left"] > 0], x="days_left", y="current_stock", color="product",
                                 nbins=20, title="Units on shelf by days left"), use_container_width=True)
    with st.expander("All batches"):
        st.dataframe(df.sort_values("expiry_date"), use_container_width=True, hide_index=True)

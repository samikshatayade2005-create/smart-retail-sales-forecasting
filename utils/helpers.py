"""Shared helpers: formatting, Streamlit page setup (login + store scope), cached DB reads."""
import pandas as pd
import streamlit as st

import config
from utils import login_ui


def fmt_inr(x: float) -> str:
    """Format a number as Indian rupees, e.g. 123456 -> ₹123,456."""
    return f"{config.CURRENCY}{x:,.0f}"


@st.cache_data(ttl=300, show_spinner=False)
def cached_query(sql: str, params: tuple = (), parse_dates: tuple = ()) -> pd.DataFrame:
    """st.cache_data wrapper around config.run_query (params passed as tuple of (key, value))."""
    return config.run_query(sql, dict(params) or None, parse_dates=list(parse_dates) or None)


def _db_check() -> None:
    if not config.test_connection():
        st.error("Cannot reach MySQL. Check `.env` and run `python database/generate_data.py` first.")
        st.stop()


def reference_date(store_id: int) -> pd.Timestamp:
    """
    The "view data as of" date chosen in the sidebar (default = day after the store's last sale).
    EVERY page uses only sales BEFORE this date, so moving it back in time re-draws all charts.
    """
    latest = config.get_asof_date(store_id)
    picked = st.session_state.get(f"asof_{store_id}")
    return min(pd.Timestamp(picked), latest) if picked else latest


def date_controls(store_id: int) -> None:
    """Sidebar: reference date picker + expiry-banner switch (shown on every store page)."""
    latest = config.get_asof_date(store_id).date()
    if st.session_state.pop("reset_asof", False):               # set after new data was uploaded
        st.session_state.pop(f"asof_{store_id}", None)
    first = config.run_query("SELECT MIN(sale_date) d FROM transactions WHERE store_id=:s", {"s": store_id}).iloc[0, 0]
    first = pd.Timestamp(first).date() if pd.notna(first) else latest - pd.Timedelta(days=30)
    lowest = min(first + pd.Timedelta(days=1), latest)
    with st.sidebar:
        st.markdown("**📅 View data as of**")
        st.date_input("Reference date", value=latest, min_value=lowest, max_value=latest, key=f"asof_{store_id}",
                      help="All pages show the situation as if today were this date (only earlier sales are used). "
                           "Default = the day after the last recorded sale.")
        st.checkbox("Show expiry banners", value=True, key="show_expiry")
        st.divider()


def page_setup(title: str, icon: str = "🛒", banner: bool = True) -> int:
    """
    Common start of every store page: page config -> DB check -> LOGIN -> sidebar account ->
    title -> expiry banner. Returns the store_id the page must filter all queries by.
    """
    st.set_page_config(page_title=f"{title} | {config.STORE_NAME}", page_icon=icon, layout="wide")
    _db_check()
    user = login_ui.require_login()
    store_id, store_name = login_ui.sidebar_account(user)
    if store_id is None:
        st.info("No store selected.")
        st.stop()
    st.title(f"{icon} {title}")
    st.caption(f"🏬 {store_name}")
    date_controls(store_id)                                   # reference date + banner switch
    if banner and st.session_state.get("show_expiry", True):
        from modules import expiry_management  # local import avoids a circular import
        expiry_management.render_banner(store_id)
    return store_id


def admin_page_setup(title: str, icon: str = "🛡️") -> dict:
    """Same as page_setup but only for the developer/admin account (no store scoping)."""
    st.set_page_config(page_title=f"{title} | {config.STORE_NAME}", page_icon=icon, layout="wide")
    _db_check()
    user = login_ui.require_login()
    login_ui.sidebar_account(user, pick_store=False)
    if user["role"] != "admin":
        st.error("⛔ This page is only for the system administrator.")
        st.stop()
    st.title(f"{icon} {title}")
    return user

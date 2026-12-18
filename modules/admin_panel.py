"""
Developer / admin panel: WHO logged in, WHEN, from WHERE, plus users and stores overview.
Only reachable by role='admin' (enforced in utils.helpers.admin_page_setup).
"""
from __future__ import annotations

import pandas as pd
import plotly.express as px
import streamlit as st
from sqlalchemy import text

import config
from utils import auth


def load_audit(days: int) -> pd.DataFrame:
    sql = """
        SELECT a.audit_id, a.event_time, a.event_type, a.username_attempted AS username,
               COALESCE(s.store_name, '-') AS store, a.ip_address, a.details, a.user_agent
        FROM login_audit a LEFT JOIN stores s ON s.store_id = a.store_id
        WHERE a.event_time >= DATE_SUB(NOW(), INTERVAL :d DAY)
        ORDER BY a.event_time DESC
    """
    return config.run_query(sql, {"d": days}, parse_dates=["event_time"])


def load_users() -> pd.DataFrame:
    return config.run_query("""
        SELECT u.user_id, u.username, u.full_name, u.email, u.role, COALESCE(s.store_name, '(all stores)') AS store,
               u.is_active, u.created_at, u.last_login_at, u.login_count
        FROM users u LEFT JOIN stores s ON s.store_id = u.store_id ORDER BY u.created_at""")


def load_store_summary() -> pd.DataFrame:
    return config.run_query("""
        SELECT s.store_id, s.store_name, s.city, s.created_at,
               (SELECT COUNT(*) FROM users u WHERE u.store_id = s.store_id) AS users,
               (SELECT COUNT(*) FROM customers c WHERE c.store_id = s.store_id) AS customers,
               (SELECT COALESCE(SUM(total_amount), 0) FROM transactions t WHERE t.store_id = s.store_id) AS revenue,
               (SELECT MAX(sale_date) FROM transactions t WHERE t.store_id = s.store_id) AS last_sale,
               (SELECT MAX(last_login_at) FROM users u WHERE u.store_id = s.store_id) AS last_login
        FROM stores s ORDER BY s.store_id""")


def render() -> None:
    t_audit, t_users, t_stores = st.tabs(["🔐 Login audit log", "👤 Users", "🏬 Stores"])

    with t_audit:
        days = st.slider("Show last N days", 1, 180, 30)
        a = load_audit(days)
        if a.empty:
            st.info("No login activity in this period.")
        else:
            today = a[a["event_time"].dt.date == pd.Timestamp.now().date()]
            c = st.columns(4)
            c[0].metric("Successful logins today", int((today["event_type"] == "LOGIN_SUCCESS").sum()))
            c[1].metric("Failed attempts today", int((today["event_type"] == "LOGIN_FAILED").sum()))
            c[2].metric("Active users (period)", a.loc[a["event_type"] == "LOGIN_SUCCESS", "username"].nunique())
            c[3].metric("Events (period)", len(a))

            f1, f2, f3 = st.columns(3)
            ev = f1.multiselect("Event", sorted(a["event_type"].unique()), default=sorted(a["event_type"].unique()))
            stores = f2.multiselect("Store", sorted(a["store"].unique()), default=sorted(a["store"].unique()))
            who = f3.text_input("Username contains")
            v = a[a["event_type"].isin(ev) & a["store"].isin(stores)]
            if who:
                v = v[v["username"].str.contains(who, case=False, na=False)]

            daily = v.assign(day=v["event_time"].dt.date).groupby(["day", "event_type"]).size().reset_index(name="n")
            st.plotly_chart(px.bar(daily, x="day", y="n", color="event_type", title="Login activity per day"),
                            use_container_width=True)
            st.dataframe(v.drop(columns=["audit_id"]), use_container_width=True, hide_index=True)
            st.download_button("Download audit log (CSV)", v.to_csv(index=False), "login_audit.csv")

            failed = v[v["event_type"] == "LOGIN_FAILED"].groupby("username").size().sort_values(ascending=False)
            if len(failed):
                st.subheader("Failed attempts by username")
                st.dataframe(failed.rename("failed attempts"), use_container_width=True)

    with t_users:
        u = load_users()
        st.dataframe(u, use_container_width=True, hide_index=True)
        st.subheader("Manage an account")
        pick = st.selectbox("User", u["username"])
        row = u[u["username"] == pick].iloc[0]
        c1, c2 = st.columns(2)
        with c1:
            label = "Disable account" if row["is_active"] else "Enable account"
            if st.button(label):
                with config.get_engine().begin() as conn:
                    conn.execute(text("UPDATE users SET is_active = :a WHERE user_id = :i"),
                                 {"a": 0 if row["is_active"] else 1, "i": int(row["user_id"])})
                st.success("Updated."); st.rerun()
        with c2:
            with st.form("reset_pw"):
                pw = st.text_input("New password", type="password")
                if st.form_submit_button("Reset password"):
                    err = auth.validate_new_account(pick, pw)
                    if err:
                        st.error(err)
                    else:
                        with config.get_engine().begin() as conn:
                            conn.execute(text("UPDATE users SET password_hash=:h WHERE user_id=:i"),
                                         {"h": auth.hash_password(pw), "i": int(row["user_id"])})
                        st.success("Password reset.")

    with t_stores:
        st.dataframe(load_store_summary(), use_container_width=True, hide_index=True)

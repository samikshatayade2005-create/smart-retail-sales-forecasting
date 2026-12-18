"""Streamlit side of authentication: login / register forms, session handling, store selector."""
from __future__ import annotations

import streamlit as st

import config
from utils import auth


def client_info() -> tuple[str | None, str | None]:
    """Best-effort (ip, user_agent) for the audit log. Works behind proxies via X-Forwarded-For."""
    ip = ua = None
    try:
        headers = st.context.headers
        ua = headers.get("User-Agent")
        ua = str(ua) if ua else None
        fwd = headers.get("X-Forwarded-For")
        ip = fwd.split(",")[0].strip() if fwd else getattr(st.context, "ip_address", None)
        ip = str(ip) if ip else None
    except Exception:  # noqa: BLE001 - older Streamlit / no context
        pass
    return ip, ua


def _login_form() -> None:
    with st.form("login_form"):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        if st.form_submit_button("Log in", type="primary"):
            ip, ua = client_info()
            user, err = auth.authenticate(username, password, ip, ua)
            if user:
                st.session_state["user"] = user
                st.rerun()
            st.error(err)


def _register_form() -> None:
    st.caption("Register your store. You become its manager and see only your own store's data.")
    with st.form("register_form"):
        store = st.text_input("Store name")
        city = st.text_input("City")
        name = st.text_input("Your full name")
        email = st.text_input("Email")
        username = st.text_input("Choose a username")
        pw1 = st.text_input("Password (min 8 chars, letters + numbers)", type="password")
        pw2 = st.text_input("Confirm password", type="password")
        if st.form_submit_button("Create account"):
            if pw1 != pw2:
                st.error("Passwords do not match.")
            else:
                ip, ua = client_info()
                ok, msg = auth.register_store(store, city, name, email, username.strip(), pw1, ip, ua)
                (st.success if ok else st.error)(msg)


def require_login() -> dict:
    """Return the logged-in user, or show the login/register screen and stop the page."""
    user = st.session_state.get("user")
    if user:
        return user
    st.title(f"🛒 {config.STORE_NAME}")
    st.subheader("Sign in to your store dashboard")
    tab_login, tab_reg = st.tabs(["Log in", "Register new store"])
    with tab_login:
        _login_form()
    with tab_reg:
        _register_form()
    st.stop()


def sidebar_account(user: dict, pick_store: bool = True) -> tuple[int | None, str | None]:
    """Sidebar: who is logged in + logout. Admins also choose which store to view."""
    store_id, store_name = user["store_id"], user["store_name"]
    with st.sidebar:
        st.markdown(f"**{user['full_name']}**  \n`{user['username']}` · {user['role']}")
        if user["role"] == "admin" and pick_store:
            stores = config.run_query("SELECT store_id, store_name FROM stores WHERE is_active=1 ORDER BY store_name")
            if stores.empty:
                st.warning("No stores yet.")
                return None, None
            names = stores["store_name"].tolist()
            store_name = st.selectbox("Viewing store", names, key="admin_store")
            store_id = int(stores.loc[stores["store_name"] == store_name, "store_id"].iloc[0])
        elif store_name:
            st.caption(f"🏬 {store_name}")
        if st.button("Log out"):
            ip, ua = client_info()
            auth.logout(user, ip, ua)
            st.session_state.clear()
            st.rerun()
        st.divider()
    return store_id, store_name

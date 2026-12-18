"""Streamlit page: Admin Panel - developer only (users, stores, login audit log)."""
from modules import admin_panel
from utils.helpers import admin_page_setup

admin_page_setup("Admin Panel", "🛡️")
admin_panel.render()

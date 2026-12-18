"""Streamlit page: Inventory & Reorder Alerts (login required, filtered to the logged-in store)."""
from modules import inventory_alerts
from utils.helpers import page_setup

store_id = page_setup("Inventory & Reorder Alerts", "📦")
inventory_alerts.render(store_id)

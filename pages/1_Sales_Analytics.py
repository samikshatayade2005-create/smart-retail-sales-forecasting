"""Streamlit page: Sales Analytics (login required, filtered to the logged-in store)."""
from modules import sales_analytics
from utils.helpers import page_setup

store_id = page_setup("Sales Analytics", "📊")
sales_analytics.render(store_id)

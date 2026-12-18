"""Streamlit page: Expiry & Waste Management (login required, filtered to the logged-in store)."""
from modules import expiry_management
from utils.helpers import page_setup

store_id = page_setup("Expiry & Waste Management", "⏰")
expiry_management.render(store_id)

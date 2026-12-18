"""Streamlit page: store-scoped point of sale and bill history."""
from utils.helpers import page_setup
from views import billing

store_id = page_setup("Billing / Point of Sale", "🧾", banner=False)
billing.render(store_id)

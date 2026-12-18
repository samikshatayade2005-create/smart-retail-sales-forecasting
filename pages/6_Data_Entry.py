"""Streamlit page: Data Entry (upload sales, add / remove stock) for the logged-in store."""
from modules import data_entry
from utils.helpers import page_setup

store_id = page_setup("Data Entry", "✍️")
data_entry.render(store_id)

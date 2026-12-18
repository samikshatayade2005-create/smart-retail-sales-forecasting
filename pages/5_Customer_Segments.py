"""Streamlit page: RFM Customer Segments (login required, filtered to the logged-in store)."""
from modules import rfm_segmentation
from utils.helpers import page_setup

store_id = page_setup("RFM Customer Segments", "👥")
rfm_segmentation.render(store_id)

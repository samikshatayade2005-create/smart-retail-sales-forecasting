"""Streamlit page: Demand Forecast (login required, filtered to the logged-in store)."""
from modules import demand_forecasting
from utils.helpers import page_setup

store_id = page_setup("Demand Forecast", "📈")
demand_forecasting.render(store_id)

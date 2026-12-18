"""
Module 2 - 7-day demand forecasting.

Two model families are trained and compared on a 7-day hold-out:
  * XGBoost   - ONE global model for all products (product_id + lag/rolling/calendar
                features), forecasting recursively day by day.
  * Statsmodels Holt-Winters (additive trend + weekly seasonality) - one per product.
The better model (lower WMAPE on the hold-out) is chosen *per product* and the
final forecast is produced after re-training on all history.

Public API used by other modules:
    forecast_all()  -> DataFrame[product_id, product, date, forecast_units, model]
"""
from __future__ import annotations

import warnings

import joblib
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from statsmodels.tsa.holtwinters import ExponentialSmoothing
from xgboost import XGBRegressor

import config
from utils.helpers import reference_date

HORIZON = config.FORECAST_HORIZON_DAYS
LAGS = (1, 2, 3, 7, 14)
FEATURES = [f"lag_{k}" for k in LAGS] + ["roll_7", "roll_14", "dow", "dom", "month_start", "product_id"]
XGB_PARAMS = dict(n_estimators=300, max_depth=4, learning_rate=0.05, subsample=0.9,
                  colsample_bytree=0.9, random_state=config.RANDOM_STATE, n_jobs=1)


# ---------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------
MIN_HISTORY_DAYS = 28   # need ~4 weeks of sales: 14-day lags + 7-day hold-out + a few training days


def _d(asof) -> str:
    """Reference date -> SQL string (no reference date = far future = use everything)."""
    return pd.Timestamp(asof).strftime("%Y-%m-%d") if asof is not None else "9999-12-31"


def history_days(store_id: int, asof=None) -> int:
    """How many distinct sales days this store has BEFORE the reference date."""
    return int(config.run_query("SELECT COUNT(DISTINCT sale_date) n FROM transactions "
                                "WHERE store_id = :s AND sale_date < :d", {"s": store_id, "d": _d(asof)}).iloc[0, 0])


def load_daily_demand(store_id: int, asof=None) -> pd.DataFrame:
    """Units sold per product per day for ONE store (sales before `asof`), zero-filled -> product_id, date, units."""
    df = config.run_query(
        "SELECT sale_date AS date, product_id, SUM(quantity) AS units FROM transactions "
        "WHERE store_id = :s AND sale_date < :d GROUP BY sale_date, product_id",
        {"s": store_id, "d": _d(asof)}, parse_dates=["date"])
    days = pd.date_range(df["date"].min(), df["date"].max(), freq="D")
    # only products this store actually sells or stocks (the catalogue is shared by all stores)
    pids = config.run_query("SELECT product_id FROM transactions WHERE store_id = :s UNION "
                            "SELECT product_id FROM inventory_batches WHERE store_id = :s ORDER BY 1",
                            {"s": store_id})["product_id"]
    full = pd.MultiIndex.from_product([pids, days], names=["product_id", "date"])
    out = df.set_index(["product_id", "date"]).reindex(full, fill_value=0).reset_index()
    out["units"] = out["units"].astype(float)
    return out


def _calendar(dates: pd.Series) -> pd.DataFrame:
    return pd.DataFrame({"dow": dates.dt.dayofweek, "dom": dates.dt.day,
                         "month_start": (dates.dt.day <= 5).astype(int)})


def make_features(daily: pd.DataFrame) -> pd.DataFrame:
    """Lag / rolling / calendar features for training (all built from PAST days only)."""
    df = daily.sort_values(["product_id", "date"]).copy()
    g = df.groupby("product_id")["units"]
    for k in LAGS:
        df[f"lag_{k}"] = g.shift(k)
    df["roll_7"] = g.transform(lambda s: s.shift(1).rolling(7).mean())
    df["roll_14"] = g.transform(lambda s: s.shift(1).rolling(14).mean())
    df = pd.concat([df, _calendar(df["date"])], axis=1)
    return df.dropna(subset=FEATURES)


# ---------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------
def fit_xgb(daily: pd.DataFrame) -> XGBRegressor:
    feats = make_features(daily)
    model = XGBRegressor(**XGB_PARAMS)
    model.fit(feats[FEATURES], feats["units"])
    return model


def forecast_xgb(model: XGBRegressor, daily: pd.DataFrame, horizon: int = HORIZON) -> pd.DataFrame:
    """Recursive multi-step forecast: each predicted day becomes a lag for the next."""
    rows = []
    last = daily["date"].max()
    for pid, g in daily.groupby("product_id"):
        hist = list(g.sort_values("date")["units"])
        for step in range(1, horizon + 1):
            d = last + pd.Timedelta(days=step)
            x = {f"lag_{k}": hist[-k] for k in LAGS}
            x.update(roll_7=np.mean(hist[-7:]), roll_14=np.mean(hist[-14:]), dow=d.dayofweek,
                     dom=d.day, month_start=int(d.day <= 5), product_id=pid)
            yhat = float(max(0.0, model.predict(pd.DataFrame([x])[FEATURES])[0]))
            hist.append(yhat)
            rows.append((pid, d, yhat))
    return pd.DataFrame(rows, columns=["product_id", "date", "forecast_units"])


def forecast_holt_winters(daily: pd.DataFrame, horizon: int = HORIZON) -> pd.DataFrame:
    """One statsmodels Holt-Winters model per product (weekly seasonality)."""
    rows, last = [], daily["date"].max()
    for pid, g in daily.groupby("product_id"):
        y = g.sort_values("date")["units"].to_numpy()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                fit = ExponentialSmoothing(y, trend="add", damped_trend=True, seasonal="add",
                                           seasonal_periods=7).fit()
                pred = fit.forecast(horizon)
            except Exception:  # noqa: BLE001 - fall back to a flat average if fitting fails
                pred = np.repeat(y[-14:].mean(), horizon)
        for step, v in enumerate(pred, start=1):
            rows.append((pid, last + pd.Timedelta(days=step), float(max(0.0, v))))
    return pd.DataFrame(rows, columns=["product_id", "date", "forecast_units"])


def wmape(actual: np.ndarray, pred: np.ndarray) -> float:
    """Weighted MAPE = sum|error| / sum(actual) (robust when some days are small)."""
    return float(np.abs(actual - pred).sum() / max(actual.sum(), 1e-9))


# ---------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------
def backtest(daily: pd.DataFrame, horizon: int = HORIZON) -> pd.DataFrame:
    """Train on everything except the last `horizon` days, score both models on them."""
    cutoff = daily["date"].max() - pd.Timedelta(days=horizon)
    train, test = daily[daily["date"] <= cutoff], daily[daily["date"] > cutoff]
    preds = {"XGBoost": forecast_xgb(fit_xgb(train), train, horizon),
             "Holt-Winters": forecast_holt_winters(train, horizon)}
    rows = []
    for name, p in preds.items():
        m = test.merge(p, on=["product_id", "date"])
        for pid, g in m.groupby("product_id"):
            rows.append({"product_id": pid, "model": name,
                         "wmape": wmape(g["units"].to_numpy(), g["forecast_units"].to_numpy()),
                         "mae": float(np.abs(g["units"] - g["forecast_units"]).mean())})
    return pd.DataFrame(rows)


def run_forecast(store_id: int, asof=None, save: bool = True) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Full pipeline for one store using only sales before `asof` -> (forecast, backtest scores)."""
    daily = load_daily_demand(store_id, asof)
    scores = backtest(daily)
    best = scores.sort_values("wmape").groupby("product_id").first()["model"]

    model = fit_xgb(daily)
    xgb_f = forecast_xgb(model, daily).assign(model="XGBoost")
    hw_f = forecast_holt_winters(daily).assign(model="Holt-Winters")
    allf = pd.concat([xgb_f, hw_f])
    chosen = allf[allf["model"] == allf["product_id"].map(best)]
    names = config.run_query("SELECT product_id, name AS product FROM products")  # all names; merge keeps traded ones
    out = chosen.merge(names, on="product_id").sort_values(["product_id", "date"]).reset_index(drop=True)
    scores = scores.merge(names, on="product_id")

    if save:
        config.MODELS_DIR.mkdir(exist_ok=True)
        config.DATA_PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
        joblib.dump(model, config.MODELS_DIR / f"xgb_demand_store{store_id}.joblib")
        out.to_csv(config.DATA_PROCESSED_DIR / f"store{store_id}_demand_forecast_7d.csv", index=False)
        scores.to_csv(config.DATA_PROCESSED_DIR / f"store{store_id}_forecast_backtest.csv", index=False)
    return out, scores


@st.cache_data(ttl=1800, show_spinner="Training XGBoost + Holt-Winters models...")
def forecast_all(store_id: int, asof=None) -> pd.DataFrame:
    """Cached 7-day forecast for every product of a store, made as of `asof` (used by inventory too)."""
    return run_forecast(store_id, asof)[0]


@st.cache_data(ttl=1800, show_spinner=False)
def backtest_scores(store_id: int, asof=None) -> pd.DataFrame:
    return run_forecast(store_id, asof)[1]


# ---------------------------------------------------------------------
# Streamlit page
# ---------------------------------------------------------------------
def render(store_id: int) -> None:
    asof = reference_date(store_id)
    n = history_days(store_id, asof)
    if n < MIN_HISTORY_DAYS:
        st.info(f"Forecasting needs at least {MIN_HISTORY_DAYS} days of sales before the reference date "
                f"({asof:%d %b %Y}); there are {n}. Move the date forward or upload more history on **Data Entry**.")
        return
    st.caption(f"Forecast made on **{asof:%d %b %Y}** using only sales before that date.")
    fc, scores = forecast_all(store_id, asof), backtest_scores(store_id, asof)
    daily = load_daily_demand(store_id, asof)
    later = load_daily_demand(store_id)          # all sales - used to show what REALLY happened after the date
    names = fc[["product_id", "product"]].drop_duplicates()
    choice = st.selectbox("Product", names["product"])
    pid = int(names.loc[names["product"] == choice, "product_id"].iloc[0])

    hist = daily[(daily["product_id"] == pid)].tail(42)
    f = fc[fc["product_id"] == pid]
    fig = go.Figure()
    fig.add_scatter(x=hist["date"], y=hist["units"], name="Actual units", mode="lines+markers")
    fig.add_scatter(x=f["date"], y=f["forecast_units"], name=f"Forecast ({f['model'].iloc[0]})",
                    mode="lines+markers", line=dict(dash="dash"))
    real = later[(later["product_id"] == pid) & later["date"].isin(f["date"])]
    if asof < config.get_asof_date(store_id) and not real.empty:
        fig.add_scatter(x=real["date"], y=real["units"], name="What really sold", mode="lines+markers",
                        line=dict(color="green"))
    fig.update_layout(title=f"{choice}: last 6 weeks + next {HORIZON} days", yaxis_title="Units / day")
    st.plotly_chart(fig, use_container_width=True)

    st.subheader(f"Next {HORIZON} days - all products")
    pivot = fc.pivot(index="product", columns="date", values="forecast_units").round(0).astype(int)
    pivot.columns = [c.strftime("%a %d %b") for c in pivot.columns]
    pivot["7-day total"] = pivot.sum(axis=1)
    st.dataframe(pivot, use_container_width=True)

    st.subheader("Model comparison (7-day hold-out)")
    cmp_ = scores.pivot(index="product", columns="model", values="wmape")
    cmp_["Best"] = cmp_.idxmin(axis=1)
    st.dataframe(cmp_.style.format({"XGBoost": "{:.1%}", "Holt-Winters": "{:.1%}"}), use_container_width=True)
    st.caption("WMAPE = total absolute error / total actual units (lower is better). "
               "The better model per product is used for the forecast and by the Inventory module.")


if __name__ == "__main__":      # python -m modules.demand_forecasting [store_id] -> trains, prints, saves
    import sys
    forecast, sc = run_forecast(int(sys.argv[1]) if len(sys.argv) > 1 else 1, None)
    print(sc.pivot(index="product", columns="model", values="wmape").round(3))
    print(forecast.groupby("product")["forecast_units"].sum().round(0))

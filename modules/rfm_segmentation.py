"""
Module 5 - RFM Customer Segmentation (Pandas + scikit-learn K-Means).

Recency   = days since the customer's last bill (lower = better)
Frequency = number of distinct bills
Monetary  = total spend
Features are log-transformed and standardised, then K-Means (k=3) finds 3 groups, which are
named from their centroids:
    At-Risk = highest average recency (haven't shopped for long)
    Loyal   = of the rest, the group with the higher frequency
    New     = the remaining recent / low-frequency group
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import plotly.express as px
import streamlit as st
from sklearn.cluster import KMeans
from sklearn.metrics import silhouette_score
from sklearn.preprocessing import StandardScaler

import config
from utils.helpers import fmt_inr, reference_date

ACTIONS = {
    "Loyal": "Reward: loyalty points, early access to offers, referral bonus.",
    "At-Risk": "Win back: 'we miss you' coupon, personalised SMS on their favourite category.",
    "New": "Nurture: welcome discount on 2nd visit, introduce key categories.",
    "Unclassified": "Not enough distinct purchasing patterns are available to classify these customers yet.",
}


def compute_rfm(store_id: int, asof: pd.Timestamp) -> pd.DataFrame:
    """RFM table for one store's identified customers, using only sales BEFORE `asof` (walk-ins excluded)."""
    t = config.run_query(
        "SELECT customer_id, sale_date, bill_id, total_amount FROM transactions "
        "WHERE store_id = :s AND customer_id IS NOT NULL AND sale_date < :d",
        {"s": store_id, "d": asof.strftime("%Y-%m-%d")}, parse_dates=["sale_date"])
    rfm = t.groupby("customer_id").agg(last=("sale_date", "max"), frequency=("bill_id", "nunique"),
                                       monetary=("total_amount", "sum")).reset_index()
    rfm["recency"] = (asof - rfm["last"]).dt.days
    cust = config.run_query("SELECT customer_id, customer_name, contact_info, registered_date FROM customers WHERE store_id = :s",
                            {"s": store_id}, parse_dates=["registered_date"])
    return rfm.drop(columns="last").merge(cust, on="customer_id")


def segment(rfm: pd.DataFrame, k: int = config.RFM_CLUSTERS) -> tuple[pd.DataFrame, float]:
    """K-Means on log-scaled RFM; returns (rfm with 'segment' column, silhouette score)."""
    if k < 2:
        raise ValueError("RFM segmentation requires at least two clusters.")
    if rfm.empty:
        out = rfm.copy()
        out["cluster"] = pd.Series(dtype="int64")
        out["segment"] = pd.Series(dtype="object")
        return out, 0.0

    X = np.log1p(rfm[["recency", "frequency", "monetary"]])
    Xs = StandardScaler().fit_transform(X)
    cluster_count = min(k, len(rfm), len(np.unique(Xs, axis=0)))
    if cluster_count < 2:
        out = rfm.copy()
        out["cluster"] = 0
        out["segment"] = "Unclassified"
        return out, 0.0

    km = KMeans(n_clusters=cluster_count, n_init=20, random_state=config.RANDOM_STATE).fit(Xs)
    out = rfm.copy()
    out["cluster"] = km.labels_
    prof = out.groupby("cluster")[["recency", "frequency", "monetary"]].mean()

    at_risk = prof["recency"].idxmax()
    names = {at_risk: "At-Risk"}
    rest = prof.drop(index=at_risk)
    if cluster_count == 2:
        other = rest.index[0]
        names[other] = "Loyal" if rest.loc[other, "frequency"] >= 2 else "New"
    else:
        loyal = rest["frequency"].idxmax()
        names[loyal] = "Loyal"
        for cluster in rest.index.difference([loyal]):
            names[cluster] = "New"
    out["segment"] = out["cluster"].map(names)
    score = float(silhouette_score(Xs, km.labels_)) if cluster_count < len(rfm) else 0.0
    return out, score


def run(store_id: int, asof: pd.Timestamp, save: bool = True) -> tuple[pd.DataFrame, float]:
    seg, sil = segment(compute_rfm(store_id, asof))
    if save:
        config.DATA_PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
        seg.to_csv(config.DATA_PROCESSED_DIR / f"store{store_id}_rfm_segments.csv", index=False)
    return seg, sil


@st.cache_data(ttl=900, show_spinner="Clustering customers...")
def cached_segments(store_id: int, asof: pd.Timestamp) -> tuple[pd.DataFrame, float]:
    return run(store_id, asof)


MIN_CUSTOMERS = 15   # K-Means with 3 clusters needs a reasonable number of customers


def render(store_id: int) -> None:
    asof = reference_date(store_id)
    if len(compute_rfm(store_id, asof)) < MIN_CUSTOMERS:
        st.info(f"Segmentation needs at least {MIN_CUSTOMERS} customers with purchases before the reference date "
                f"({asof:%d %b %Y}). Move the date forward, or upload sales with a customer column on **Data Entry**.")
        return
    st.caption(f"Customer behaviour as of **{asof:%d %b %Y}** (recency counted from this date)")
    seg, sil = cached_segments(store_id, asof)
    summary = seg.groupby("segment").agg(customers=("customer_id", "count"), avg_recency_days=("recency", "mean"),
                                         avg_orders=("frequency", "mean"), avg_spend=("monetary", "mean"),
                                         total_spend=("monetary", "sum")).round(1).reset_index()

    segment_names = ["Loyal", "At-Risk", "New", "Unclassified"]
    c = st.columns(len(segment_names))
    for col, name in zip(c, segment_names):
        row = summary[summary["segment"] == name]
        n = int(row["customers"].iloc[0]) if len(row) else 0
        col.metric(f"{name} customers", n, help=ACTIONS[name])
    score_text = (f"K-Means silhouette score: {sil:.2f} (closer to 1 = cleaner clusters). "
                  if seg["segment"].nunique() > 1 else
                  "Purchasing patterns are not distinct enough to calculate a clustering score. ")
    st.caption(score_text +
               f"{len(seg)} identified customers; anonymous walk-ins are excluded.")

    left, right = st.columns(2)
    left.plotly_chart(px.pie(summary, names="segment", values="customers", hole=0.45, title="Customers per segment"),
                      use_container_width=True)
    right.plotly_chart(px.bar(summary, x="segment", y="total_spend", title="Revenue by segment"),
                       use_container_width=True)
    st.plotly_chart(px.scatter(seg, x="recency", y="frequency", size="monetary", color="segment",
                               hover_name="customer_name", title="Recency vs frequency (bubble = spend)",
                               labels={"recency": "Days since last visit", "frequency": "Number of bills"}),
                    use_container_width=True)

    st.subheader("Segment profile")
    st.dataframe(summary, use_container_width=True, hide_index=True)
    for name, text in ACTIONS.items():
        st.markdown(f"- **{name}** - {text}")

    available_segments = [name for name in segment_names if name in set(seg["segment"])]
    pick = st.selectbox("Customer list", ["All", *available_segments])
    view = seg if pick == "All" else seg[seg["segment"] == pick]
    view = view[["customer_id", "customer_name", "contact_info", "segment", "recency", "frequency", "monetary"]]
    st.dataframe(view.sort_values("monetary", ascending=False), use_container_width=True, hide_index=True)
    st.download_button("Download segment list (CSV)", view.to_csv(index=False), f"rfm_{pick.lower()}.csv")


if __name__ == "__main__":      # python -m modules.rfm_segmentation [store_id]
    import sys
    sid = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    s, sil = run(sid, config.get_asof_date(sid))
    print(s.groupby("segment")[["recency", "frequency", "monetary"]].agg(["count", "mean"]).round(1), f"\nsilhouette {sil:.2f}")

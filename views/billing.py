"""Point-of-sale interface for store-scoped billing and receipt history."""
from __future__ import annotations

import html
import logging
from decimal import Decimal, ROUND_HALF_UP

import pandas as pd
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

import config

logger = logging.getLogger(__name__)
PAYMENT_METHODS = ("Cash", "UPI", "Card")


def _inr(value) -> str:
    return f"₹{Decimal(str(value)):,.2f}"


def _receipt_html(receipt: dict, store_name: str) -> str:
    rows = "".join(
        "<tr>"
        f"<td>{html.escape(line['name'])}</td>"
        f"<td class=\"num\">{int(line['quantity'])}</td>"
        f"<td class=\"num\">{_inr(line['unit_price'])}</td>"
        f"<td class=\"num\">{_inr(line['total'])}</td>"
        "</tr>"
        for line in receipt["lines"]
    )
    customer = receipt.get("customer_name") or receipt.get("customer") or "Walk-in"
    sale_date = receipt.get("sale_date")
    if hasattr(sale_date, "strftime"):
        sale_date = sale_date.strftime("%d %b %Y")
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Bill {receipt['bill_id']}</title>
<style>
body{{font:14px Arial,sans-serif;max-width:720px;margin:32px auto;color:#222}}
h1,p{{margin:6px 0}}table{{width:100%;border-collapse:collapse;margin-top:20px}}
th,td{{padding:9px;border-bottom:1px solid #ddd;text-align:left}}
.num{{text-align:right}}.totals{{margin:20px 0 0 auto;width:280px}}
.totals div{{display:flex;justify-content:space-between;padding:4px 0}}
.grand{{font-size:18px;font-weight:bold;border-top:2px solid #333;margin-top:6px;padding-top:10px!important}}
@media print{{body{{margin:0 auto}}}}
</style></head><body>
<h1>{html.escape(store_name)}</h1>
<p>Bill #{int(receipt['bill_id'])} · {html.escape(str(sale_date))}</p>
<p>Cashier: {html.escape(str(receipt.get('cashier', '')))} ·
Customer: {html.escape(str(customer))} ·
Payment: {html.escape(str(receipt.get('payment_method', '')))}</p>
<table><thead><tr><th>Item</th><th class="num">Qty</th>
<th class="num">Price</th><th class="num">Amount</th></tr></thead>
<tbody>{rows}</tbody></table>
<div class="totals">
<div><span>Subtotal</span><span>{_inr(receipt['subtotal'])}</span></div>
<div><span>Discount</span><span>-{_inr(receipt['discount_amount'])}</span></div>
<div><span>Tax ({Decimal(str(receipt.get('tax_rate', 0))):g}%)</span>
<span>{_inr(receipt['tax_amount'])}</span></div>
<div class="grand"><span>Grand total</span><span>{_inr(receipt['grand_total'])}</span></div>
</div></body></html>"""


def _render_receipt(receipt: dict, store_name: str) -> None:
    st.subheader(f"Bill #{int(receipt['bill_id'])}")
    st.caption(
        f"{store_name} · {receipt.get('sale_date')} · "
        f"{receipt.get('customer_name') or receipt.get('customer') or 'Walk-in'} · "
        f"{receipt.get('payment_method', 'Legacy')}"
    )
    lines = pd.DataFrame(receipt["lines"])
    if not lines.empty:
        st.dataframe(
            lines[["name", "quantity", "unit_price", "subtotal", "discount", "total"]].rename(
                columns={
                    "name": "Product",
                    "quantity": "Qty",
                    "unit_price": "Unit price (₹)",
                    "subtotal": "Subtotal (₹)",
                    "discount": "Discount (₹)",
                    "total": "Line total (₹)",
                }
            ),
            hide_index=True,
        )
    totals = st.columns(4)
    totals[0].metric("Subtotal", _inr(receipt["subtotal"]))
    totals[1].metric("Discount", _inr(receipt["discount_amount"]))
    totals[2].metric("Tax", _inr(receipt["tax_amount"]))
    totals[3].metric("Grand total", _inr(receipt["grand_total"]))
    st.download_button(
        "Download printable receipt",
        data=_receipt_html(receipt, store_name),
        file_name=f"bill_{int(receipt['bill_id'])}.html",
        mime="text/html",
    )


def _load_catalog(store_id: int) -> pd.DataFrame:
    return config.run_query("""
        SELECT p.product_id, p.name, p.category, p.unit_price,
               COALESCE(SUM(b.current_stock), 0) AS available_stock
        FROM products p
        LEFT JOIN inventory_batches b
          ON b.product_id=p.product_id AND b.store_id=:s
         AND b.expiry_date >= CURDATE()
        GROUP BY p.product_id, p.name, p.category, p.unit_price
        ORDER BY p.category, p.name
    """, {"s": store_id})


def _render_cart(store_id: int, cashiers: pd.DataFrame,
                 customers: pd.DataFrame, catalog: pd.DataFrame) -> None:
    cart_key = f"billing_cart_{store_id}"
    revision_key = f"billing_cart_revision_{store_id}"
    if cart_key not in st.session_state:
        st.session_state[cart_key] = {}
    st.session_state.setdefault(revision_key, 0)
    cart: dict[int, int] = st.session_state[cart_key]

    st.subheader("Cart and checkout")
    if not cart:
        st.info("Your cart is empty. Add products from the catalog.")
        return

    product_rows = {
        int(row.product_id): row
        for row in catalog.itertuples(index=False)
    }
    for product_id in list(cart):
        product = product_rows.get(int(product_id))
        if product is None:
            st.warning(f"Product {product_id} is no longer in the catalog. Remove it from the cart.")
            if st.button("Remove unavailable item", key=f"remove_missing_{store_id}_{product_id}"):
                cart.pop(product_id, None)
                st.session_state[revision_key] += 1
                st.rerun()
            continue

        quantity = int(cart[product_id])
        unit_price = Decimal(str(product.unit_price))
        qty_col, price_col, total_col, remove_col = st.columns([2, 2, 2, 1])
        with qty_col:
            new_quantity = st.number_input(
                f"{product.name} quantity",
                min_value=1,
                max_value=65535,
                value=quantity,
                step=1,
                key=f"cart_qty_{store_id}_{st.session_state[revision_key]}_{product_id}",
            )
            cart[product_id] = int(new_quantity)
        price_col.write(f"Unit price: **{_inr(unit_price)}**")
        total_col.write(f"Line total: **{_inr(unit_price * int(new_quantity))}**")
        with remove_col:
            if st.button("Remove", key=f"remove_{store_id}_{st.session_state[revision_key]}_{product_id}"):
                cart.pop(product_id, None)
                st.session_state[revision_key] += 1
                st.rerun()

    if not cart:
        st.info("Your cart is empty.")
        return

    subtotal = sum(
        (Decimal(str(product_rows[pid].unit_price)) * quantity for pid, quantity in cart.items()
         if pid in product_rows),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    cashier_ids = [int(row.user_id) for row in cashiers.itertuples(index=False)]
    user = st.session_state.get("user", {})
    cashier_default = next(
        (index for index, cashier_id in enumerate(cashier_ids)
         if cashier_id == int(user.get("user_id", -1))),
        0,
    )
    cashier_id = st.selectbox(
        "Cashier",
        cashier_ids,
        index=cashier_default,
        format_func=lambda cashier_id: cashiers.loc[
            cashiers["user_id"] == cashier_id, "full_name"
        ].iloc[0],
        key=f"cashier_{store_id}",
    )

    customer_ids = [None] + [int(customer_id) for customer_id in customers["customer_id"].tolist()]
    customer_labels = {None: "Walk-in"}
    customer_labels.update({
        int(row.customer_id): (
            f"{row.customer_name} · {row.contact_info}" if row.contact_info else row.customer_name
        )
        for row in customers.itertuples(index=False)
    })
    selected_customer = st.selectbox(
        "Customer",
        customer_ids + ["__register__"],
        format_func=lambda value: "Register new customer" if value == "__register__"
        else customer_labels[value],
        key=f"customer_{store_id}",
    )
    new_customer = None
    customer_id = selected_customer
    if selected_customer == "__register__":
        new_name = st.text_input("Customer name", key=f"new_customer_name_{store_id}").strip()
        new_contact = st.text_input("Phone or email (optional)", key=f"new_customer_contact_{store_id}").strip()
        if new_name:
            new_customer = {"name": new_name, "contact": new_contact}
        customer_id = None

    payment_method = st.selectbox(
        "Payment method", PAYMENT_METHODS, key=f"payment_method_{store_id}"
    )
    tax_rate = st.number_input(
        "Tax rate (%)",
        min_value=0.0,
        max_value=100.0,
        value=0.0,
        step=0.5,
        help="Set the applicable local tax rate. The default is 0% because no tax rule is configured.",
        key=f"tax_rate_{store_id}",
    )
    discount_key = f"discount_{store_id}"
    current_discount = st.session_state.get(discount_key)
    if current_discount is not None and current_discount > float(subtotal):
        st.session_state[discount_key] = float(subtotal)
    discount_amount = st.number_input(
        "Discount (₹)",
        min_value=0.0,
        max_value=float(subtotal),
        value=0.0,
        step=1.0,
        key=discount_key,
    )
    discount = min(Decimal(str(discount_amount)), subtotal)
    tax = ((subtotal - discount) * Decimal(str(tax_rate)) / Decimal("100")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    grand_total = subtotal - discount + tax
    summary = st.columns(4)
    summary[0].metric("Subtotal", _inr(subtotal))
    summary[1].metric("Tax", _inr(tax))
    summary[2].metric("Discount", _inr(discount))
    summary[3].metric("Grand total", _inr(grand_total))

    if st.button("Confirm payment and checkout", type="primary"):
        if selected_customer == "__register__" and new_customer is None:
            st.error("Enter a customer name or choose Walk-in.")
            return
        try:
            receipt = config.process_checkout(
                store_id=store_id,
                cashier_id=int(cashier_id),
                items={int(pid): int(qty) for pid, qty in cart.items()},
                payment_method=payment_method,
                discount_amount=discount,
                tax_rate=tax_rate,
                customer_id=customer_id,
                new_customer=new_customer,
            )
        except config.BillingError as exc:
            st.error(str(exc))
        except SQLAlchemyError:
            logger.exception("Database error while processing POS checkout for store %s", store_id)
            st.error("Checkout could not be completed; no changes were committed. Check the server log and retry.")
        else:
            st.session_state[f"billing_last_receipt_{store_id}"] = receipt
            st.session_state[cart_key] = {}
            st.session_state[revision_key] += 1
            st.cache_data.clear()
            config.get_asof_date.cache_clear()
            st.rerun()


def render(store_id: int) -> None:
    """Render POS catalog, checkout and bill history for a store already authorized by page_setup."""
    config.ensure_billing_schema()
    store = config.run_query(
        "SELECT store_name FROM stores WHERE store_id=:s AND is_active=1", {"s": store_id}
    )
    if store.empty:
        st.error("The selected store is no longer active.")
        return
    store_name = str(store.iloc[0]["store_name"])
    st.caption(f"Billing store: **{store_name}**. Store access follows your signed-in account and the store selector.")

    cashiers = config.run_query(
        "SELECT user_id, full_name FROM users WHERE store_id=:s AND is_active=1 ORDER BY full_name",
        {"s": store_id},
    )
    customers = config.run_query(
        "SELECT customer_id, customer_name, contact_info FROM customers "
        "WHERE store_id=:s ORDER BY customer_name", {"s": store_id}
    )
    catalog = _load_catalog(store_id)
    pos_tab, history_tab = st.tabs(["Point of sale", "Bill history"])

    with pos_tab:
        receipt_key = f"billing_last_receipt_{store_id}"
        if receipt_key in st.session_state:
            _render_receipt(st.session_state[receipt_key], store_name)
            st.divider()

        search_col, category_col = st.columns([3, 1])
        with search_col:
            search = st.text_input("Search products", key=f"catalog_search_{store_id}")
        categories = ["All categories"] + sorted(catalog["category"].dropna().unique().tolist())
        with category_col:
            category = st.selectbox("Category", categories, key=f"catalog_category_{store_id}")
        visible = catalog
        if search.strip():
            visible = visible[visible["name"].str.contains(search.strip(), case=False, na=False)]
        if category != "All categories":
            visible = visible[visible["category"] == category]

        st.subheader("Product catalog")
        if visible.empty:
            st.info("No products match your search.")
        else:
            product_columns = st.columns(3)
            for index, product in enumerate(visible.itertuples(index=False)):
                with product_columns[index % len(product_columns)].container(border=True):
                    st.markdown(f"**{product.name}**")
                    st.caption(str(product.category))
                    st.write(_inr(product.unit_price))
                    stock = int(product.available_stock)
                    st.caption(f"{stock} in stock")
                    max_add = max(1, min(65535, stock))
                    quantity_key = f"catalog_qty_{store_id}_{int(product.product_id)}"
                    if st.session_state.get(quantity_key, 1) > max_add:
                        st.session_state[quantity_key] = max_add
                    quantity = st.number_input(
                        "Quantity",
                        min_value=1,
                        max_value=max_add,
                        value=1,
                        step=1,
                        key=quantity_key,
                    )
                    if st.button(
                        "Add to cart",
                        key=f"add_{store_id}_{int(product.product_id)}",
                        disabled=stock < 1,
                    ):
                        cart_key = f"billing_cart_{store_id}"
                        cart = st.session_state.setdefault(cart_key, {})
                        current = int(cart.get(int(product.product_id), 0))
                        requested = current + int(quantity)
                        if requested > 65535:
                            st.error("Maximum quantity per item is 65,535.")
                        elif requested > stock:
                            st.error(f"Only {stock} unexpired unit(s) are currently available.")
                        else:
                            cart[int(product.product_id)] = requested
                            revision_key = f"billing_cart_revision_{store_id}"
                            st.session_state[revision_key] = st.session_state.get(revision_key, 0) + 1
                            st.rerun()

        st.divider()
        if cashiers.empty:
            st.warning("No active store-scoped cashier accounts are available. Add a user for this store in the Admin Panel.")
        else:
            _render_cart(store_id, cashiers, customers, catalog)

    with history_tab:
        history = config.get_billing_history(store_id)
        if history.empty:
            st.info("No bills have been recorded for this store yet.")
        else:
            display = history.rename(columns={
                "bill_id": "Bill",
                "bill_datetime": "Date",
                "customer": "Customer",
                "cashier": "Cashier",
                "payment_method": "Payment",
                "subtotal": "Subtotal (₹)",
                "tax_amount": "Tax (₹)",
                "discount_amount": "Discount (₹)",
                "grand_total": "Grand total (₹)",
                "units": "Units",
            })
            st.dataframe(display, hide_index=True)
            bill_ids = [int(bill_id) for bill_id in history["bill_id"].tolist()]
            chosen_bill = st.selectbox(
                "Review a bill",
                bill_ids,
                format_func=lambda bill_id: f"Bill #{bill_id}",
                key=f"history_bill_{store_id}",
            )
            receipt = config.get_bill_receipt(store_id, chosen_bill)
            if receipt is not None:
                _render_receipt(receipt, store_name)

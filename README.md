# 🛒 Smart Retail Sales Forecasting & Business Intelligence System

An intelligent, multi-store retail management and business intelligence system designed for grocery stores. It combines machine learning, sales analytics, demand forecasting, inventory optimization, customer segmentation, and POS billing.

**Academic Project:** Final-Year B.Tech – Data Science  
**Dataset:** 6 months of synthetic retail data  
**Stores:** 3  
**Products:** 10

## 🚀 Key Features

| Module | Description |
|---|---|
| Sales Analytics | Sales performance, KPIs, product and store analytics |
| Demand Forecasting | 7-day demand prediction using XGBoost and Holt-Winters |
| Inventory Alerts | Smart reorder suggestions and stock alerts |
| Expiry Management | Batch-level expiry tracking and waste management |
| Customer Segmentation | RFM analysis using K-Means clustering |
| Data Entry | Upload sales data and manage stock batches |
| POS Billing | Store-wise checkout, FIFO stock deduction and receipts |
| Admin Panel | User management, store management and login audit logs |

## 🧰 Technology Stack

- **Programming:** Python
- **Frontend:** Streamlit
- **Database:** MySQL
- **Data Processing:** Pandas, NumPy
- **Machine Learning:** XGBoost, Scikit-learn
- **Statistical Forecasting:** Statsmodels (Holt-Winters)
- **Data Generation:** Faker
- **Database Connectivity:** SQLAlchemy, mysql-connector

## 📁 Project Structure

```text
smart_retail/
├── app.py
├── config.py
├── requirements.txt
├── database/
│   ├── schema.sql
│   ├── generate_data.py
│   └── load_csv.py
├── modules/
│   ├── sales_analytics.py
│   ├── demand_forecasting.py
│   ├── inventory_alerts.py
│   ├── expiry_management.py
│   ├── rfm_segmentation.py
│   ├── data_entry.py
│   └── admin_panel.py
├── pages/
├── views/
│   └── billing.py
├── utils/
│   ├── auth.py
│   ├── login_ui.py
│   └── helpers.py
├── data/
│   ├── raw/
│   └── processed/
└── models/
```

## ⚙️ Installation & Setup

### 1. Clone the repository

```bash
git clone https://github.com/samikshatayade2005-create/smart-retail-sales-forecasting.git
cd smart-retail-sales-forecasting
```

### 2. Create a virtual environment

```bash
python -m venv venv
```

Activate it:

**Windows:**
```bash
venv\Scripts\activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure MySQL

- Install and start MySQL 8.0.16 or later.
- Create your local `.env` file using the provided `.env.example` template.
- Configure your database credentials locally.
- Never upload your actual `.env` file or database passwords to GitHub.

### 5. Generate sample data

```bash
python database/generate_data.py
```

### 6. Test database connection

```bash
python config.py
```

### 7. Run the application

```bash
streamlit run app.py
```

## 📊 Mock Dataset

The project uses synthetic grocery retail data containing:

- 10 grocery products.
- Approximately 180 days of sales.
- 3 stores with different customer behaviours.
- Customer purchase histories.
- Inventory batches, expiry dates and supplier lead times.
- Weekday, weekend and festival-related sales variations.

**Product categories:**
- Perishable: Milk, curd, bread, tomato and eggs.
- Non-perishable: Rice, sugar, oil, chips and cola.

## 🧠 Machine Learning & Analytics

### Demand Forecasting
- XGBoost forecasting model.
- Holt-Winters statistical forecasting.
- 7-day demand prediction.
- Forecast backtesting.

### Customer Segmentation
RFM stands for:
- Recency
- Frequency
- Monetary Value

K-Means clustering identifies customer groups such as Loyal, At-Risk and New.

### Inventory Optimization

**Safety Stock:**

`Z × Standard Deviation of Daily Demand × √Lead Time`

**Reorder Point:**

`Average Daily Forecast × Lead Time + Safety Stock`

The system uses these calculations to generate inventory reorder suggestions.

## 🏪 Multi-Store Management

- Separate store-level users, customers, stock and sales.
- Store managers can access their assigned store.
- Administrator can manage multiple stores.
- New store registration.
- Login audit tracking.

Passwords are stored using salted PBKDF2 hashing.

## 🧾 POS Billing

- Store-scoped checkout.
- Cash, UPI and Card payment options.
- FIFO inventory deduction.
- Expiry-aware stock handling.
- Printable HTML receipts.
- Bill history.

## 🔐 Security

- Password hashing.
- Login attempt lockout.
- Store-level access restrictions.
- Login audit records.
- Local environment configuration.

**Note:** Configure your own local database credentials and demo accounts before running the application. Do not publish real passwords.

## 🔮 Future Enhancements

- Real-time inventory integration.
- Live retail sales data.
- Cloud deployment.
- Advanced forecasting models.
- Mobile-friendly dashboard.
- Automated supplier ordering.

## 👩‍💻 Developed As

A Final-Year B.Tech Data Science academic project focused on applying Machine Learning and Business Intelligence to real-world grocery retail management.

**GitHub:** https://github.com/samikshatayade2005-create

---

*This project uses synthetic data for academic and demonstration purposes.*
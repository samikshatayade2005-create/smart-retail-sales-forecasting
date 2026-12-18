-- =====================================================================
-- Smart Retail Sales Forecasting & Business Intelligence System
-- MySQL 8.0.16+ schema (CHECK constraints are enforced from 8.0.16)
--
-- MULTI-STORE: every store has its own users, customers, stock and sales.
--   stores  1 --- * users            (managers log in; admin has store_id NULL)
--   stores  1 --- * customers / inventory_batches / transactions
--   users   1 --- * login_audit      (every login / failed login / logout)
--   products are a shared catalogue.
--
-- Run manually:   mysql -u root -p < database/schema.sql
-- Or let generate_data.py run it for you (it re-creates all tables).
-- NOTE: this script DROPS and re-creates every table (clean reset).
-- =====================================================================

CREATE DATABASE IF NOT EXISTS smart_retail_db
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_unicode_ci;

USE smart_retail_db;

-- Drop in child -> parent order so foreign keys never block us
DROP VIEW  IF EXISTS v_daily_sales;
DROP TABLE IF EXISTS login_audit;
DROP TABLE IF EXISTS billing_bills;
DROP TABLE IF EXISTS transactions;
DROP TABLE IF EXISTS inventory_batches;
DROP TABLE IF EXISTS customers;
DROP TABLE IF EXISTS products;
DROP TABLE IF EXISTS users;
DROP TABLE IF EXISTS stores;

-- ---------------------------------------------------------------------
-- 0a. stores  (one row per supermarket / grocery store using the system)
-- ---------------------------------------------------------------------
CREATE TABLE stores (
    store_id     INT UNSIGNED NOT NULL AUTO_INCREMENT,
    store_name   VARCHAR(120) NOT NULL,
    city         VARCHAR(80)  NULL,
    created_at   DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    is_active    TINYINT(1)   NOT NULL DEFAULT 1,
    PRIMARY KEY (store_id),
    UNIQUE KEY uq_store_name (store_name)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- 0b. users  (login accounts). role 'admin' = you, the developer
--     (store_id NULL, sees every store + the audit log);
--     role 'manager' = a store owner/manager bound to ONE store.
--     Passwords are stored only as salted PBKDF2 hashes, never plain text.
-- ---------------------------------------------------------------------
CREATE TABLE users (
    user_id        INT UNSIGNED NOT NULL AUTO_INCREMENT,
    store_id       INT UNSIGNED NULL,
    username       VARCHAR(50)  NOT NULL,
    full_name      VARCHAR(100) NOT NULL,
    email          VARCHAR(120) NULL,
    password_hash  VARCHAR(255) NOT NULL,
    role           ENUM('admin','manager') NOT NULL DEFAULT 'manager',
    is_active      TINYINT(1)   NOT NULL DEFAULT 1,
    created_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_login_at  DATETIME     NULL,
    login_count    INT UNSIGNED NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id),
    UNIQUE KEY uq_users_username (username),
    INDEX idx_users_store (store_id),
    CONSTRAINT fk_users_store FOREIGN KEY (store_id)
        REFERENCES stores (store_id) ON DELETE RESTRICT ON UPDATE CASCADE
    -- (rule 'managers must have a store' is enforced in utils/auth.py: MySQL forbids a CHECK on an FK column)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- 0c. login_audit  (your backend record of WHO logged in, WHEN, from WHERE)
--     user_id is NULL for failed attempts with an unknown username;
--     username_attempted keeps what was typed either way.
-- ---------------------------------------------------------------------
CREATE TABLE login_audit (
    audit_id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    user_id             INT UNSIGNED NULL,
    store_id            INT UNSIGNED NULL,
    username_attempted  VARCHAR(50)  NOT NULL,
    event_type          ENUM('LOGIN_SUCCESS','LOGIN_FAILED','LOGOUT','REGISTER') NOT NULL,
    event_time          DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    ip_address          VARCHAR(64)  NULL,
    user_agent          VARCHAR(255) NULL,
    details             VARCHAR(255) NULL,
    PRIMARY KEY (audit_id),
    INDEX idx_audit_time (event_time),
    INDEX idx_audit_user_time (user_id, event_time),
    INDEX idx_audit_store_time (store_id, event_time),
    INDEX idx_audit_name_event (username_attempted, event_type, event_time),
    CONSTRAINT fk_audit_user  FOREIGN KEY (user_id)  REFERENCES users (user_id)
        ON DELETE SET NULL ON UPDATE CASCADE,
    CONSTRAINT fk_audit_store FOREIGN KEY (store_id) REFERENCES stores (store_id)
        ON DELETE SET NULL ON UPDATE CASCADE
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- 1. customers (belong to one store)
-- ---------------------------------------------------------------------
CREATE TABLE customers (
    customer_id      INT UNSIGNED  NOT NULL AUTO_INCREMENT,
    store_id         INT UNSIGNED  NOT NULL,
    customer_name    VARCHAR(100)  NOT NULL,
    contact_info     VARCHAR(120)  NULL,           -- phone / e-mail
    registered_date  DATE          NOT NULL,       -- first visit / loyalty sign-up
    PRIMARY KEY (customer_id),
    INDEX idx_customers_store (store_id, registered_date),
    CONSTRAINT fk_customers_store FOREIGN KEY (store_id)
        REFERENCES stores (store_id) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- 2. products (shared catalogue)
--    shelf_life_days / lead_time_days feed the inventory & expiry modules
-- ---------------------------------------------------------------------
CREATE TABLE products (
    product_id       INT UNSIGNED  NOT NULL AUTO_INCREMENT,
    name             VARCHAR(120)  NOT NULL,
    category         VARCHAR(60)   NOT NULL,
    unit_price       DECIMAL(10,2) NOT NULL,       -- selling price
    cost_price       DECIMAL(10,2) NOT NULL,       -- purchase cost
    shelf_life_days  SMALLINT UNSIGNED NOT NULL,   -- typical shelf life at receipt
    lead_time_days   TINYINT UNSIGNED  NOT NULL DEFAULT 2,  -- supplier delivery time
    is_perishable    TINYINT(1)    NOT NULL DEFAULT 0,
    PRIMARY KEY (product_id),
    UNIQUE KEY uq_products_name (name),
    INDEX idx_products_category (category),
    CONSTRAINT chk_products_price CHECK (unit_price > 0 AND cost_price > 0 AND cost_price <= unit_price)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- 3. inventory_batches  (batch-level stock per store => FIFO + expiry tracking)
-- ---------------------------------------------------------------------
CREATE TABLE inventory_batches (
    batch_id          INT UNSIGNED NOT NULL AUTO_INCREMENT,
    store_id          INT UNSIGNED NOT NULL,
    product_id        INT UNSIGNED NOT NULL,
    received_date     DATE         NOT NULL,
    expiry_date       DATE         NOT NULL,
    initial_quantity  INT UNSIGNED NOT NULL,
    current_stock     INT UNSIGNED NOT NULL,        -- units still on shelf
    PRIMARY KEY (batch_id),
    INDEX idx_batches_store_product_expiry (store_id, product_id, expiry_date),
    INDEX idx_batches_store_expiry (store_id, expiry_date),
    CONSTRAINT fk_batches_store FOREIGN KEY (store_id)
        REFERENCES stores (store_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_batches_product FOREIGN KEY (product_id)
        REFERENCES products (product_id)
        ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_batches_dates CHECK (expiry_date > received_date),
    CONSTRAINT chk_batches_stock CHECK (current_stock <= initial_quantity)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- 4. transactions (sales records, one row per bill line item, per store)
--    bill_id groups the lines of one shopping basket.
--    customer_id is NULL for walk-in customers without loyalty ID.
-- ---------------------------------------------------------------------
CREATE TABLE transactions (
    transaction_id  BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    store_id        INT UNSIGNED    NOT NULL,
    bill_id         INT UNSIGNED    NOT NULL,
    sale_date       DATE            NOT NULL,
    product_id      INT UNSIGNED    NOT NULL,
    quantity        SMALLINT UNSIGNED NOT NULL,
    unit_price      DECIMAL(10,2)   NOT NULL,
    total_amount    DECIMAL(12,2)   NOT NULL,
    customer_id     INT UNSIGNED    NULL,
    PRIMARY KEY (transaction_id),
    INDEX idx_tx_store_date (store_id, sale_date),
    INDEX idx_tx_store_product_date (store_id, product_id, sale_date),   -- demand forecasting
    INDEX idx_tx_store_customer_date (store_id, customer_id, sale_date), -- RFM
    INDEX idx_tx_bill (bill_id),
    CONSTRAINT fk_tx_store    FOREIGN KEY (store_id)
        REFERENCES stores (store_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_tx_product  FOREIGN KEY (product_id)
        REFERENCES products (product_id)
        ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_tx_customer FOREIGN KEY (customer_id)
        REFERENCES customers (customer_id)
        ON DELETE SET NULL ON UPDATE CASCADE,
    CONSTRAINT chk_tx_qty CHECK (quantity > 0)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- 5. billing_bills (checkout details not represented by sales line items)
--    bill_id is globally unique; transactions.bill_id continues to group lines.
-- ---------------------------------------------------------------------
CREATE TABLE billing_bills (
    bill_id          INT UNSIGNED    NOT NULL AUTO_INCREMENT,
    store_id         INT UNSIGNED    NOT NULL,
    cashier_id       INT UNSIGNED    NOT NULL,
    customer_id      INT UNSIGNED    NULL,
    payment_method   ENUM('Cash','UPI','Card') NOT NULL,
    sale_date        DATE            NOT NULL,
    subtotal         DECIMAL(12,2)   NOT NULL,
    tax_rate         DECIMAL(5,2)    NOT NULL DEFAULT 0,
    tax_amount       DECIMAL(12,2)   NOT NULL DEFAULT 0,
    discount_amount  DECIMAL(12,2)   NOT NULL DEFAULT 0,
    grand_total      DECIMAL(12,2)   NOT NULL,
    created_at       DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (bill_id),
    INDEX idx_billing_store_created (store_id, created_at),
    CONSTRAINT fk_billing_store FOREIGN KEY (store_id)
        REFERENCES stores (store_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_billing_cashier FOREIGN KEY (cashier_id)
        REFERENCES users (user_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_billing_customer FOREIGN KEY (customer_id)
        REFERENCES customers (customer_id) ON DELETE SET NULL ON UPDATE CASCADE
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- Convenience view: daily store-level KPIs (used by dashboard & ML)
-- ---------------------------------------------------------------------
CREATE VIEW v_daily_sales AS
SELECT store_id, sale_date,
       COUNT(DISTINCT bill_id) AS bills,
       SUM(quantity)           AS units_sold,
       SUM(total_amount)       AS revenue
FROM transactions
GROUP BY store_id, sale_date;

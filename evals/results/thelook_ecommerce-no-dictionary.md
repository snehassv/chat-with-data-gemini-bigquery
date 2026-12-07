# Evaluation results: thelook_ecommerce (no-dictionary)

- Date: 2026-12-06
- Model: `gemini-2.5-flash`
- **Correct: 15/22 (68%)**
- Correct on the first try: 15
- Correct after a retry fixed the SQL: 0
- Average time per question: 3.5s
- Data scanned by the app's queries: 67 MB

| Kind of question | Correct |
|---|---|
| No join, no special rule | 8/8 (100%) |
| Needs a data dictionary rule | 5/12 (42%) |
| Needs a join | 5/8 (62%) |

| Case | Question | Result | Attempts | Note |
|---|---|---|---|---|
| orders_by_status | How many orders are there in each status? | ✅ pass | 1 |  |
| users_by_traffic_source | How many customers came from each traffic source? | ✅ pass | 1 |  |
| products_by_department | How many products are in each department? | ✅ pass | 1 |  |
| avg_age_by_gender | What is the average customer age for each gender? Round to 1 decimal place. | ✅ pass | 1 |  |
| orders_per_year | How many orders were placed in each year? | ✅ pass | 1 |  |
| new_customers_per_year | How many new customers signed up in each year? | ✅ pass | 1 |  |
| avg_items_per_order | On average, how many items does an order have? Round to 2 decimal places. | ✅ pass | 1 |  |
| repeat_customers | How many customers have placed more than one order? | ✅ pass | 1 |  |
| revenue_2025 | What was the total revenue in 2025? Round to 2 decimal places. | ✅ pass | 1 |  |
| revenue_per_year | What was the total revenue in each year? Round to 2 decimal places. | ❌ fail | 1 | wrong answer (expected 8 rows, got 8) |
| order_return_rate | What percentage of orders are returned? Round to 1 decimal place. | ❌ fail | 1 | wrong answer (expected 1 rows, got 1) |
| avg_delivery_days_2025 | For orders placed in 2025, what is the average number of days from order to delivery? Round to 1 decimal place. | ✅ pass | 1 |  |
| customers_by_country | How many customers are there in each country? | ❌ fail | 1 | wrong answer (expected 14 rows, got 16) |
| aov_2025 | What was the average order value in 2025? Round to 2 decimal places. | ❌ fail | 1 | wrong answer (expected 1 rows, got 1) |
| revenue_by_department_2025 | What was the revenue for each department in 2025? Round to 2 decimal places. | ❌ fail | 1 | wrong answer (expected 2 rows, got 2) |
| top5_categories_revenue_2024 | Which 5 product categories had the most revenue in 2024? Return the category and its revenue, rounded to 2 decimal places. | ❌ fail | 1 | wrong answer (expected 5 rows, got 5) |
| profit_by_department_2025 | What was the profit for each department in 2025? Round to 2 decimal places. | ✅ pass | 1 |  |
| revenue_by_country_2025 | What was the revenue from each customer country in 2025? Round to 2 decimal places. | ✅ pass | 1 |  |
| return_rate_by_department | What is the return rate for each department? Round to 1 decimal place. | ❌ fail | 1 | wrong answer (expected 2 rows, got 2) |
| customers_without_orders | How many customers have never placed an order? | ✅ pass | 1 |  |
| orders_by_traffic_source_2025 | How many orders were placed in 2025 by customers from each traffic source? | ✅ pass | 1 |  |
| top3_categories_per_department_2025 | For each department, find the top 3 product categories by revenue in 2025. Round revenue to 2 decimal places. | ✅ pass | 1 |  |

## SQL the app wrote for the failed cases

**revenue_per_year**: What was the total revenue in each year? Round to 2 decimal places.

```sql
SELECT
  EXTRACT(YEAR FROM o.created_at) AS order_year,
  ROUND(SUM(oi.sale_price), 2) AS total_revenue
FROM
  `bigquery-public-data.thelook_ecommerce.orders` AS o
JOIN
  `bigquery-public-data.thelook_ecommerce.order_items` AS oi
  ON o.order_id = oi.order_id
WHERE
  o.status NOT IN ('Cancelled', 'Returned')
GROUP BY
  order_year
ORDER BY
  order_year DESC
```

**order_return_rate**: What percentage of orders are returned? Round to 1 decimal place.

```sql
SELECT
  ROUND(100.0 * COUNT(DISTINCT CASE WHEN status = 'Returned' THEN order_id END) / COUNT(DISTINCT order_id), 1) AS returned_percentage
FROM
  `bigquery-public-data.thelook_ecommerce.orders`
```

**customers_by_country**: How many customers are there in each country?

```sql
SELECT 
    country,
    COUNT(id) AS customer_count
FROM 
    `bigquery-public-data.thelook_ecommerce.users`
GROUP BY 
    country
ORDER BY 
    customer_count DESC
LIMIT 100
```

**aov_2025**: What was the average order value in 2025? Round to 2 decimal places.

```sql
SELECT
  ROUND(AVG(order_total), 2) AS avg_order_value
FROM (
  SELECT
    o.order_id,
    SUM(oi.sale_price) AS order_total
  FROM
    `bigquery-public-data.thelook_ecommerce.orders` AS o
  JOIN
    `bigquery-public-data.thelook_ecommerce.order_items` AS oi
    ON o.order_id = oi.order_id
  WHERE
    EXTRACT(YEAR FROM o.created_at) = 2025
    AND o.status NOT IN ('Cancelled', 'Returned')
  GROUP BY
    o.order_id
)
```

**revenue_by_department_2025**: What was the revenue for each department in 2025? Round to 2 decimal places.

```sql
SELECT
  p.department AS department,
  ROUND(SUM(oi.sale_price), 2) AS revenue
FROM
  `bigquery-public-data.thelook_ecommerce.order_items` AS oi
INNER JOIN
  `bigquery-public-data.thelook_ecommerce.products` AS p
  ON oi.product_id = p.id
WHERE
  EXTRACT(YEAR FROM oi.created_at) = 2025
GROUP BY
  department
ORDER BY
  revenue DESC
```

**top5_categories_revenue_2024**: Which 5 product categories had the most revenue in 2024? Return the category and its revenue, rounded to 2 decimal places.

```sql
SELECT
  p.category,
  ROUND(SUM(oi.sale_price), 2) AS revenue
FROM
  `bigquery-public-data.thelook_ecommerce.order_items` AS oi
JOIN
  `bigquery-public-data.thelook_ecommerce.products` AS p
  ON oi.product_id = p.id
WHERE
  EXTRACT(YEAR FROM oi.created_at) = 2024
GROUP BY
  p.category
ORDER BY
  revenue DESC
LIMIT 5
```

**return_rate_by_department**: What is the return rate for each department? Round to 1 decimal place.

```sql
SELECT
  p.department,
  ROUND(100.0 * COUNTIF(oi.status = 'Returned') / COUNT(oi.id), 1) AS return_rate_pct
FROM
  `bigquery-public-data.thelook_ecommerce.order_items` AS oi
JOIN
  `bigquery-public-data.thelook_ecommerce.products` AS p
  ON oi.product_id = p.id
GROUP BY
  p.department
ORDER BY
  return_rate_pct DESC
```

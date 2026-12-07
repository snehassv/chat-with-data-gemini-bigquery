# Data dictionary: theLook eCommerce

The app sends this file to Gemini with the table schemas, so it knows what the
columns mean, how the tables join and how each business metric is calculated.

theLook is a fictional online clothing store. The data is a free BigQuery
public dataset (`bigquery-public-data.thelook_ecommerce`) and new rows are
added every day, so totals for the current year keep changing.

## Tables and grain

- `orders`: one row = one order. `order_id` is unique.
- `order_items`: one row = one item in an order (an order can have several).
  `id` is unique. This is the only table with prices (`sale_price`).
- `products`: one row = one product. `id` is unique.
- `users`: one row = one customer. `id` is unique.

## How the tables join

- `order_items.order_id` = `orders.order_id`
- `order_items.product_id` = `products.id`
- `orders.user_id` = `users.id` (and `order_items.user_id` = `users.id`)

Join `order_items` to `products` for anything about products, categories,
brands or departments. Join to `users` for anything about customers'
country, age or traffic source.

## Columns worth knowing

- `status` (in `orders` and `order_items`): `Processing`, `Shipped`, `Complete`,
  `Returned` or `Cancelled`. An item always has the same status as its order.
- `orders.num_of_item`: number of items in the order.
- `order_items.sale_price`: price paid for the item, in US dollars.
- `products.cost`: what the store paid for the product, in US dollars.
- `products.department`: `Men` or `Women`. `products.category`: 26 categories,
  for example `Jeans`, `Tops & Tees`, `Intimates`.
- `users.gender` and `orders.gender`: `F` or `M` (keep these values, don't rename them).
- `users.age`: 12 to 70.
- `users.traffic_source`: how the customer found the store: `Search`, `Organic`,
  `Facebook`, `Email` or `Display`.
- `users.created_at`: when the customer signed up.
- Timestamps are in UTC.

## Business rules

- **Revenue** = `SUM(order_items.sale_price)` for items whose status is **not**
  `Cancelled` or `Returned`. Never use `products.retail_price` for revenue.
- **Profit** = revenue minus `products.cost`, for the same items (not Cancelled
  or Returned).
- **Sale date**: for revenue or profit over time, use `order_items.created_at`.
  For counting orders over time, use `orders.created_at`.
  For "in 2025" use `EXTRACT(YEAR FROM created_at) = 2025`.
- **Number of orders** = `COUNT(DISTINCT order_id)`, counting every status,
  unless the question is about revenue.
- **Average order value** = revenue / number of distinct orders that have at
  least one item counted in revenue.
- **Return rate** = returned / (`Complete` + `Returned`), as a percentage.
  Count orders for order questions; count `order_items` rows for product,
  category, brand or department questions.
- **Delivery time (days)** = `DATE_DIFF(DATE(delivered_at), DATE(created_at), DAY)`
  on `orders`, only for orders that have a `delivered_at`.
- **Country names**: show them as stored (Brazil is stored as `Brasil`), but a
  few users have the local spelling of a country: count `Deutschland` as
  `Germany` and `España` as `Spain`, for example
  `CASE country WHEN 'Deutschland' THEN 'Germany' WHEN 'España' THEN 'Spain' ELSE country END`.
- Personal columns of `users` (names, email, street address, postal code and
  location) are not available.

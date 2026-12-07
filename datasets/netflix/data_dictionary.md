# Data dictionary

The app sends this file to Gemini along with the table schema, so it knows
what each column means and which calculations make sense.

Table: `netflix_user_behavior`, a Netflix user dataset from Kaggle (50,000 users).

## Grain

- One row = one user (`user_id` is unique). To count users, use `COUNT(*)`.
- Every column describes that user as a whole; there is no date or event column.

## Columns

**Who the user is**

- `user_id` (STRING): unique user id. Only use it for counting, never for grouping.
- `age` (INTEGER): age in years, 18–64.
- `gender` (STRING): `Male`, `Female` or `Other`.
- `country` (STRING): one of `USA`, `UK`, `Canada`, `India`, `Japan`, `Germany`,
  `France`, `Spain`, `Brazil`, `Australia`.

**Account and billing**

- `account_age_months` (INTEGER): how long the user has had an account, 1–59 months.
- `subscription_type` (STRING): `Basic`, `Standard` or `Premium`.
- `monthly_fee` (FLOAT): what this user pays per month, 7.99–15.99.
  It is **not** tied to the plan in this dataset (a Basic user can pay 15.99), so
  never infer the plan from the fee. "Monthly revenue" = `SUM(monthly_fee)`.
- `payment_method` (STRING): `Credit Card`, `Debit Card`, `PayPal` or `UPI`.

**Devices**

- `primary_device` (STRING): `Mobile`, `Laptop`, `Smart TV` or `Tablet`.
- `devices_used` (INTEGER): number of devices the user watches on, 1–3.

**Viewing behavior**

- `favorite_genre` (STRING): one of `Action`, `Comedy`, `Drama`, `Documentary`,
  `Horror`, `Romance`, `Sci-Fi`, `Thriller`.
- `avg_watch_time_minutes` (INTEGER): the user's **average** watch time per session,
  10–299 minutes. It is already an average: to compare groups use
  `AVG(avg_watch_time_minutes)`. Do **not** `SUM` it, because adding up averages
  gives a number with no real meaning.
- `watch_sessions_per_week` (INTEGER): viewing sessions per week, 1–19.
- `binge_watch_sessions` (INTEGER): number of binge-watching sessions, 0–14.
- `completion_rate` (INTEGER): percent of started content the user finishes, 30–99.
  It is a percentage per user: use `AVG`, never `SUM`.
- `rating_given` (FLOAT): the user's average rating, 1–5.

**Engagement and churn**

- `content_interactions` (INTEGER): likes, saves and similar actions, 0–49.
- `recommendation_click_rate` (INTEGER): percent of recommendations the user clicks,
  0–99. A percentage per user: use `AVG`, never `SUM`.
- `days_since_last_login` (INTEGER): days since the user last logged in, 0–59.
- `churned` (BOOLEAN): `TRUE` if the user cancelled. **Churn rate** =
  `ROUND(100 * COUNTIF(churned) / COUNT(*), 1)` (a percent).

## Rules

- "Users" means rows: `COUNT(*)`.
- "Most popular genre" means the genre with the most users, unless the question
  says otherwise.
- "Weekly watch time" for a user = `avg_watch_time_minutes * watch_sessions_per_week`.
- Age groups: `18-24`, `25-34`, `35-44`, `45-54`, `55-64`.
- Round averages and percentages to 1 decimal place.

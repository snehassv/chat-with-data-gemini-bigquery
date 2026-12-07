# Evaluation results: netflix (with-dictionary)

- Date: 2026-12-06
- Model: `gemini-2.5-flash`
- **Correct: 18/18 (100%)**
- Correct on the first try: 18
- Correct after a retry fixed the SQL: 0
- Average time per question: 3.6s
- Data scanned by the app's queries: 10 MB

| Kind of question | Correct |
|---|---|
| No join, no special rule | 18/18 (100%) |

| Case | Question | Result | Attempts | Note |
|---|---|---|---|---|
| user_count | How many users are there? | ✅ pass | 1 |  |
| users_by_country | How many users are there in each country? | ✅ pass | 1 |  |
| top_country | Which country has the most users? Return only that country and its user count. | ✅ pass | 1 |  |
| genre_count | How many different favorite genres are there? | ✅ pass | 1 |  |
| most_popular_genre | What is the most popular favorite genre overall? Return the genre and its number of users. | ✅ pass | 1 |  |
| avg_watch_by_genre | What is the average watch time in minutes for each favorite genre? | ✅ pass | 1 |  |
| top_genre_by_watch | Which favorite genre has the highest average watch time? Return the genre and the average. | ✅ pass | 1 |  |
| avg_watch_by_country | What is the average watch time in minutes in each country? | ✅ pass | 1 |  |
| countries_above_average | Which countries have an average watch time above the overall average? Return the country and its average. | ✅ pass | 1 |  |
| top3_genres_per_country | For each country, find the top 3 favorite genres by number of users. | ✅ pass | 1 |  |
| india_genres | For users in India, how many users like each favorite genre? | ✅ pass | 1 |  |
| genre_share | What percentage of all users has each favorite genre? Round to 1 decimal place. | ✅ pass | 1 |  |
| churn_rate_overall | What is the overall churn rate as a percentage? | ✅ pass | 1 |  |
| churn_by_plan | What is the churn rate for each subscription type? | ✅ pass | 1 |  |
| revenue_by_country | What is the total monthly revenue in each country? | ✅ pass | 1 |  |
| completion_by_device | What is the average completion rate for each primary device? | ✅ pass | 1 |  |
| churn_by_age_group | What is the churn rate for each age group? | ✅ pass | 1 |  |
| inactive_churn | Among users who have not logged in for more than 30 days, what is the churn rate? | ✅ pass | 1 |  |

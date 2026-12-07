"""Usage page: how the app is doing, from the query log in BigQuery.

Shows questions per day, how many were answered (and on the first try),
blocked queries, data scanned and thumbs up / down. Shown only when
QUERY_LOG_DATASET is set.
"""

import pandas as pd
import streamlit as st

from ui_shared import get_logger, stop_with_setup_error


@st.cache_data(ttl=120, show_spinner=False)
def load_usage(log_dataset: str, days: int):
    """Daily stats and recent problems; cached for 2 minutes."""
    del log_dataset  # only used as the cache key
    logger = get_logger()
    return logger.daily_usage(days), logger.recent_problems()


def usage_page() -> None:
    """Draw the usage dashboard."""
    st.title("Usage")
    st.write("Every question is saved to BigQuery with its SQL, cost, time and outcome, "
             "plus any thumbs up or down. New rows show up within a minute.")
    try:
        logger = get_logger()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        stop_with_setup_error(exc)
        return
    if logger is None:
        st.info("Set QUERY_LOG_DATASET to turn on the query log.")
        return

    days = st.segmented_control("Period", [7, 30, 90], default=30,
                                format_func=lambda d: f"Last {d} days") or 30
    try:
        daily, problems = load_usage(logger.log_dataset, days)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        st.error(f"Could not read the query log: {exc}")
        return
    if not daily:
        st.info("No questions logged yet. Ask something on the Chat page.")
        return

    df = pd.DataFrame(daily)
    questions = int(df["questions"].sum())
    answered = int(df["answered"].sum())
    thumbs_up, thumbs_down = int(df["thumbs_up"].sum()), int(df["thumbs_down"].sum())
    rated = thumbs_up + thumbs_down

    cols = st.columns(5)
    cols[0].metric("Questions", questions)
    cols[1].metric("Answered", f"{100 * answered / questions:.0f}%")
    cols[2].metric("Blocked by safety checks", int(df["blocked"].sum()))
    cols[3].metric("Data scanned", f"{df['mb_scanned'].sum():,.0f} MB")
    cols[4].metric("Thumbs up", f"{100 * thumbs_up / rated:.0f}%" if rated else "no ratings")

    by_day = df.groupby("day", as_index=False)[["questions", "answered"]].sum()
    st.subheader("Questions per day")
    st.bar_chart(by_day, x="day", y=["answered", "questions"], stack=False, height=280)

    st.subheader("Daily details")
    st.dataframe(df, hide_index=True, width="stretch")

    st.subheader("Recent problems")
    st.caption("Failed questions and answers that got a thumbs down: the list to work on.")
    if problems:
        st.dataframe(pd.DataFrame(problems), hide_index=True, width="stretch")
    else:
        st.write("None. 🎉")

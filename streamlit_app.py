"""Streamlit web app for "Chat with Your Data".

Run with:
    streamlit run streamlit_app.py
"""

import pandas as pd
import streamlit as st

from chat_engine import ChatEngine, QueryFailedError, Settings, Turn, format_bytes, pick_chart

st.set_page_config(page_title="Chat with Your Data", layout="wide")

EXAMPLE_QUESTIONS = [
    "For each country, find the top 3 genres by number of users.",
    "What is the churn rate for each subscription type?",
    "Which primary device has the highest average completion rate?",
    "What is the churn rate for each age group?",
]


@st.cache_resource
def get_engine() -> ChatEngine:
    """Create the Gemini and BigQuery clients once per session."""
    return ChatEngine(Settings.from_env())


@st.cache_data(ttl=600, show_spinner=False)
def get_schema(table_name: str) -> str:
    """Cache the table schema for 10 minutes so each question is faster."""
    del table_name  # only used as the cache key
    return get_engine().get_table_schema()


@st.cache_data(ttl=600, show_spinner=False)
def get_columns(table_name: str):
    """Column names and types for the sidebar."""
    del table_name
    return get_engine().list_columns()


def show_attempts(attempts) -> None:
    """Show each try, its SQL and any error."""
    for attempt in attempts:
        status = "worked" if attempt.succeeded else "failed"
        st.markdown(f"**Attempt {attempt.number}: {status}**")
        st.code(attempt.sql, language="sql")
        if attempt.error:
            st.error(attempt.error)


def show_chart(df: pd.DataFrame, rows) -> None:
    """Draw a bar or line chart when the shape of the results fits one."""
    spec = pick_chart(rows)
    if spec is None:
        return
    if spec.kind == "line":
        st.line_chart(df, x=spec.x, y=spec.y, color=spec.color)
    else:
        st.bar_chart(df, x=spec.x, y=spec.y, color=spec.color, stack=spec.stack, height=320)


def show_answer(turn: dict) -> None:
    """Render one assistant answer: summary, chart, table, stats and SQL."""
    if turn.get("error"):
        st.error(turn["error"])
        with st.expander("What was tried"):
            show_attempts(turn["attempts"])
        return

    result = turn["result"]
    st.markdown(turn["summary"])

    if result.rows:
        df = pd.DataFrame(result.rows)
        show_chart(df, result.rows)
        st.dataframe(df, width="stretch", hide_index=True)
        st.download_button(
            "Download CSV",
            df.to_csv(index=False).encode("utf-8"),
            file_name="results.csv",
            mime="text/csv",
            key=f"csv-{turn['id']}",
        )

    tries = len(result.attempts)
    st.caption(
        f"{len(result.rows)} rows · scanned {format_bytes(result.bytes_processed)} · "
        f"{result.seconds:.1f}s · {tries} attempt{'s' if tries > 1 else ''}"
    )
    with st.expander("Show generated SQL"):
        st.code(result.sql, language="sql")
        if tries > 1:
            st.markdown("**Earlier attempts**")
            show_attempts(result.attempts[:-1])


def answer(engine: ChatEngine, question: str) -> dict:
    """Run one question, using earlier answers so follow-ups work."""
    history = [Turn(t["question"], t["result"].sql) for t in st.session_state.turns if t.get("result")]
    turn = {"id": len(st.session_state.turns), "question": question}
    try:
        schema = get_schema(engine.table_name)
        result = engine.answer_question(question, schema=schema, history=history)
        turn["result"] = result
        turn["summary"] = engine.summarize(question, result.rows, history)
    except QueryFailedError as exc:
        turn["error"] = str(exc)
        turn["attempts"] = exc.attempts
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # Show any setup or connection problem in the app instead of a stack trace.
        turn["error"] = f"Something went wrong: {exc}"
        turn["attempts"] = []
    return turn


def sidebar(engine: ChatEngine) -> None:
    """Table info, example questions and a button to start over."""
    with st.sidebar:
        st.header("Your data")
        st.caption(f"`{engine.table_name}`")
        try:
            columns = get_columns(engine.table_name)
            st.dataframe(
                pd.DataFrame(columns, columns=["column", "type", "description"])[["column", "type"]],
                hide_index=True,
                width="stretch",
            )
        except Exception as exc:  # pylint: disable=broad-exception-caught
            st.warning(f"Could not read columns: {exc}")

        st.header("Try asking")
        for example in EXAMPLE_QUESTIONS:
            if st.button(example, width="stretch"):
                st.session_state.pending = example

        st.divider()
        if st.button("Clear chat", width="stretch"):
            st.session_state.turns = []
            st.rerun()


def main() -> None:
    """Draw the chat and answer new questions."""
    st.title("Chat with Your Data")
    st.write("Ask a question in plain English. Gemini writes the SQL, BigQuery runs it, "
             "and you get a short answer, a chart and the data. Ask follow-up questions "
             "like *\"now only for India\"*.")

    try:
        engine = get_engine()
    except ValueError as exc:  # missing settings in .env
        st.error(str(exc))
        st.stop()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # Usually Google Cloud login is missing; show how to fix it.
        st.error(
            f"Could not connect to Google Cloud: {exc}\n\n"
            "Run `gcloud auth application-default login` and restart the app."
        )
        st.stop()

    st.session_state.setdefault("turns", [])
    sidebar(engine)

    for turn in st.session_state.turns:
        with st.chat_message("user"):
            st.markdown(turn["question"])
        with st.chat_message("assistant"):
            show_answer(turn)

    question = st.chat_input("Ask a question about your data")
    question = question or st.session_state.pop("pending", None)
    if question:
        with st.chat_message("user"):
            st.markdown(question)
        with st.chat_message("assistant"):
            with st.spinner("Writing and running the SQL..."):
                turn = answer(engine, question)
            show_answer(turn)
        st.session_state.turns.append(turn)


main()

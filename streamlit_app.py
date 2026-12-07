"""Streamlit web app for "Chat with Your Data".

Run with:
    streamlit run streamlit_app.py
"""

import pandas as pd
import streamlit as st

from chat_engine import ChatEngine, QueryFailedError, Turn, format_bytes, pick_chart
from query_log import new_id, question_record
from ui_shared import get_engine, get_logger, get_settings, stop_with_setup_error, take_daily_question
from usage_page import usage_page


@st.cache_data(ttl=600, show_spinner=False)
def get_schema(dataset_name: str) -> str:
    """Cache the table schemas for 10 minutes so each question is faster."""
    del dataset_name  # only used as the cache key
    return get_engine().get_schema()


@st.cache_data(ttl=600, show_spinner=False)
def get_columns(dataset_name: str):
    """Table, column, type and personal flag, for the sidebar."""
    del dataset_name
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


def save_feedback(question_id: str) -> None:
    """Called when a thumbs button is clicked: log it to BigQuery."""
    value = st.session_state.get(f"fb-{question_id}")
    logger = get_logger()
    if logger is not None and value is not None:
        logger.log_feedback(question_id, st.session_state.session_id, "up" if value == 1 else "down")


def show_answer(turn: dict) -> None:
    """Render one assistant answer: summary, chart, table, stats, SQL and feedback."""
    if turn.get("error"):
        st.error(turn["error"])
        if turn.get("attempts"):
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
    scanned = "from cache" if result.cache_hit else f"scanned {format_bytes(result.bytes_processed)}"
    st.caption(
        f"{len(result.rows)} rows · dry run estimate {format_bytes(result.estimated_bytes)} · "
        f"{scanned} · {result.seconds:.1f}s · {tries} attempt{'s' if tries > 1 else ''}"
    )
    with st.expander("Show generated SQL"):
        st.code(result.sql, language="sql")
        if tries > 1:
            st.markdown("**Earlier attempts**")
            show_attempts(result.attempts[:-1])
    if get_logger() is not None:
        st.feedback("thumbs", key=f"fb-{turn['id']}", on_change=save_feedback, args=(turn["id"],))


def answer(engine: ChatEngine, question: str) -> dict:
    """Run one question, using earlier answers so follow-ups work, and log it."""
    history = [Turn(t["question"], t["result"].sql) for t in st.session_state.turns if t.get("result")]
    turn = {"id": new_id(), "question": question}
    result, error = None, None
    try:
        schema = get_schema(engine.dataset.name)
        result = engine.answer_question(question, schema=schema, history=history)
        turn["result"] = result
        turn["summary"] = engine.summarize(question, result.rows, history)
    except QueryFailedError as exc:
        error = exc
        turn["error"] = str(exc)
        turn["attempts"] = exc.attempts
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # Show any setup or connection problem in the app instead of a stack trace.
        error = exc
        turn["error"] = f"Something went wrong: {exc}"
        turn["attempts"] = []

    logger = get_logger()
    if logger is not None:
        logger.log_question(question_record(
            question_id=turn["id"], session_id=st.session_state.session_id,
            dataset=engine.dataset.name, model=engine.settings.model_name,
            question=question, result=result, error=error,
        ))
    return turn


def sidebar(engine: ChatEngine) -> None:
    """Tables and columns, example questions and a button to start over."""
    with st.sidebar:
        st.header("Your data")
        st.caption(engine.dataset.title)
        try:
            columns = pd.DataFrame(
                get_columns(engine.dataset.name), columns=["table", "column", "type", "personal"]
            )
            for table, group in columns.groupby("table", sort=False):
                with st.expander(f"`{table}` · {len(group)} columns"):
                    shown = group.assign(
                        column=group["column"] + group["personal"].map({True: " 🔒", False: ""})
                    )
                    st.dataframe(shown[["column", "type"]], hide_index=True, width="stretch")
            if columns["personal"].any():
                st.caption("🔒 Personal data: hidden from Gemini and blocked in SQL.")
        except Exception as exc:  # pylint: disable=broad-exception-caught
            st.warning(f"Could not read columns: {exc}")
        st.caption(f"Each query may scan at most {format_bytes(engine.settings.max_bytes_billed)}.")

        st.header("Try asking")
        for example in engine.dataset.example_questions:
            if st.button(example, width="stretch"):
                st.session_state.pending = example

        st.divider()
        if st.button("Clear chat", width="stretch"):
            st.session_state.turns = []
            st.rerun()


def limit_message() -> str:
    """Why no more questions can be asked right now, or '' if they can."""
    per_session = get_settings().max_questions_per_session
    if per_session and len(st.session_state.turns) >= per_session:
        return (f"This demo allows {per_session} questions per visit. "
                "Clone the repo to run it with your own Gemini key.")
    return ""


def chat_page() -> None:
    """Draw the chat and answer new questions."""
    st.title("Chat with Your Data")
    st.write("Ask a question in plain English. Gemini writes the SQL, it's checked for "
             "safety and cost, BigQuery runs it, and you get a short answer, a chart and the "
             "data. Ask follow-up questions like *\"now only for 2025\"*.")

    try:
        engine = get_engine()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        stop_with_setup_error(exc)
        return

    st.session_state.setdefault("turns", [])
    st.session_state.setdefault("session_id", new_id())
    sidebar(engine)

    for turn in st.session_state.turns:
        with st.chat_message("user"):
            st.markdown(turn["question"])
        with st.chat_message("assistant"):
            show_answer(turn)

    blocked = limit_message()
    question = st.chat_input(blocked or "Ask a question about your data", disabled=bool(blocked))
    question = question or st.session_state.pop("pending", None)
    if blocked:
        st.info(blocked)
        return
    if question:
        with st.chat_message("user"):
            st.markdown(question)
        with st.chat_message("assistant"):
            if not take_daily_question():
                st.warning("This demo has reached its question limit for today. Please try "
                           "again tomorrow, or clone the repo and run it yourself.")
                return
            with st.spinner("Writing, checking and running the SQL..."):
                turn = answer(engine, question)
            show_answer(turn)
        st.session_state.turns.append(turn)


def main() -> None:
    """Two pages: the chat, and usage stats from the query log."""
    st.set_page_config(page_title="Chat with Your Data", layout="wide")
    pages = [st.Page(chat_page, title="Chat", icon="💬", default=True)]
    try:
        if get_settings().query_log_dataset:
            pages.append(st.Page(usage_page, title="Usage", icon="📊", url_path="usage"))
    except ValueError:
        pass  # missing settings: the chat page shows the message
    st.navigation(pages).run()


main()

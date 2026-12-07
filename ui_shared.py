"""Things both Streamlit pages share: settings, clients, the engine and the logger.

Works the same locally (settings in .env, Google login from
`gcloud auth application-default login`) and on Streamlit Community Cloud
(settings and a service account key in the app's Secrets).
"""

from __future__ import annotations

import datetime as dt
import threading
from typing import Any, Optional

import streamlit as st

from chat_engine import ChatEngine, Settings
from query_log import QueryLogger


def _service_account_info() -> Optional[dict[str, Any]]:
    """The [gcp_service_account] section of Streamlit secrets, if there is one."""
    try:
        info = st.secrets.get("gcp_service_account")
    except Exception:  # pylint: disable=broad-exception-caught
        return None  # no secrets file: running locally with gcloud login
    return dict(info) if info else None


@st.cache_resource
def get_settings() -> Settings:
    """Settings from .env, or from Streamlit secrets (they become environment variables)."""
    return Settings.from_env()


@st.cache_resource
def get_bq_client():
    """A BigQuery client, logged in with the service account key when one is in secrets."""
    from google.cloud import bigquery  # pylint: disable=import-outside-toplevel

    settings = get_settings()
    info = _service_account_info()
    if info:
        from google.oauth2 import service_account  # pylint: disable=import-outside-toplevel

        credentials = service_account.Credentials.from_service_account_info(info)
        return bigquery.Client(
            project=settings.bq_project_id or info.get("project_id"), credentials=credentials
        )
    return bigquery.Client(project=settings.bq_project_id)


@st.cache_resource
def get_engine() -> ChatEngine:
    """Create the Gemini and BigQuery clients once per app."""
    return ChatEngine(get_settings(), bq_client=get_bq_client())


@st.cache_resource
def get_logger() -> Optional[QueryLogger]:
    """The query logger, or None when QUERY_LOG_DATASET is not set."""
    dataset = get_settings().query_log_dataset
    return QueryLogger(get_bq_client(), dataset) if dataset else None


@st.cache_resource
def _daily_counter() -> dict[str, Any]:
    return {"day": None, "count": 0, "lock": threading.Lock()}


def take_daily_question() -> bool:
    """Count one question against MAX_QUESTIONS_PER_DAY. False when the limit is reached.

    The count is kept in the app's memory, shared by all visitors, and starts
    again each day (UTC) or when the app restarts.
    """
    limit = get_settings().max_questions_per_day
    if not limit:
        return True
    counter = _daily_counter()
    today = dt.datetime.now(dt.timezone.utc).date()
    with counter["lock"]:
        if counter["day"] != today:
            counter["day"], counter["count"] = today, 0
        if counter["count"] >= limit:
            return False
        counter["count"] += 1
        return True


def stop_with_setup_error(exc: Exception) -> None:
    """Show a short, helpful message for setup problems and stop the page."""
    if isinstance(exc, ValueError):  # missing settings or unknown DATASET
        st.error(str(exc))
    else:  # usually the Google Cloud login is missing
        st.error(
            f"Could not connect to Google Cloud: {exc}\n\n"
            "Run `gcloud auth application-default login` and restart the app."
        )
    st.stop()

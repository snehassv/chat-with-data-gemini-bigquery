# Runs the Streamlit app anywhere Docker runs (for example Cloud Run).
#
#   docker build -t chat-with-data .
#   docker run --rm -p 8080:8080 --env-file .env \
#     -v "$HOME/.config/gcloud:/home/app/.config/gcloud:ro" chat-with-data
#
# The gcloud folder gives the container your Google login; on Cloud Run, attach
# the chat-with-data-app service account instead.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# Run as a normal user, not root.
RUN useradd --create-home app
USER app

EXPOSE 8080
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:${PORT}/_stcore/health')"
CMD ["sh", "-c", "streamlit run streamlit_app.py --server.port=${PORT} --server.address=0.0.0.0 --server.headless=true --browser.gatherUsageStats=false"]

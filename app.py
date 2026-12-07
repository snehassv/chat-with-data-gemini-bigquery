"""Command-line version of "Chat with Your Data".

Usage:
    python app.py
    python app.py "What was the total revenue in each year?"
"""

import json
import sys

from chat_engine import ChatEngine, QueryFailedError, Settings, format_bytes


def main() -> int:
    """Ask one question, print the SQL, the first rows and a summary."""
    engine = ChatEngine(Settings.from_env())

    print(f"Chat with Your Data · {engine.dataset.title}")
    question = " ".join(sys.argv[1:]).strip() or input("Ask a question about your data: ").strip()
    if not question:
        print("Please enter a question.")
        return 1

    print("\nReading the table schemas...")
    try:
        result = engine.answer_question(question)
    except QueryFailedError as exc:
        print(f"\n{exc}")
        for attempt in exc.attempts:
            print(f"\nAttempt {attempt.number} failed:\n{attempt.sql}\nError: {attempt.error}")
        return 1

    print(
        f"{len(result.rows)} rows · dry run estimate {format_bytes(result.estimated_bytes)} · "
        f"scanned {format_bytes(result.bytes_processed)} · "
        f"{result.seconds:.1f}s · {len(result.attempts)} attempt(s)"
    )

    print("\nGenerated SQL:\n")
    print(result.sql)

    print("\nFirst rows:\n")
    print(json.dumps(result.rows[:10], indent=2, default=str))

    print("\nAnswer:\n")
    print(engine.summarize(question, result.rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())

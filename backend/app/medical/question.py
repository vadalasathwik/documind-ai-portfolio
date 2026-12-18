"""Medical Ask AI question contract shared by the route and retrieval boundary."""

MEDICAL_QUESTION_MAX_CODEPOINTS = 512


def normalize_medical_question(question: str) -> str:
    """Trim Python Unicode whitespace while preserving all interior characters."""
    return question.strip()

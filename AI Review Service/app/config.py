import os


def _flag(name: str, default: bool) -> bool:
    return os.getenv(name, "1" if default else "0").strip().lower() in {"1", "true", "yes", "on"}


DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://reviews:pass@db/reviews")
SECRET_KEY = os.getenv("SECRET_KEY", "supersecretkey")
ALGORITHM = "HS256"
ARTICLE_SERVICE_URL = os.getenv("ARTICLE_SERVICE_URL", "http://articles:8000")
FILE_SERVICE_URL = os.getenv("FILE_SERVICE_URL", "http://fileprocessing:7000")
SHARED_SERVICE_SECRET = os.getenv("SHARED_SERVICE_SECRET", "service-shared-secret")

# Any OpenAI-compatible endpoint can be used.
AI_API_URL = os.getenv("AI_API_URL", "https://api.openai.com/v1")
AI_API_KEY = os.getenv("AI_API_KEY") or os.getenv("OPEN_AI_KEY", "")
AI_MODEL = os.getenv("AI_MODEL", "gpt-5.5")
AI_TIMEOUT_SECONDS = float(os.getenv("AI_TIMEOUT_SECONDS", "120"))
# Streaming reviews of long manuscripts with figures may think for a while
# before the first token arrives, so they get a longer read timeout.
AI_STREAM_TIMEOUT_SECONDS = float(os.getenv("AI_STREAM_TIMEOUT_SECONDS", "600"))
AI_MAX_INPUT_CHARS = int(os.getenv("AI_MAX_INPUT_CHARS", "200000"))
AI_REASONING_EFFORT = os.getenv("AI_REASONING_EFFORT", "medium")

# Visual materials: figures and charts are sent to the model as images,
# PDF manuscripts are attached whole so the model sees every page.
AI_SEND_PDF_FILE = _flag("AI_SEND_PDF_FILE", True)
AI_MAX_PDF_BYTES = int(os.getenv("AI_MAX_PDF_BYTES", str(25 * 1024 * 1024)))
AI_MAX_IMAGES = int(os.getenv("AI_MAX_IMAGES", "16"))
AI_MAX_IMAGE_BYTES = int(os.getenv("AI_MAX_IMAGE_BYTES", str(8 * 1024 * 1024)))
AI_MIN_IMAGE_BYTES = int(os.getenv("AI_MIN_IMAGE_BYTES", "3000"))

# References: DOIs are checked in Crossref/doi.org, URLs for reachability.
AI_VERIFY_LINKS = _flag("AI_VERIFY_LINKS", True)
AI_MAX_DOIS_TO_CHECK = int(os.getenv("AI_MAX_DOIS_TO_CHECK", "40"))
AI_MAX_URLS_TO_CHECK = int(os.getenv("AI_MAX_URLS_TO_CHECK", "30"))
AI_LINK_CHECK_TIMEOUT = float(os.getenv("AI_LINK_CHECK_TIMEOUT", "8"))
AI_LINK_CHECK_BUDGET_SECONDS = float(os.getenv("AI_LINK_CHECK_BUDGET_SECONDS", "30"))

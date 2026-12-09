import os
import tempfile

# isolated DB + no network-dependent settings for the whole test session
_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["OPENROUTER_API_KEY"] = ""
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["APP_PASSWORD"] = ""
os.environ["REQUEST_DELAY_SECONDS"] = "0"
os.environ["FREE_SEARCH"] = "false"  # no live web search in tests

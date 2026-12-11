"""Keep tests offline: never use a real AI key from .env or the shell.
python-dotenv doesn't override variables that already exist, so blank values here win over .env."""
import os

for _k in ("AI_API_KEY", "OLLAMA_API_KEY", "QWEN_API_KEY", "DASHSCOPE_API_KEY", "AI_BASE_URL", "QWEN_BASE_URL",
           "AI_MODEL", "QWEN_MODEL"):
    os.environ[_k] = ""

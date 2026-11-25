from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
SEMANTIC_DIR = CONFIG_DIR / "semantic"
SOURCES_FILE = CONFIG_DIR / "sources.yaml"
UNPARSED_LOG = BASE_DIR / "data" / "unparsed_questions.log"

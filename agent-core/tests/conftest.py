import sys
from pathlib import Path

AGENT_CORE_DIR = Path(__file__).resolve().parent.parent
if str(AGENT_CORE_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_CORE_DIR))

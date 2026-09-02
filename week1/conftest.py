"""让 pytest 在任意工作目录下都能导入 week1 内的 agent 包。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

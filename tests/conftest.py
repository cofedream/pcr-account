"""让测试直接 import lib/ 下的两个包，不需要 pip install -e。"""

import sys
from pathlib import Path

LIB = Path(__file__).resolve().parents[1] / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

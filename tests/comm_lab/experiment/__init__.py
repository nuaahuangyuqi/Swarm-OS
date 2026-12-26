"""本机入口和独立 worker 共用仓库中的冻结包。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "packages"))

"""Demo 模式：放到 Streamlit Community Cloud 公開展示用，資料停在部署當下的快照。

開啟方式（擇一）：
  1. 專案根目錄有 DEMO_MODE 檔案（只放在 demo 分支，部署時不用另外設定）
  2. 環境變數 TFT_DEMO=1（TFT_DEMO=0 則強制關閉，測試用）
開啟後：過期警告改成「資料快照」說明、AI 教練不開放（不用任何金鑰）、斯米奇頁不把局面寫進共用檔案。
"""
from __future__ import annotations

import os
from pathlib import Path

MARKER = Path(__file__).resolve().parents[1] / "DEMO_MODE"


def is_demo() -> bool:
    env = os.environ.get("TFT_DEMO", "").strip().lower()
    if env:
        return env in ("1", "true", "yes", "on")
    return MARKER.exists()

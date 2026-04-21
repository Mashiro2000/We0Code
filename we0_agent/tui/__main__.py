from __future__ import annotations

import asyncio
import sys

from we0_agent.tui.app import main


if __name__ == "__main__":
    session_id = sys.argv[1] if len(sys.argv) > 1 else None
    asyncio.run(main(session_id))

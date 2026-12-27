# Opts into the already-delivered real-service verifier once host dependencies are ready.

import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIVE_SKIP = "待外部条件：检索镜像、Qwen 权重及本机服务；显式设置 KB_M1_RUN_LIVE=1 后运行。"


class LiveServices(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("KB_M1_RUN_LIVE") == "1", LIVE_SKIP)
    def test_live_dual_index_answer_source_and_no_evidence_refusal(self) -> None:
        """Run the real smoke CLI with the operator's interactive acceptance account."""
        subprocess.run(
            [
                sys.executable, str(ROOT / "scripts" / "verify_m1.py"), "live",
                "--api-url", os.environ.get("KB_M1_API_ORIGIN", "http://127.0.0.1:8000"),
                "--username", os.environ.get("KB_M1_TEST_USERNAME", "m1-e2e"),
            ],
            cwd=ROOT, check=True,
        )

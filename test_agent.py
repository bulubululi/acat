#!/usr/bin/env python3
"""acat 自测入口：用例已按模块拆到 tests/ 目录。

运行:
  python3 test_agent.py                  # 全部
  python3 -m unittest tests.test_skills # 单个模块
"""
import os
import sys
import unittest

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from tests._support import *  # noqa: F401,F403,E402
from tests.test_files import FileToolTests  # noqa: F401,E402
from tests.test_profile import ProfileTests  # noqa: F401,E402
from tests.test_memory import MemoryTests  # noqa: F401,E402
from tests.test_skills import SkillTests  # noqa: F401,E402
from tests.test_model import ModelTests  # noqa: F401,E402
from tests.test_ui_cli import UiAndCliTests  # noqa: F401,E402
from tests.test_misc import (  # noqa: F401,E402
    ToolOutputIndexTests, ChangelogRoutingTests, MachineModeTests)

if __name__ == "__main__":
    unittest.main(verbosity=2)

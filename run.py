#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""启动交易训练台

    python run.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from quant_train.ui.app import main

if __name__ == "__main__":
    raise SystemExit(main())

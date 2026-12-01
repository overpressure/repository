# SPDX-License-Identifier: Unlicense
"""Plan or build the site: python -m pkgrepo plan|build."""

import sys

from pkgrepo.build import main

sys.exit(main())

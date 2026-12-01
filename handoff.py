#!/usr/bin/env python3
"""Compatibility entry point for the handoff command."""

import sys

from handoff_app import handoff as implementation

if __name__ == "__main__":
    implementation.main()
else:
    sys.modules[__name__] = implementation

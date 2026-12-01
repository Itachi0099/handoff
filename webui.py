#!/usr/bin/env python3
"""Compatibility entry point for the webui command."""

import sys

from handoff_app import webui as implementation

if __name__ == "__main__":
    implementation.main()
else:
    sys.modules[__name__] = implementation

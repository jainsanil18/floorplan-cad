"""PyInstaller entry point for FloorplanCAD(.exe)."""

import multiprocessing
import sys

from floorplan.app import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())

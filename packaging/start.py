from pathlib import Path
import os

tcl = Path(__file__).parent / "tcl"
os.environ["TCL_LIBRARY"] = str(tcl / "tcl8.6")
os.environ["TK_LIBRARY"] = str(tcl / "tk8.6")

from photo_converter import main

main()

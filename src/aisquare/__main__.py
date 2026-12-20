"""Support ``python -m aisquare``."""

from aisquare.cli.app import main
from aisquare.core import program

if __name__ == "__main__":
    main(prog_name=program.word())

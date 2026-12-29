import argparse
from importlib.metadata import version


def main() -> None:
    parser = argparse.ArgumentParser(prog="pg-stallcheck", description="Predict how long a migration blocks queries.")
    parser.add_argument("--version", action="version", version=version("pg-stallcheck"))
    parser.parse_args()

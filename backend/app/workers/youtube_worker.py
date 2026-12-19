"""Opt-in scheduled YouTube metadata refresh and discovery."""

import argparse

from app.youtube.__main__ import main

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    raise SystemExit(main(["run" if parser.parse_args().once else "worker"]))

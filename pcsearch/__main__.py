import sys


def main(argv=None):
    from .gui import run
    argv = sys.argv[1:] if argv is None else argv
    return run(start_minimized="--minimized" in argv)


if __name__ == "__main__":
    sys.exit(main())

"""Compatibility entrypoint for encrypted upload cleanup."""

from .filesvc import maintenance as _implementation

main = _implementation.main


def __getattr__(name: str):
    return getattr(_implementation, name)

if __name__ == "__main__":
    raise SystemExit(main())

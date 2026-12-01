"""Compatibility entrypoint for upload quota maintenance."""

from .filesvc import quota_maintenance as _implementation

main = _implementation.main


def __getattr__(name: str):
    return getattr(_implementation, name)

if __name__ == "__main__":
    raise SystemExit(main())

"""Crypto trading bot: research/backtesting first, paper and live trading later."""

# __version__ is for the updater (it compares these numbers). __label__ is the name you see:
# V1 is the first finished release, V1.1, V1.2... are fixes to it, V2 is the next big step.
__version__ = "2.10.0"
__label__ = "V2.10"


def label_for(version: str, label: str | None = None) -> str:
    """Name to show for a version: its label if known, else the plain number."""
    return label or f"build {version}"

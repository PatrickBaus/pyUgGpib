"""
A python library for the LQ Electronics Corp. UGPlus USB to GPIB Controller.
"""

from ._version import __version__
from .ug_gpib import UGPlusGpib

__all__ = [
    "UGPlusGpib",
    "__version__",
]

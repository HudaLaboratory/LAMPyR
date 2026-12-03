"""Compatibility imports for the colony interface now defined in colony.py.

New code should import from lampyr.analysis or lampyr.analysis.colony.
"""

from .colony import Colony, MouseQuery, SessionQuery

__all__ = ["Colony", "MouseQuery", "SessionQuery"]

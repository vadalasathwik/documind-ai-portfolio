"""Medical domain contracts and deterministic validation foundations.

This package does not expose a medical assistant workflow or persist medical data.
"""

from .validation import assess_observation

__all__ = ["assess_observation"]

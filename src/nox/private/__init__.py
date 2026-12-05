"""Private mode: the user's switch for "do not keep any of this".

The state lives in `PrivacyService.private_session` (in memory only, off at every start), and the
places that persist conversation content ask it. This package is the only way to switch it: a
request from a local UI, and nothing a model, a tool or a remote source can reach.
"""

from nox.private.session import PrivateSession

__all__ = ["PrivateSession"]

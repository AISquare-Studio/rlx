"""The one switch for the AISquare login in rlx's app (LG1).

The AISquare login is moving to an identity service of its own and will be redone. Until
then the app shows none of it: no sign-in, no sign-out, and nothing that tells a person to
sign in to AISquare. It is hidden, not deleted: its code, styles and tests are all here.

**To bring it back**, set :data:`TUI_LOGIN` to ``True`` here, and in
``tests/test_tui_login.py``'s pin of it. Nothing else changes. It works as it did for as long
as the existing accounts carry over and the address it signs in at stays the same
(``services.iam.resolve_api_url``).

Only the app reads it. The login of the command line, a login already stored on this machine
and what is sent with one (usage sharing) are the same either way.

Read it as ``tui_login.TUI_LOGIN`` where a thing is drawn, never ``from … import TUI_LOGIN``:
a copy taken at import would not follow a test that sets it.
"""

from __future__ import annotations

TUI_LOGIN: bool = False
"""Whether the app shows the AISquare login. Off in 0.10.6."""

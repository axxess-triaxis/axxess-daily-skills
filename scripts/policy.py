"""The merge rule, as one small pure function.

Nothing here reads the network or a file. `daily.py merge` gathers the facts from GitHub and
asks this function; no other code path in this repository merges anything.
formal/src/Lib.antt states the same rule for the AnTT proof checker.
"""
from typing import NamedTuple


class Facts(NamedTuple):
    checks_green: bool    # every check finished well, and at least one really succeeded
    draft: bool
    clean: bool           # GitHub reports no conflict, and no block from branch protection
    held: bool            # the repository or the pull request is on the owner's hold list
    under_limit: bool     # today's merge limit is not reached
    owner_approved: bool  # the owner approved this pull request at this exact commit
    auto_enabled: bool    # the owner switched on automatic merges
    safe_bump: bool       # Dependabot's own commits only, every update patch or minor


def may_merge(f: Facts) -> bool:
    base = f.checks_green and not f.draft and f.clean and not f.held and f.under_limit
    return base and (f.owner_approved or (f.auto_enabled and f.safe_bump))


def reasons(f: Facts) -> list[str]:
    """Why a pull request may not be merged; empty exactly when it may."""
    out = []
    if not f.checks_green:
        out.append("checks are failing, pending or missing")
    if f.draft:
        out.append("draft")
    if not f.clean:
        out.append("conflicts, or blocked by branch protection")
    if f.held:
        out.append("on hold in config")
    if not f.under_limit:
        out.append("daily merge limit reached")
    if not (f.owner_approved or (f.auto_enabled and f.safe_bump)):
        out.append("needs the owner's yes")
    return out

"""Named pipeline hook points that future extension modules attach callbacks to (see
ati.extensions). A single PipelineHooks instance is created once at app startup
(ati.main) and shared across every SearchPipeline run, so a hook an extension registers
at startup applies to every search from then on, GUI- or Telegram-triggered alike.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable

logger = logging.getLogger(__name__)

HOOK_POST_SCORING = "post_scoring"   # called with (Company) after lead_score is computed
HOOK_POST_SUMMARY = "post_summary"   # called with (Company) after the AI summary is attached
HOOK_POST_PERSIST = "post_persist"   # called with (Company) after upsert - company.id is set
HOOK_PRE_EXPORT = "pre_export"       # called with (list[Company]) before an exporter writes its file

# post_scoring/post_summary both fire before the company is written to the companies table,
# so company.id is still None there - fine for annotating/validating the in-memory Company,
# but no use to an extension that needs a real foreign key (e.g. a CRM table keyed on
# company_id). post_persist exists for exactly that: it's the first hook point where
# company.id is guaranteed set.
KNOWN_HOOKS = (HOOK_POST_SCORING, HOOK_POST_SUMMARY, HOOK_POST_PERSIST, HOOK_PRE_EXPORT)


class PipelineHooks:
    """Registry of hook_name -> callbacks. Empty by default (Phase 1 ships no extensions)."""

    def __init__(self) -> None:
        self._callbacks: dict[str, list[Callable]] = defaultdict(list)

    def add_hook(self, name: str, callback: Callable) -> None:
        self._callbacks[name].append(callback)

    def run(self, name: str, *args, **kwargs) -> None:
        """Best-effort: a broken extension callback is logged and skipped, never allowed
        to crash a search or export."""
        for callback in self._callbacks.get(name, []):
            try:
                callback(*args, **kwargs)
            except Exception:
                logger.exception("Extension hook %r raised an exception", name)

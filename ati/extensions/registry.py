"""Discovers and registers extension modules at startup by scanning this package's
submodules for ExtensionModule subclasses. Phase 1 ships no real extensions, so this is a
no-op today - it exists so a future module can be dropped into ati/extensions/ (e.g.
ati/extensions/crm.py) and picked up automatically, with zero changes to core files.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil

from ati.extensions.base import AppContext, ExtensionModule

logger = logging.getLogger(__name__)

_SKIP_MODULES = {"base", "registry"}


class ExtensionRegistry:
    def __init__(self) -> None:
        self._modules: list[ExtensionModule] = []

    def discover_and_register(self, context: AppContext) -> list[ExtensionModule]:
        import ati.extensions as extensions_pkg

        for _, module_name, is_pkg in pkgutil.iter_modules(extensions_pkg.__path__):
            if is_pkg or module_name in _SKIP_MODULES:
                continue
            try:
                module = importlib.import_module(f"ati.extensions.{module_name}")
            except Exception as exc:
                logger.error("Failed to import extension module %s: %s", module_name, exc)
                continue

            for attr_name in dir(module):
                attr = getattr(module, attr_name)
                if not (isinstance(attr, type) and issubclass(attr, ExtensionModule) and attr is not ExtensionModule):
                    continue
                try:
                    instance = attr()
                    instance.on_register(context)
                    self._modules.append(instance)
                    logger.info("Registered extension: %s v%s", instance.name, instance.version)
                except Exception as exc:
                    logger.error("Failed to register extension %s: %s", attr_name, exc)

        return self._modules

    @property
    def modules(self) -> list[ExtensionModule]:
        return list(self._modules)

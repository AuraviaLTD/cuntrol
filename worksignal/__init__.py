"""Compatibility imports for installations using Cuntrol's former module name."""
from importlib import import_module
import sys

# Reuse the canonical modules, including their exception classes and caches.
# Entry points remain wrappers so `python -m worksignal.server` also works.
for _name in ('access', 'action_events', 'actions', 'attachments', 'cluster_metrics',
              'desktop', 'sources', 'store', 'telemetry'):
    _module = import_module('cuntrol.' + _name)
    sys.modules[__name__ + '.' + _name] = _module
    globals()[_name] = _module

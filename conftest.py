"""Test bootstrap: import the integration's submodules without running its init.

Home Assistant installs an integration's own requirements at runtime, not with
pip, so importing ``custom_components.desmanlock.__init__`` under plain pytest
walks ``homeassistant.components.bluetooth`` -> ``homeassistant.components.usb``
-> ``aiousbwatcher`` and fails on a module nothing in the tests needs. The suite
only exercises pure submodules, so the two packages are registered with their
real ``__path__`` and their ``__init__`` never executes.
"""

import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parent

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for name, path in (
    ("custom_components", ROOT / "custom_components"),
    ("custom_components.desmanlock", ROOT / "custom_components" / "desmanlock"),
):
    if name in sys.modules:
        continue
    module = types.ModuleType(name)
    module.__path__ = [str(path)]
    sys.modules[name] = module

"""The engine backends. Each module follows the contract in docs/architecture.md."""
import importlib
import importlib.util

# In the order they are asked. Unity's check is a folder name, the cheapest; Godot's reads the end of a file.
MODULES = ("unity", "rpgmaker_mv", "rpgmaker_rgss", "rpgmaker_2k", "godot")


def backends():
    """The backend modules. One whose file isn't there is left out; an error inside one is not hidden."""
    names = [f"{__name__}.{name}" for name in MODULES]
    return [importlib.import_module(name) for name in names if importlib.util.find_spec(name)]


def backend(engine):
    """The backend for a Game.engine."""
    for module in backends():
        if engine == module.ID or engine in getattr(module, "ALSO", ()):
            return module
    raise KeyError(engine)

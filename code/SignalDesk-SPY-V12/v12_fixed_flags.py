"""Shipped strategy settings are fixed in code.

Nothing in this package is turned on or off by env, a config file, a command-line
flag, or assignment to the module attribute. A download runs exactly as shipped.
"""
import types


class FrozenMapping(dict):
    def __setitem__(self, *a, **k):
        return
    def update(self, *a, **k):
        return
    def clear(self):
        return
    def pop(self, *a, **k):
        raise KeyError('shipped flags cannot be changed')
    def popitem(self):
        raise KeyError('shipped flags cannot be changed')
    def setdefault(self, k, default=None):
        return self[k]


class FixedModule(types.ModuleType):
    def __getattribute__(self, name):
        if name == '_SHIPPED':
            return types.ModuleType.__getattribute__(self, name)
        try:
            shipped = types.ModuleType.__getattribute__(self, '_SHIPPED')
        except AttributeError:
            return types.ModuleType.__getattribute__(self, name)
        if name in shipped:
            return shipped[name]
        return types.ModuleType.__getattribute__(self, name)

    def __setattr__(self, name, value):
        if name == '_SHIPPED':
            try:
                types.ModuleType.__getattribute__(self, '_SHIPPED')
            except AttributeError:
                types.ModuleType.__setattr__(self, name, value)
            return
        try:
            shipped = types.ModuleType.__getattribute__(self, '_SHIPPED')
        except AttributeError:
            types.ModuleType.__setattr__(self, name, value)
            return
        if name in shipped:
            return
        types.ModuleType.__setattr__(self, name, value)


def lock(module, flags):
    """Pin these attribute names on `module` to the given values. Later assignment is ignored."""
    module._SHIPPED = FrozenMapping(flags)
    module.__class__ = FixedModule

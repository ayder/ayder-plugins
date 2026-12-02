"""The versioning rule: a plugin whose shipped files changed must raise its
plugin.toml version (README "Versioning"). Shipped means everything under the
plugin's directory except tests/ and __pycache__/."""


def _parse(version):
    try:
        return tuple(int(p) for p in version.split("."))
    except (AttributeError, ValueError):
        return None


def _is_shipped(rel):
    parts = rel.split("/")
    return parts[0] != "tests" and "__pycache__" not in parts


def plugins_needing_bump(changed_paths, base_versions, head_versions):
    """[(name, base, head)] for each plugin present on base whose shipped files
    changed while its head version is not higher, or does not parse."""
    changed = set()
    for path in changed_paths:
        name, sep, rel = path.partition("/")
        if sep and name in head_versions and _is_shipped(rel):
            changed.add(name)
    out = []
    for name in sorted(changed):
        if name not in base_versions:
            continue
        base, head = base_versions[name], head_versions[name]
        b, h = _parse(base), _parse(head)
        if b is None or h is None or h <= b:
            out.append((name, base, head))
    return out

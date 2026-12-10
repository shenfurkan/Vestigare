"""Describe retained asset links without opening unselected reference content."""


def reference_asset(roots, value, *, directory=None):
    if not isinstance(value, str):
        raise ValueError("Recorded reference path must be text")
    try:
        path = roots.recorded(value, directory=directory)
    except ValueError:
        return {"path": value, "status": "outside_selected_roots_not_opened"}
    return {"path": str(path), "status": "available" if path.exists() else "missing"}

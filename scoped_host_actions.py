"""Fixed, data-only host recipe parameters; no executable inputs.

A locally installed runner supplies the trusted handler catalog and grant.
A project may change its JSON parameters without replacing the runner or grant.
This is not an approval mechanism for arbitrary project source code.
"""
import json
import os
import re
import stat
from pathlib import Path

MAX_BYTES = 16384
NAME = re.compile(r"[a-z][a-z0-9_.-]{0,79}\Z")


def _reject_duplicates(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _json(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("Oversized recipe data")
    return json.loads(raw, object_pairs_hook=_reject_duplicates,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))


def read_regular(root, relative, private=False):
    """Open below a fixed trusted root without following symlinks."""
    root = Path(root)
    path = Path(relative)
    if not root.is_absolute() or path.is_absolute() or not path.parts or ".." in path.parts:
        raise ValueError("Invalid recipe path")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in (*root.parts[1:], *path.parts[:-1]):
            if part in (".", ".."):
                raise ValueError("Invalid directory")
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        with os.fdopen(os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_nlink != 1 or info.st_size > MAX_BYTES
                    or (private and stat.S_IMODE(info.st_mode) != 0o600)):
                raise ValueError("Unsafe recipe file")
            return _json(stream.read(MAX_BYTES + 1))
    finally:
        os.close(fd)


def validate(grant, request, catalog):
    """Only fixed action names, bounded integers, booleans and finite enums.

    catalog is trusted executable-owned schema, never taken from a project.
    grant is a locally provisioned private record, never taken from a request.
    """
    if (type(grant) is not dict or set(grant) != {"version", "project", "actions"}
            or type(grant["version"]) is not int or grant["version"] != 1
            or not isinstance(grant["project"], str) or not NAME.fullmatch(grant["project"])
            or type(grant["actions"]) is not dict):
        raise ValueError("Invalid local grant")
    if (type(request) is not dict or set(request) != {"version", "project", "action", "parameters"}
            or type(request["version"]) is not int or request["version"] != 1
            or request["project"] != grant["project"] or type(request["parameters"]) is not dict
            or not isinstance(request["action"], str)):
        raise ValueError("Invalid request or project")
    action = request["action"]
    if action not in grant["actions"] or action not in catalog:
        raise ValueError("Action outside local grant")
    fields = request["parameters"]
    schema = catalog[action]
    narrowed = grant["actions"][action]
    if type(narrowed) is not dict or set(fields) != set(schema) or set(narrowed) != set(schema):
        raise ValueError("Parameter set differs from grant")
    for key, value in fields.items():
        spec, limit = schema[key], narrowed[key]
        kind = spec["kind"]
        if kind == "int":
            if (type(limit) is not dict or set(limit) != {"min","max"}
                    or any(type(limit[k]) is not int for k in ("min","max"))
                    or not spec["min"] <= limit["min"] <= limit["max"] <= spec["max"]
                    or type(value) is not int or not limit["min"] <= value <= limit["max"]):
                raise ValueError("Integer outside authorized bounds")
        elif kind == "enum":
            if (type(limit) is not list or not limit
                    or any(type(v) is not str or v not in spec["values"] for v in limit)
                    or type(value) is not str or value not in limit):
                raise ValueError("Value outside authorized enum")
        elif kind == "bool":
            if (type(limit) is not list or not limit or any(type(v) is not bool for v in limit)
                    or type(value) is not bool or value not in limit):
                raise ValueError("Boolean outside authorized choices")
        else:
            raise ValueError("Unsupported parameter type")
    return action, dict(fields)


def load_parameters(grant_root, grant_file, project_root, request_file, catalog):
    """Return validated data to an already-approved fixed handler."""
    grant = read_regular(grant_root, grant_file, private=True)
    request = read_regular(project_root, request_file)
    if Path(project_root).name != grant.get("project"):
        raise ValueError("Project directory identity mismatch")
    return validate(grant, request, catalog)

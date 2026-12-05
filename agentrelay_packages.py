"""Registry fetch broker. Only immutable tarballs from the public npm registry."""

import base64
import hashlib
import http.client
import json
import re
import time
from urllib.parse import urlsplit


REGISTRY = "registry.npmjs.org"
NAME = r"[a-z0-9][a-z0-9._-]{0,213}"
VERSION = r"[0-9][0-9A-Za-z.+-]{0,80}"
TARBALL = re.compile(rf"/(?P<package>(?:@{NAME}/)?(?P<name>{NAME}))/-/(?P=name)-{VERSION}\.tgz")
MAX_TARBALL = 32 * 1024**2
MAX_DOWNLOAD = 192 * 1024**2


def npm_metadata(name, version):
    if not re.fullmatch(rf"(?:@{NAME}/)?{NAME}", name) or not re.fullmatch(VERSION, version):
        raise ValueError("Use an exact npm package name and version")
    connection = http.client.HTTPSConnection(REGISTRY, timeout=4)
    try:
        url = "/" + name.replace("/", "%2f") + "/" + version
        connection.request("GET", url, headers={"Accept": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"Registry metadata returned HTTP {response.status}")
        body = response.read(512 * 1024 + 1)
        if len(body) > 512 * 1024:
            raise ValueError("Registry metadata exceeds size limit")
        doc = json.loads(body)
    finally:
        connection.close()
    if doc.get("name") != name or doc.get("version") != version:
        raise ValueError("Registry returned a different package identity")
    dist = doc.get("dist", {})
    entry = {"resolved": dist.get("tarball"), "integrity": dist.get("integrity")}
    public_tarballs(b"{}", json.dumps({"lockfileVersion": 3, "packages": {
        "": {}, "node_modules/" + name: entry,
    }}))
    record = {**entry, "name": name, "version": version}
    for key in ("dependencies", "optionalDependencies", "peerDependencies", "engines", "os", "cpu", "bin"):
        if key in doc:
            record[key] = doc[key]
    if len(json.dumps(record).encode()) > 24_000:
        raise ValueError("Package metadata exceeds response limit")
    return record


def public_tarballs(package_bytes, lock_bytes):
    package = json.loads(package_bytes)
    lock = json.loads(lock_bytes)
    if (not isinstance(package, dict) or not isinstance(lock, dict)
            or package.get("workspaces") or lock.get("lockfileVersion") != 3):
        raise ValueError("A single npm package with a lockfile v3 is required")
    packages = lock.get("packages")
    if not isinstance(packages, dict) or "" not in packages or len(packages) > 512:
        raise ValueError("Invalid npm lock or package count exceeds 511")
    result = {}
    for name, entry in packages.items():
        if not name:
            continue
        if not isinstance(entry, dict) or entry.get("link") or entry.get("inBundle"):
            raise ValueError("npm links and bundled packages require a local offline workflow")
        url = entry.get("resolved", "")
        if not isinstance(url, str) or not url.startswith("https://" + REGISTRY + "/"):
            raise ValueError("Only exact npm registry tarball URLs are allowed")
        source = urlsplit(url)
        match = TARBALL.fullmatch(source.path)
        if (source.scheme != "https" or source.netloc != REGISTRY or not match
                or url != f"https://{REGISTRY}{source.path}"
                or not name.startswith("node_modules/")
                or name.rsplit("node_modules/", 1)[-1] != match["package"]):
            raise ValueError("Only exact npm registry tarball URLs are allowed")
        integrity = entry.get("integrity", "")
        if not re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", integrity):
            raise ValueError("Each npm archive requires a SHA-512 lock digest")
        digest = base64.b64decode(integrity[7:], validate=True).hex()
        if result.setdefault(source.path, digest) != digest:
            raise ValueError("Conflicting lock hashes for a tarball")
    return result


def npm_cache(directory, package, lock, cancelled, deadline):
    sources = public_tarballs(package, lock)
    cache = directory / "npm-cache"
    # npm's cacache content-addressed store. Offline npm validates the same digest again.
    content = cache / "_cacache" / "content-v2" / "sha512"
    content.mkdir(parents=True)
    bytes_total = 0

    def remaining():
        if cancelled.is_set():
            raise ValueError("Dependency download cancelled")
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("Dependency download timed out")
        return min(5, seconds)

    for path, digest in sources.items():
        archive = content / digest[:2] / digest[2:4] / digest[4:]
        if archive.exists():
            continue
        connection = http.client.HTTPSConnection(REGISTRY, timeout=remaining())
        try:
            connection.request("GET", path, headers={"Accept": "application/octet-stream"})
            response = connection.getresponse()
            if response.status != 200:
                raise ValueError(f"Registry returned HTTP {response.status}; redirects are disabled")
            archive.parent.mkdir(parents=True, exist_ok=True)
            checksum = hashlib.sha512()
            size = 0
            with archive.open("xb") as output:
                while True:
                    remaining()
                    data = response.read1(64 * 1024)
                    if not data:
                        break
                    size += len(data)
                    bytes_total += len(data)
                    if size > MAX_TARBALL or bytes_total > MAX_DOWNLOAD:
                        raise ValueError("npm registry download exceeds byte limit")
                    output.write(data)
                    checksum.update(data)
            if checksum.hexdigest() != digest:
                raise ValueError("Registry tarball SHA-512 mismatch")
        finally:
            connection.close()
    return cache

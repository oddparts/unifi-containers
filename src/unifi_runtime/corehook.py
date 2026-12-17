"""Build-time patch: skip the no-op chown that dominates unifi-core's pre-start.

The vendor hook (/usr/share/unifi-core/app/hooks/pre-start) runs
`chown -R "$USER:$GROUP" .../node_modules/@ubnt` on every start. In this image
those 1,471 files (81 MB) already belong to root, the user the hook runs as,
so the chown changes nothing. On overlayfs, though, chown copies each file up
into the container's writable layer first, and that copy is the hook's whole
cost on a loaded builder: 75-98% of pre-start time on every one of 129 boots
(go-unifi record run 3323), up to 67.5s of a 68.8s pre-start.

The line becomes a find that chowns only files whose owner differs: the same
result, and a stat copies nothing up. The build fails if the vendor's line
changes, so a new hook is looked at rather than silently left unpatched.
"""

import sys

HOOK = "/usr/share/unifi-core/app/hooks/pre-start"
VENDOR = 'chown -R "$USER:$GROUP" "/usr/share/$PKG/app/node_modules/@ubnt"'
PATCHED = (
    'find "/usr/share/$PKG/app/node_modules/@ubnt" '
    '\\( ! -user "$USER" -o ! -group "${GROUP:-$(id -gn "$USER")}" \\) '
    '-exec chown "$USER:$GROUP" {} +'
)


def patch(text):
    """The hook with the no-op chown replaced. Raises unless exactly one line matches."""
    lines = text.split("\n")
    hits = [i for i, line in enumerate(lines) if line.strip() == VENDOR]
    if len(hits) != 1:
        raise ValueError(
            f"expected the vendor line once in the unifi-core pre-start hook, found it "
            f"{len(hits)} times: {VENDOR}"
        )
    lines[hits[0]] = PATCHED
    return "\n".join(lines)


def main(argv=None):
    path = (argv or sys.argv[1:] or [HOOK])[0]
    with open(path) as handle:
        text = handle.read()
    with open(path, "w") as handle:
        handle.write(patch(text))
    print(f"patched {path}: the node_modules/@ubnt chown now skips files already owned")
    return 0


if __name__ == "__main__":
    sys.exit(main())

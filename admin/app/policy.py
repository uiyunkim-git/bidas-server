"""Folder-level access <-> MinIO policy document.

The whole point of the new admin is that nobody writes one of these by hand.
An operator ticks folders in a grid; this module turns that into a policy
MinIO will accept, and turns a policy MinIO already holds back into the grid.

Everything here was checked against MinIO RELEASE.2025-09-07, because the
traps are not in the documentation:

  * ``s3:prefix`` cannot be attached to ``s3:ListBucketMultipartUploads`` --
    MinIO refuses to create the policy at all.  That action is simply not
    emitted; a 114 MiB multipart upload works without it.
  * Putting ``""`` in the ``s3:prefix`` list lets a recursive listing return
    every key in the bucket, which throws away the folder boundary.  It is
    never emitted.  The cost is that listing the bucket root is refused --
    ``rclone lsd bidas:<bucket>``, and ``mc ls`` the same way: both send
    HeadBucket first, and HeadBucket carries no prefix key.  That is what
    BROWSE exists to trade away deliberately.
  * MinIO filters ``ListBuckets`` by what the policy allows, so scoping the
    bucket-visibility statement to the granted buckets hides the names of
    every other bucket -- no extra deny needed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

# ── What each level may do ───────────────────────────────────────────────
NONE, READ, WRITE = "none", "read", "write"
LEVELS = (NONE, READ, WRITE)
_RANK = {NONE: 0, READ: 1, WRITE: 2}

BUCKET_META = ["s3:GetBucketLocation", "s3:ListAllMyBuckets"]
LIST_ACTIONS = ["s3:ListBucket", "s3:ListBucketVersions"]
READ_ACTIONS = ["s3:GetObject", "s3:GetObjectVersion"]
WRITE_ACTIONS = [
    "s3:AbortMultipartUpload",
    "s3:DeleteObject",
    "s3:ListMultipartUploadParts",
    "s3:PutObject",
]

MANAGED_SID = "bidas-managed-v1"
POLICY_PREFIX = "bidas-auto-"

# A folder name holding one of these would be read as a wildcard inside the
# StringLike condition and would quietly grant more than the grid shows.
_WILDCARD = re.compile(r"[*?]")


class PolicyError(ValueError):
    """A grant that cannot be expressed safely."""


# ── The grid, as data ────────────────────────────────────────────────────
@dataclass(frozen=True, order=True)
class Grant:
    """One ticked row: a level on a bucket, or on a folder inside it.

    ``prefix`` is "" for the bucket as a whole, otherwise a folder path that
    always ends in "/" -- "Hippocampus/", "Hippocampus/batch2/".
    """

    bucket: str
    prefix: str
    level: str

    def __post_init__(self) -> None:
        if self.level not in (READ, WRITE):
            raise PolicyError(f"grant level must be read or write, not {self.level!r}")
        if not self.bucket:
            raise PolicyError("grant needs a bucket")
        if _WILDCARD.search(self.bucket) or _WILDCARD.search(self.prefix):
            raise PolicyError(
                f"'{self.bucket}/{self.prefix}' contains * or ?, which a policy "
                "condition would read as a wildcard. Rename it before granting "
                "access to it."
            )
        if self.prefix and not self.prefix.endswith("/"):
            raise PolicyError("folder prefix must end in '/'")
        if self.prefix.startswith("/"):
            raise PolicyError("folder prefix must not start with '/'")

    @property
    def whole_bucket(self) -> bool:
        return self.prefix == ""

    @property
    def label(self) -> str:
        return self.bucket if self.whole_bucket else f"{self.bucket}/{self.prefix}"


def normalise_prefix(prefix: str) -> str:
    """'/a//b' -> 'a/b/';  '' and '/' -> ''."""
    cleaned = re.sub(r"/{2,}", "/", (prefix or "").strip()).strip("/")
    return f"{cleaned}/" if cleaned else ""


@dataclass
class AccessSpec:
    """Everything the grid holds for one person or group."""

    grants: tuple[Grant, ...] = ()
    #: buckets whose folder *names* may be listed even where no grant reaches.
    #: Default off: see the module docstring for what turning it on gives away.
    browsable: frozenset[str] = field(default_factory=frozenset)

    @property
    def buckets(self) -> list[str]:
        return sorted({g.bucket for g in self.grants} | set(self.browsable))

    def level_at(self, bucket: str, prefix: str) -> str:
        """The level in force at a path, inherited from any ancestor grant."""
        prefix = normalise_prefix(prefix)
        best = NONE
        for g in self.grants:
            if g.bucket != bucket:
                continue
            if g.whole_bucket or prefix == g.prefix or prefix.startswith(g.prefix):
                if _RANK[g.level] > _RANK[best]:
                    best = g.level
        return best

    def inherited_from(self, bucket: str, prefix: str) -> Grant | None:
        """The ancestor grant covering a path, if the path has none of its own."""
        prefix = normalise_prefix(prefix)
        best: Grant | None = None
        for g in self.grants:
            if g.bucket != bucket or g.prefix == prefix:
                continue
            if g.whole_bucket or prefix.startswith(g.prefix):
                if best is None or len(g.prefix) > len(best.prefix):
                    best = g
        return best


def normalise(grants: Iterable[Grant]) -> tuple[Grant, ...]:
    """Drop grants an ancestor already covers at the same level or higher.

    A parent cannot be undercut: read on a child of a write-granted folder is
    not a restriction, it is a no-op, and leaving it in the policy would make
    the grid lie about what is in force.  The UI says so rather than pretending.
    """
    # One level per path first: a policy carries the same folder in both the
    # read and the write statement, so parsing one back yields both.
    best: dict[tuple[str, str], Grant] = {}
    for g in grants:
        key = (g.bucket, g.prefix)
        if key not in best or _RANK[g.level] > _RANK[best[key].level]:
            best[key] = g

    kept: list[Grant] = []
    for g in sorted(best.values(), key=lambda g: (g.bucket, len(g.prefix), g.prefix)):
        covered = any(
            o.bucket == g.bucket
            and o.prefix != g.prefix
            and (o.whole_bucket or g.prefix.startswith(o.prefix))
            and _RANK[o.level] >= _RANK[g.level]
            for o in kept
        )
        if not covered:
            kept.append(g)
    return tuple(kept)


# ── Grid -> policy ───────────────────────────────────────────────────────
def _prefix_conditions(prefixes: Iterable[str]) -> list[str]:
    """Folder 'A/B/' is reachable as the literal 'A/B' and as 'A/B/<anything>'.

    Both forms are needed: a client listing the folder itself sends 'A/B/',
    which matches 'A/B/*' because * also matches nothing, while one asking for
    the folder as an object sends the bare 'A/B'.
    """
    out: list[str] = []
    for p in prefixes:
        out.append(p.rstrip("/"))
        out.append(f"{p}*")
    return sorted(set(out))


def build_policy(spec: AccessSpec) -> dict:
    """The MinIO policy document for a grid.

    Raises PolicyError for a spec that grants nothing: see the comment below.
    """
    grants = normalise(spec.grants)
    buckets = sorted({g.bucket for g in grants} | set(spec.browsable))
    if not buckets:
        # No policy at all is the right shape for "no access": an empty
        # document would have to deny something, and an explicit Deny here
        # would also override whatever a group grants the same person.
        raise PolicyError("empty access spec - detach the policy instead")

    statements: list[dict] = [
        {
            "Sid": MANAGED_SID,
            "Effect": "Allow",
            "Action": BUCKET_META,
            # Scoped, not "*": MinIO filters ListBuckets by this, so a person
            # never sees the name of a bucket they have no grant in.
            "Resource": [f"arn:aws:s3:::{b}" for b in buckets],
        }
    ]

    for i, bucket in enumerate(buckets):
        mine = [g for g in grants if g.bucket == bucket]
        whole = next((g for g in mine if g.whole_bucket), None)
        folders = [g for g in mine if not g.whole_bucket]
        arn = f"arn:aws:s3:::{bucket}"

        # -- listing --------------------------------------------------------
        if whole or bucket in spec.browsable:
            # Unconditioned: every key in the bucket can be listed. That is the
            # whole grant when `whole`, and the deliberate trade when browsable.
            statements.append(
                {
                    "Sid": f"bidas-browse-{i}",
                    "Effect": "Allow",
                    "Action": LIST_ACTIONS,
                    "Resource": [arn],
                }
            )
        elif folders:
            statements.append(
                {
                    "Sid": f"bidas-list-{i}",
                    "Effect": "Allow",
                    "Action": LIST_ACTIONS,
                    "Resource": [arn],
                    "Condition": {
                        "StringLike": {
                            "s3:prefix": _prefix_conditions(g.prefix for g in folders)
                        }
                    },
                }
            )

        # -- objects --------------------------------------------------------
        def resources(level: str) -> list[str]:
            if whole and _RANK[whole.level] >= _RANK[level]:
                return [f"{arn}/*"]
            return sorted(
                f"{arn}/{g.prefix}*" for g in folders if _RANK[g.level] >= _RANK[level]
            )

        read_res = resources(READ)
        if read_res:
            statements.append(
                {
                    "Sid": f"bidas-read-{i}",
                    "Effect": "Allow",
                    "Action": READ_ACTIONS,
                    "Resource": read_res,
                }
            )
        write_res = resources(WRITE)
        if write_res:
            statements.append(
                {
                    "Sid": f"bidas-write-{i}",
                    "Effect": "Allow",
                    "Action": WRITE_ACTIONS,
                    "Resource": write_res,
                }
            )

    return {"Version": "2012-10-17", "Statement": statements}


# ── Policy -> grid ───────────────────────────────────────────────────────
def is_managed(doc: dict) -> bool:
    """True when this document is one of ours, so the grid can show it.

    Anything else is left alone and shown read-only under 'advanced': a policy
    somebody hand-wrote may mean something the grid cannot express, and
    silently rewriting it would be the sharpest edge in the whole tool.
    """
    try:
        return any(s.get("Sid") == MANAGED_SID for s in doc.get("Statement", []))
    except AttributeError:
        return False


def parse_policy(doc: dict) -> AccessSpec:
    """Rebuild the grid from a policy this module wrote.

    Raises PolicyError when the document is not ours -- callers should check
    is_managed() first and offer to take the policy over instead.
    """
    if not is_managed(doc):
        raise PolicyError("not a BIDAS-managed policy")

    grants: list[Grant] = []
    browsable: set[str] = set()
    unconditioned: set[str] = set()

    for st in doc.get("Statement", []):
        if st.get("Sid") == MANAGED_SID:
            continue
        actions = set(st.get("Action") or [])
        resources = st.get("Resource") or []
        if set(LIST_ACTIONS) & actions:
            if "Condition" not in st:
                for r in resources:
                    unconditioned.add(r.split(":::", 1)[-1])
            continue
        level = WRITE if set(WRITE_ACTIONS) & actions else READ
        for r in resources:
            body = r.split(":::", 1)[-1]
            bucket, _, key = body.partition("/")
            prefix = "" if key in ("*", "") else normalise_prefix(key[:-1])
            grants.append(Grant(bucket=bucket, prefix=prefix, level=level))

    for bucket in unconditioned:
        # An unconditioned list on a bucket where no grant reaches the whole
        # bucket is the browse toggle; where one does, it is just the grant.
        if not any(g.bucket == bucket and g.whole_bucket for g in grants):
            browsable.add(bucket)

    return AccessSpec(grants=normalise(grants), browsable=frozenset(browsable))


def policy_name_for(kind: str, name: str) -> str:
    """Policy names MinIO will take, one per subject, stable across edits."""
    if kind not in ("user", "group"):
        raise PolicyError(f"unknown subject kind {kind!r}")
    return f"{POLICY_PREFIX}{kind}-{name}"

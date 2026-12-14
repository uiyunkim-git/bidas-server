"""Unit tests for the grid <-> policy translation. No server needed.

The live counterpart is test_permissions.py, which checks that what these
documents say is also what mc, rclone and boto3 are actually allowed to do.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.policy import (  # noqa: E402
    READ,
    WRITE,
    AccessSpec,
    Grant,
    PolicyError,
    build_policy,
    is_managed,
    normalise,
    normalise_prefix,
    parse_policy,
    policy_name_for,
)


def sids(doc):
    return [s.get("Sid") for s in doc["Statement"]]


def statement(doc, sid):
    return next(s for s in doc["Statement"] if s["Sid"] == sid)


# ── prefixes ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "raw,want",
    [
        ("", ""),
        ("/", ""),
        ("Hippocampus", "Hippocampus/"),
        ("/Hippocampus/", "Hippocampus/"),
        ("a//b", "a/b/"),
        ("  a/b  ", "a/b/"),
    ],
)
def test_normalise_prefix(raw, want):
    assert normalise_prefix(raw) == want


def test_wildcard_folder_is_refused():
    # StringLike would read these as wildcards and grant more than the grid shows.
    with pytest.raises(PolicyError):
        Grant(bucket="b", prefix="we*ird/", level=READ)
    with pytest.raises(PolicyError):
        Grant(bucket="b", prefix="w?t/", level=READ)


def test_prefix_must_be_normalised():
    with pytest.raises(PolicyError):
        Grant(bucket="b", prefix="no-slash", level=READ)
    with pytest.raises(PolicyError):
        Grant(bucket="b", prefix="/leading/", level=READ)


# ── the traps the live probe found ───────────────────────────────────────
def test_empty_prefix_is_never_a_condition():
    """'' in s3:prefix lets a recursive listing return the whole bucket."""
    doc = build_policy(AccessSpec(grants=(Grant("neuro", "Hippocampus/", READ),)))
    conds = statement(doc, "bidas-list-0")["Condition"]["StringLike"]["s3:prefix"]
    assert "" not in conds
    assert conds == ["Hippocampus", "Hippocampus/*"]


def test_multipart_listing_action_is_never_emitted():
    """MinIO refuses to create a policy that conditions this action by prefix."""
    doc = build_policy(AccessSpec(grants=(Grant("neuro", "Hippocampus/", WRITE),)))
    actions = {a for s in doc["Statement"] for a in s["Action"]}
    assert "s3:ListBucketMultipartUploads" not in actions


def test_bucket_visibility_is_scoped_not_star():
    """MinIO filters ListBuckets by this, so other bucket names stay hidden."""
    doc = build_policy(AccessSpec(grants=(Grant("neuro", "Hippocampus/", READ),)))
    assert statement(doc, "bidas-managed-v1")["Resource"] == ["arn:aws:s3:::neuro"]


# ── shape of a generated policy ──────────────────────────────────────────
def test_folder_read_grants_list_and_get_only():
    doc = build_policy(AccessSpec(grants=(Grant("neuro", "Hippocampus/", READ),)))
    assert sids(doc) == ["bidas-managed-v1", "bidas-list-0", "bidas-read-0"]
    assert statement(doc, "bidas-read-0")["Resource"] == [
        "arn:aws:s3:::neuro/Hippocampus/*"
    ]


def test_folder_write_grants_read_as_well():
    doc = build_policy(AccessSpec(grants=(Grant("neuro", "Hippocampus/", WRITE),)))
    assert statement(doc, "bidas-read-0")["Resource"] == [
        "arn:aws:s3:::neuro/Hippocampus/*"
    ]
    assert statement(doc, "bidas-write-0")["Resource"] == [
        "arn:aws:s3:::neuro/Hippocampus/*"
    ]


def test_whole_bucket_grant_has_no_prefix_condition():
    doc = build_policy(AccessSpec(grants=(Grant("neuro", "", READ),)))
    assert "Condition" not in statement(doc, "bidas-browse-0")
    assert statement(doc, "bidas-read-0")["Resource"] == ["arn:aws:s3:::neuro/*"]


def test_browse_adds_unconditioned_listing_but_not_objects():
    spec = AccessSpec(
        grants=(Grant("neuro", "Hippocampus/", READ),), browsable=frozenset({"neuro"})
    )
    doc = build_policy(spec)
    assert "Condition" not in statement(doc, "bidas-browse-0")
    # Folder names become listable; the objects outside the grant do not.
    assert statement(doc, "bidas-read-0")["Resource"] == [
        "arn:aws:s3:::neuro/Hippocampus/*"
    ]


def test_empty_spec_refuses_to_build():
    with pytest.raises(PolicyError):
        build_policy(AccessSpec())


# ── normalisation ────────────────────────────────────────────────────────
def test_child_under_equal_parent_is_dropped():
    kept = normalise(
        [Grant("b", "a/", WRITE), Grant("b", "a/deep/", READ), Grant("b", "a/x/", WRITE)]
    )
    assert kept == (Grant("b", "a/", WRITE),)


def test_child_above_parent_level_survives():
    kept = normalise([Grant("b", "a/", READ), Grant("b", "a/deep/", WRITE)])
    assert kept == (Grant("b", "a/", READ), Grant("b", "a/deep/", WRITE))


def test_same_path_twice_keeps_the_higher_level():
    assert normalise([Grant("b", "a/", READ), Grant("b", "a/", WRITE)]) == (
        Grant("b", "a/", WRITE),
    )


def test_whole_bucket_swallows_its_folders():
    kept = normalise([Grant("b", "", WRITE), Grant("b", "a/", READ)])
    assert kept == (Grant("b", "", WRITE),)


def test_sibling_prefix_is_not_an_ancestor():
    """'Hippo/' must not be read as covering 'Hippocampus/'."""
    kept = normalise([Grant("b", "Hippo/", WRITE), Grant("b", "Hippocampus/", READ)])
    assert len(kept) == 2


# ── inheritance, as the grid shows it ────────────────────────────────────
def test_level_at_inherits_from_ancestor():
    spec = AccessSpec(grants=(Grant("b", "a/", WRITE),))
    assert spec.level_at("b", "a/deep/") == WRITE
    assert spec.level_at("b", "other/") == "none"


def test_inherited_from_names_the_ancestor():
    spec = AccessSpec(grants=(Grant("b", "a/", WRITE),))
    assert spec.inherited_from("b", "a/deep/") == Grant("b", "a/", WRITE)
    assert spec.inherited_from("b", "a/") is None


# ── round trips ──────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "spec",
    [
        AccessSpec(grants=(Grant("neuro", "Hippocampus/", READ),)),
        AccessSpec(grants=(Grant("neuro", "Hippocampus/", WRITE),)),
        AccessSpec(grants=(Grant("neuro", "", READ),)),
        AccessSpec(grants=(Grant("neuro", "", WRITE),)),
        AccessSpec(
            grants=(
                Grant("neuro", "Hippocampus/", WRITE),
                Grant("neuro", "Cerebellum/", READ),
                Grant("array", "", READ),
            )
        ),
        AccessSpec(
            grants=(Grant("neuro", "Hippocampus/", READ),),
            browsable=frozenset({"neuro"}),
        ),
        AccessSpec(
            grants=(Grant("neuro", "a/b/c/", READ),), browsable=frozenset({"other"})
        ),
    ],
)
def test_round_trip(spec):
    doc = build_policy(spec)
    back = parse_policy(doc)
    assert back.grants == normalise(spec.grants)
    assert back.browsable == spec.browsable


def test_round_trip_survives_json():
    spec = AccessSpec(grants=(Grant("neuro", "Hippocampus/", WRITE),))
    doc = json.loads(json.dumps(build_policy(spec)))
    assert parse_policy(doc).grants == spec.grants


# ── hand-written policies are left alone ─────────────────────────────────
HAND_WRITTEN = {
    # The real one from the live deployment: meant to grant one folder, but
    # the unconditioned ListBucket lets the holder list the whole bucket.
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": ["s3:ListAllMyBuckets"],
            "Resource": ["arn:aws:s3:::*"],
        },
        {
            "Effect": "Allow",
            "Action": ["s3:ListBucket"],
            "Resource": ["arn:aws:s3:::neuropathology-consortium"],
        },
        {
            "Effect": "Allow",
            "Action": ["s3:GetObject"],
            "Resource": ["arn:aws:s3:::neuropathology-consortium/Cerebellum/*"],
        },
    ],
}


def test_hand_written_policy_is_not_managed():
    assert not is_managed(HAND_WRITTEN)
    with pytest.raises(PolicyError):
        parse_policy(HAND_WRITTEN)


def test_generated_policy_is_managed():
    assert is_managed(build_policy(AccessSpec(grants=(Grant("b", "a/", READ),))))


def test_policy_names():
    assert policy_name_for("user", "alice") == "bidas-auto-user-alice"
    assert policy_name_for("group", "lab") == "bidas-auto-group-lab"
    with pytest.raises(PolicyError):
        policy_name_for("robot", "x")

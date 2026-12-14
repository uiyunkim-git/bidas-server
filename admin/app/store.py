"""Everything this admin knows, it asks MinIO.

There is no database. A person's folder grants live in the MinIO policy named
after them, so the grid always shows what is actually in force -- including
changes somebody made in the old console or with `mc`. The cost is a few more
round trips per page; the benefit is that nothing can drift out of step.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache

from minio import Minio, MinioAdmin
from minio.credentials import StaticProvider
from minio.crypto import decrypt, encrypt
from minio.error import MinioAdminException, S3Error
from minio.minioadmin import _COMMAND

from .policy import (
    POLICY_PREFIX,
    AccessSpec,
    Grant,
    PolicyError,
    build_policy,
    is_managed,
    parse_policy,
    policy_name_for,
)

# MinIO's own limits, worth saying out loud rather than letting a save fail.
USER_NAME_LEN = (3, 20)
PASSWORD_LEN = (8, 40)


class StoreError(RuntimeError):
    """Something MinIO refused, phrased for the person reading the screen."""


def _unwrap(exc: Exception) -> str:
    text = str(exc)
    m = re.search(r'"Message"\s*:\s*"([^"]+)"', text)
    return m.group(1) if m else text


@dataclass
class Subject:
    """A user or a group, with the policies MinIO has attached to it."""

    kind: str  # "user" | "group"
    name: str
    enabled: bool = True
    policies: tuple[str, ...] = ()
    members: tuple[str, ...] = ()  # groups only
    groups: tuple[str, ...] = ()  # users only

    @property
    def managed_policy(self) -> str:
        return policy_name_for(self.kind, self.name)

    @property
    def other_policies(self) -> tuple[str, ...]:
        """Policies not written by this tool -- shown, never silently rewritten."""
        return tuple(p for p in self.policies if p != self.managed_policy)


class Store:
    """One operator's view of one MinIO deployment."""

    def __init__(self, endpoint: str, access_key: str, secret_key: str, secure: bool):
        self._admin = MinioAdmin(
            endpoint=endpoint,
            credentials=StaticProvider(access_key, secret_key),
            secure=secure,
        )
        self._s3 = Minio(endpoint, access_key, secret_key, secure=secure)

    # ── connection ───────────────────────────────────────────────────────
    def check_admin(self) -> dict:
        """Prove these credentials can administer, not merely read."""
        try:
            return json.loads(self._admin.info())
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc

    # ── buckets and folders ──────────────────────────────────────────────
    def buckets(self) -> list[str]:
        try:
            return sorted(b.name for b in self._s3.list_buckets())
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc

    def folders(self, bucket: str, prefix: str = "") -> list[str]:
        """One level of folder names under a prefix, cheaply.

        Delimited listing, so a bucket with a million objects costs the same
        as one with ten.
        """
        try:
            out = []
            for obj in self._s3.list_objects(bucket, prefix=prefix, recursive=False):
                if obj.object_name.endswith("/"):
                    out.append(obj.object_name)
            return sorted(out)
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc

    def folder_stats(self, bucket: str, prefix: str = "") -> tuple[int, int]:
        """(objects, bytes) under a prefix. Walks keys -- only for the usage page."""
        count = size = 0
        for obj in self._s3.list_objects(bucket, prefix=prefix, recursive=True):
            count += 1
            size += obj.size or 0
        return count, size

    def usage(self) -> dict:
        try:
            return json.loads(self._admin.get_data_usage_info())
        except (MinioAdminException, S3Error, TypeError) as exc:
            raise StoreError(_unwrap(exc)) from exc

    # ── people ───────────────────────────────────────────────────────────
    def users(self) -> list[Subject]:
        try:
            raw = json.loads(self._admin.user_list())
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc
        memberships = self._group_memberships()
        out = []
        for name, info in sorted(raw.items()):
            out.append(
                Subject(
                    kind="user",
                    name=name,
                    enabled=info.get("status", "enabled") == "enabled",
                    policies=_split_policies(info.get("policyName")),
                    groups=tuple(sorted(memberships.get(name, ()))),
                )
            )
        return out

    def user(self, name: str) -> Subject:
        try:
            info = json.loads(self._admin.user_info(name))
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc
        return Subject(
            kind="user",
            name=name,
            enabled=info.get("status", "enabled") == "enabled",
            policies=_split_policies(info.get("policyName")),
            groups=tuple(info.get("memberOf") or ()),
        )

    def groups(self) -> list[Subject]:
        try:
            names = json.loads(self._admin.group_list()) or []
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc
        return [self.group(n) for n in sorted(names)]

    def group(self, name: str) -> Subject:
        try:
            info = json.loads(self._admin.group_info(name))
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc
        return Subject(
            kind="group",
            name=name,
            enabled=info.get("groupStatus", "enabled") == "enabled",
            policies=_split_policies(info.get("groupPolicy")),
            members=tuple(sorted(info.get("members") or ())),
        )

    def subject(self, kind: str, name: str) -> Subject:
        return self.user(name) if kind == "user" else self.group(name)

    def _group_memberships(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        try:
            for g in json.loads(self._admin.group_list()) or []:
                info = json.loads(self._admin.group_info(g))
                for m in info.get("members") or []:
                    out.setdefault(m, []).append(g)
        except (MinioAdminException, S3Error):
            pass
        return out

    # ── grants ───────────────────────────────────────────────────────────
    def policy_doc(self, name: str) -> dict | None:
        try:
            raw = json.loads(self._admin.policy_info(name))
        except (MinioAdminException, S3Error):
            return None
        return raw.get("Policy", raw)

    def access_of(self, subject: Subject) -> AccessSpec:
        """The grid for a subject: empty when it has no managed policy yet."""
        doc = self.policy_doc(subject.managed_policy)
        if doc is None or not is_managed(doc):
            return AccessSpec()
        try:
            return parse_policy(doc)
        except PolicyError:
            return AccessSpec()

    def effective_access(self, user: Subject) -> list[tuple[AccessSpec, str]]:
        """A user's own grid plus one per group they are in, each labelled.

        MinIO unions a user's policies with those of every group they belong
        to, so showing only the personal grid would under-report what they
        can actually reach.
        """
        out = [(self.access_of(user), "본인")]
        for g in user.groups:
            try:
                grp = self.group(g)
            except StoreError:
                continue
            out.append((self.access_of(grp), f"그룹 {g}"))
        return out

    def save_access(self, subject: Subject, spec: AccessSpec) -> str:
        """Write the grid back. Returns a sentence describing what happened."""
        name = subject.managed_policy
        try:
            doc = build_policy(spec)
        except PolicyError:
            # Nothing granted: remove the policy rather than attach an empty
            # one. An explicit Deny would also override the person's groups.
            self._detach_and_remove(name, subject)
            return "모든 접근 권한을 해제했습니다."

        try:
            self._admin.policy_add(name, policy=doc)
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(f"정책을 저장하지 못했습니다: {_unwrap(exc)}") from exc

        if name not in subject.policies:
            try:
                kwargs = {subject.kind: subject.name}
                self._admin.attach_policy([name], **kwargs)
            except (MinioAdminException, S3Error) as exc:
                msg = _unwrap(exc)
                if "already" not in msg.lower():
                    raise StoreError(f"정책을 연결하지 못했습니다: {msg}") from exc
        return "저장했습니다."

    def _detach_and_remove(self, name: str, subject: Subject) -> None:
        if name in subject.policies:
            try:
                self._admin.detach_policy([name], **{subject.kind: subject.name})
            except (MinioAdminException, S3Error):
                pass
        try:
            self._admin.policy_remove(name)
        except (MinioAdminException, S3Error):
            pass

    # ── creating people ──────────────────────────────────────────────────
    def add_user(self, name: str, password: str) -> None:
        lo, hi = USER_NAME_LEN
        if not lo <= len(name) <= hi:
            raise StoreError(f"사용자 이름은 {lo}~{hi}자여야 합니다.")
        lo, hi = PASSWORD_LEN
        if not lo <= len(password) <= hi:
            raise StoreError(f"비밀번호는 {lo}~{hi}자여야 합니다.")
        try:
            self._admin.user_add(name, password)
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc

    def set_password(self, name: str, password: str) -> None:
        # user_add on an existing account updates its secret.
        self.add_user(name, password)

    def set_enabled(self, name: str, enabled: bool) -> None:
        try:
            if enabled:
                self._admin.user_enable(name)
            else:
                self._admin.user_disable(name)
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc

    def remove_user(self, name: str) -> None:
        try:
            self._admin.user_remove(name)
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc

    def set_group_members(self, name: str, members: list[str]) -> None:
        """Creates the group on the way in if it is not there yet.

        The members field has to be a JSON array. minio-py types it as `str`
        and passes it straight through, so handing it one name as a string
        gets "Invalid Request" back from MinIO; a list is what it wants.
        """
        if not members:
            raise StoreError("그룹에는 구성원이 최소 한 명 필요합니다.")
        current = set(self.group(name).members) if self._group_exists(name) else set()
        wanted = set(members)
        try:
            if wanted - current:
                self._admin.group_add(name, sorted(wanted - current))
            if current - wanted:
                self._admin.group_remove(name, sorted(current - wanted))
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc

    def _group_exists(self, name: str) -> bool:
        try:
            return name in (json.loads(self._admin.group_list()) or [])
        except (MinioAdminException, S3Error):
            return False

    def remove_group(self, name: str) -> None:
        try:
            self._admin.group_remove(name)
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc

    # ── access keys ──────────────────────────────────────────────────────
    def access_keys(self, user: str) -> list[dict]:
        try:
            raw = json.loads(self._admin.list_service_account(user))
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc
        return raw.get("accounts", []) or []

    def add_access_key(self, user: str, name: str | None) -> dict:
        """A key that carries exactly that user's own rights, nothing more.

        minio-py's add_service_account() has no targetUser, so the key it
        makes belongs to whoever is signed in -- which here is an
        administrator, and would quietly hand out full admin rights under a
        name that reads like a researcher's. The payload is the library's own,
        with the one field it omits put back; `mc admin accesskey create
        --user` sends exactly this.
        """
        payload = {
            "status": "enabled",
            "accessKey": None,
            "secretKey": None,
            "targetUser": user,
            "description": f"BIDAS 접근 관리에서 발급 ({user})",
        }
        if name:
            payload["name"] = name
        secret = self._admin._provider.retrieve().secret_key
        try:
            response = self._admin._url_open(
                method="PUT",
                command=_COMMAND.SERVICE_ACCOUNT_ADD,
                body=encrypt(json.dumps(payload).encode(), secret),
                preload_content=False,
            )
            raw = decrypt(response, secret).decode()
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc
        return json.loads(raw).get("credentials", {})

    def remove_access_key(self, access_key: str) -> None:
        try:
            self._admin.delete_service_account(access_key)
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc

    # ── the advanced view ────────────────────────────────────────────────
    def policies(self) -> dict[str, dict]:
        try:
            names = json.loads(self._admin.policy_list())
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc
        if isinstance(names, dict):
            names = list(names)
        return {n: (self.policy_doc(n) or {}) for n in sorted(names)}

    def unmanaged_policies(self) -> dict[str, dict]:
        builtin = {"readonly", "readwrite", "writeonly", "diagnostics", "consoleAdmin"}
        return {
            n: d
            for n, d in self.policies().items()
            if n not in builtin and not n.startswith(POLICY_PREFIX)
        }


def _split_policies(value) -> tuple[str, ...]:
    if not value:
        return ()
    if isinstance(value, (list, tuple)):
        return tuple(str(v) for v in value)
    return tuple(p.strip() for p in str(value).split(",") if p.strip())

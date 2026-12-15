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

from datetime import timedelta
from urllib.parse import urlsplit

from minio import Minio, MinioAdmin
from minio.deleteobjects import DeleteObject
from minio.commonconfig import CopySource
from minio.versioningconfig import ENABLED, SUSPENDED, VersioningConfig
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


def change_own_password(endpoint: str, secure: bool, user: str, current: str, new: str) -> None:
    """Let a person change their own password, signed with their own keys.

    MinIO allows exactly this without any admin permission: AddUser on the
    caller's own name is checked for an explicit Deny only (what `mc admin
    user add <alias> <self> <new>` does). Nothing here uses the operator's
    keys, so this can neither touch anyone else nor raise anyone's access --
    the person's policies and groups stay as they are.

    The MinIO console has the same call behind its Access Keys page, but it
    greys the button out for anyone without admin:CreateUser, which is every
    ordinary user.
    """
    admin = MinioAdmin(endpoint=endpoint, credentials=StaticProvider(user, current), secure=secure)
    try:
        admin.user_add(user, new)
    except (MinioAdminException, S3Error) as exc:
        text = str(exc)
        if any(c in text for c in ("SignatureDoesNotMatch", "InvalidAccessKeyId", "XMinioAdminNoSuchUser")):
            raise StoreError("계정 이름이나 지금 비밀번호가 맞지 않습니다.") from exc
        if "not allowed" in text:
            #  A key issued under a user signs fine but is not the user, so
            #  MinIO refuses to let it change its parent's password.
            raise StoreError(
                "발급받은 접근 키로는 바꿀 수 없습니다. 접근 키가 아니라 "
                "계정 이름(처음 받은 아이디)을 넣어 주세요."
            ) from exc
        if "AccessDenied" in text or "Access Denied" in text:
            #  MinIO lets a user change their own password unless a policy
            #  forbids it -- but an account with no policy at all is refused
            #  everything, this included.
            raise StoreError(
                "이 계정에는 아직 받은 권한이 하나도 없어서 비밀번호를 바꿀 수 없습니다. "
                "관리자에게 바꿔 달라고 하세요."
            ) from exc
        raise StoreError(_unwrap(exc)) from exc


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
        self._keys = (access_key, secret_key)
        self._signers: dict[str, Minio] = {}
        self._region: str | None = None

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


    # ── the file explorer ────────────────────────────────────────────────
    #
    # Browsers talk to MinIO directly for the bytes. The proxy in front of
    # this routes anything carrying X-Amz-Signature to the S3 backend, so a
    # presigned URL works on the very origin this page is served from: no
    # CORS, no second hostname, and a 100 GB download never passes through
    # this process.

    def _signer(self, host: str) -> Minio:
        """A client that signs for the host the browser will actually send.

        SigV4 covers the Host header, so the signature has to be made for the
        name in the address bar rather than the one we reach MinIO by. It does
        NOT cover the scheme, which is why the caller can hand the browser a
        path and let it supply https itself.
        """
        if host not in self._signers:
            # Without a region, presigning first asks the server for one --
            # over the signing host, which is the browser's address and not
            # necessarily one this process can open a socket to. Resolve it
            # once over the connection that does work, and signing becomes
            # pure arithmetic with no network call at all.
            if self._region is None:
                try:
                    self._region = self._s3._get_region(self.buckets()[0]) or "us-east-1"
                except (S3Error, IndexError, AttributeError):
                    self._region = "us-east-1"
            self._signers[host] = Minio(
                host, *self._keys, secure=True, region=self._region
            )
        return self._signers[host]

    @staticmethod
    def _relative(url: str) -> str:
        parts = urlsplit(url)
        return parts.path + ("?" + parts.query if parts.query else "")

    def presign_get(
        self, bucket: str, key: str, host: str, *, download=True, minutes=5
    ) -> str:
        """A URL that reads one object. Short-lived unless asked otherwise.

        A share link is the same thing with a longer life: S3 allows at most
        seven days, and the caller is expected to say which it wants out loud
        rather than inherit a default.
        """
        minutes = max(1, min(minutes, 7 * 24 * 60))
        extra = None
        if download:
            name = key.rstrip("/").rsplit("/", 1)[-1] or "download"
            safe = name.encode("utf-8", "ignore").decode("latin-1", "ignore")
            extra = {"response-content-disposition": f'attachment; filename="{safe}"'}
        try:
            url = self._signer(host).presigned_get_object(
                bucket, key, expires=timedelta(minutes=minutes), response_headers=extra
            )
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc
        return self._relative(url)

    def presign_put(self, bucket: str, key: str, host: str) -> str:
        """A URL the browser can PUT one object to, good for an hour."""
        try:
            url = self._signer(host).presigned_put_object(
                bucket, key, expires=timedelta(hours=1)
            )
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc
        return self._relative(url)

    def entries(
        self, bucket: str, prefix: str = "", after: str | None = None, limit: int = 300
    ) -> tuple[list[str], list[dict], str | None]:
        """One page of one level: (folders, files, where the next page starts).

        Delimited, so the cost does not grow with what is deeper in the tree.
        """
        folders: list[str] = []
        files: list[dict] = []
        last = None
        try:
            it = self._s3.list_objects(
                bucket, prefix=prefix, recursive=False, start_after=after
            )
            for obj in it:
                last = obj.object_name
                if obj.object_name.endswith("/"):
                    if obj.object_name != prefix:
                        folders.append(obj.object_name)
                else:
                    files.append(
                        {
                            "key": obj.object_name,
                            "name": obj.object_name[len(prefix):],
                            "size": obj.size or 0,
                            "modified": obj.last_modified,
                        }
                    )
                if len(folders) + len(files) >= limit:
                    return sorted(folders), files, last
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc
        return sorted(folders), files, None

    def make_folder(self, bucket: str, prefix: str) -> None:
        """A folder is a zero-byte key ending in '/' -- what the console makes."""
        import io

        if not prefix.endswith("/"):
            prefix += "/"
        try:
            self._s3.put_object(bucket, prefix, io.BytesIO(b""), 0)
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc

    def delete_object(self, bucket: str, key: str) -> int:
        try:
            self._s3.remove_object(bucket, key)
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc
        return 1

    def delete_prefix(self, bucket: str, prefix: str) -> int:
        """Every key under a folder, in batches. Returns how many went."""
        if not prefix.endswith("/"):
            raise StoreError("폴더 경로는 '/'로 끝나야 합니다.")
        removed = 0
        try:
            while True:
                batch = [
                    DeleteObject(o.object_name)
                    for o in self._s3.list_objects(bucket, prefix=prefix, recursive=True)
                ]
                if not batch:
                    break
                errors = list(self._s3.remove_objects(bucket, batch))
                if errors:
                    first = errors[0]
                    raise StoreError(f"{first.object_name}: {first.message}")
                removed += len(batch)
                if len(batch) < 1000:
                    break
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc
        return removed

    def rename_object(self, bucket: str, src: str, dst: str) -> None:
        """Server-side copy then delete; the bytes never move through here."""
        if src == dst:
            return
        try:
            self._s3.stat_object(bucket, src)
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc
        try:
            self._s3.copy_object(bucket, dst, CopySource(bucket, src))
            self._s3.remove_object(bucket, src)
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc

    def rename_prefix(self, bucket: str, src: str, dst: str, limit: int = 2000) -> int:
        """Rename a folder by copying every key under it.

        Refused past `limit`: each key is a separate server-side copy, so a
        large folder would hold this request open for minutes and leave a
        half-renamed folder behind if it timed out. `rclone move` is the right tool
        there, and the screen says so.
        """
        if not (src.endswith("/") and dst.endswith("/")):
            raise StoreError("폴더 경로는 '/'로 끝나야 합니다.")
        try:
            keys = [
                o.object_name
                for o in self._s3.list_objects(bucket, prefix=src, recursive=True)
            ]
            if len(keys) > limit:
                raise StoreError(
                    f"이 폴더에는 파일이 {len(keys):,}개 있습니다. "
                    f"{limit:,}개를 넘으면 화면에서 옮기지 않습니다 — "
                    f"rclone move 로 옮겨 주세요."
                )
            for key in keys:
                self._s3.copy_object(bucket, dst + key[len(src):], CopySource(bucket, key))
            for key in keys:
                self._s3.remove_object(bucket, key)
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc
        return len(keys)

    def search(
        self, bucket: str, term: str, prefix: str = "", limit: int = 400
    ) -> tuple[list[dict], bool]:
        """Every key under `prefix` whose name contains `term`, case-ignored.

        One recursive listing pass. Capped, and it says when it hit the cap,
        because an unbounded answer on a large bucket is a page nobody can
        read and a request nobody can cancel.
        """
        needle = term.lower()
        out: list[dict] = []
        try:
            for obj in self._s3.list_objects(bucket, prefix=prefix, recursive=True):
                name = obj.object_name
                if name.endswith("/") or needle not in name.lower():
                    continue
                out.append(
                    {
                        "key": name,
                        "name": name.rsplit("/", 1)[-1],
                        "folder": name.rsplit("/", 1)[0] + "/" if "/" in name else "",
                        "size": obj.size or 0,
                        "modified": obj.last_modified,
                    }
                )
                if len(out) >= limit:
                    return out, True
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc
        return out, False

    def move_object(self, bucket: str, src: str, dst: str) -> None:
        """Same as a rename, but across folders. Server-side copy, then delete."""
        self.rename_object(bucket, src, dst)

    def object_head(self, bucket: str, key: str) -> dict:
        try:
            st = self._s3.stat_object(bucket, key)
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc
        return {
            "key": key,
            "size": st.size or 0,
            "type": st.content_type or "application/octet-stream",
            "modified": st.last_modified,
            "etag": (st.etag or "").strip('"'),
        }

    # ── buckets ──────────────────────────────────────────────────────────
    #
    # S3 bucket names are a DNS label: MinIO will refuse a bad one, but the
    # refusal arrives as a wall of XML, so the rules are checked here where
    # they can be said in a sentence.

    _BUCKET_OK = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")

    @classmethod
    def check_bucket_name(cls, name: str) -> str | None:
        """The reason this name is not allowed, or None if it is."""
        if not 3 <= len(name) <= 63:
            return "버킷 이름은 3~63자여야 합니다."
        if not cls._BUCKET_OK.match(name):
            return (
                "버킷 이름에는 소문자, 숫자, 하이픈(-), 점(.)만 쓸 수 있고 "
                "소문자나 숫자로 시작하고 끝나야 합니다."
            )
        if ".." in name or ".-" in name or "-." in name:
            return "점과 하이픈을 붙여 쓸 수 없습니다."
        if re.match(r"^\d+\.\d+\.\d+\.\d+$", name):
            return "IP 주소 모양의 이름은 쓸 수 없습니다."
        return None

    def create_bucket(self, name: str, *, versioning=False, quota=0) -> None:
        bad = self.check_bucket_name(name)
        if bad:
            raise StoreError(bad)
        try:
            if self._s3.bucket_exists(name):
                raise StoreError(f"‘{name}’ 버킷은 이미 있습니다.")
            self._s3.make_bucket(name)
            if versioning:
                self._s3.set_bucket_versioning(name, VersioningConfig(ENABLED))
            if quota:
                self._admin.bucket_quota_set(name, quota)
        except (S3Error, MinioAdminException) as exc:
            raise StoreError(_unwrap(exc)) from exc

    def delete_bucket(self, name: str, *, empty_first=False) -> int:
        """Remove a bucket. S3 refuses a non-empty one, so emptying is explicit."""
        removed = 0
        try:
            if empty_first:
                removed = self.delete_prefix_all(name)
            self._s3.remove_bucket(name)
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc
        return removed

    def delete_prefix_all(self, bucket: str) -> int:
        """Every object in a bucket, including versions where they exist."""
        removed = 0
        try:
            while True:
                batch = [
                    DeleteObject(o.object_name, o.version_id)
                    for o in self._s3.list_objects(
                        bucket, recursive=True, include_version=True
                    )
                ]
                if not batch:
                    break
                errors = list(self._s3.remove_objects(bucket, batch))
                if errors:
                    first = errors[0]
                    raise StoreError(f"{first.object_name}: {first.message}")
                removed += len(batch)
                if len(batch) < 1000:
                    break
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc
        return removed

    def bucket_settings(self, name: str) -> dict:
        """Versioning and quota, each reported as unknown rather than guessed."""
        out: dict = {"versioning": None, "quota": None}
        try:
            cfg = self._s3.get_bucket_versioning(name)
            out["versioning"] = cfg.status == ENABLED
        except S3Error:
            pass
        try:
            q = self._admin.bucket_quota_get(name)
            out["quota"] = (json.loads(q) or {}).get("quota", 0) if q else 0
        except (MinioAdminException, S3Error, ValueError):
            pass
        return out

    def set_versioning(self, name: str, on: bool) -> None:
        try:
            self._s3.set_bucket_versioning(
                name, VersioningConfig(ENABLED if on else SUSPENDED)
            )
        except S3Error as exc:
            raise StoreError(_unwrap(exc)) from exc

    def set_quota(self, name: str, size: int) -> None:
        try:
            if size > 0:
                self._admin.bucket_quota_set(name, size)
            else:
                self._admin.bucket_quota_clear(name)
        except (MinioAdminException, S3Error) as exc:
            raise StoreError(_unwrap(exc)) from exc

    def object_exists(self, bucket: str, key: str) -> bool:
        try:
            self._s3.stat_object(bucket, key)
            return True
        except S3Error:
            return False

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
        with the one field it omits put back; MinIO's own `mc admin accesskey
        create --user` sends exactly this.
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
